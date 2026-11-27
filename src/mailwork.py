"""The background worker: fetching mail as it arrives, and sending mail a
person queued.

**It fetches and it sends. It does not decide.** Every outgoing message it
handles was written into `mail_outgoing` by `POST /api/mail/send` (or
`mailservice.queue_send`). Its only authority over sending is "the clock has
passed `send_at` and the row still says queued".

**Blocking work goes to a thread.** `imaplib` and `smtplib` are synchronous,
so each call runs in `asyncio.to_thread` and the event loop stays free.

**IDLE is an optimisation.** A poll still runs on the configured interval; a
server that advertises IDLE and never speaks costs latency, not mail.

**Outlook accounts are polled.** An account on "Outlook on this PC" is read
through `src/outlookbridge.py` every `mailPollSeconds` (at least a minute),
with no IDLE, and its outbox rows are sent by Outlook.

**Failures back off and are recorded.** A wrong password must not become a
login every thirty seconds. `fail_count` grows, the wait grows with it, and
`last_error` keeps the server's words for the page.

The app calls `start_worker()` at start and `stop_worker()` at shutdown. The
account routes call `notify_accounts_changed()`. Set
`ATHENA_LITE_MAIL_WORKER=0` to keep it from starting (tests do).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from core.database import MailAccount, MailMessage, MailOutgoing, MailUpload, SessionLocal, engine, now_ms
from core.egress import Guard
from core.exceptions import AthenaError
from src import mail, mailsend, mailsync

log = logging.getLogger("athena.mailwork")

#: How often the outbox is examined: how late a message can be after its undo window.
OUTBOX_TICK = 5.0
#: One IDLE wait. RFC 2177 asks for a renewal within 29 minutes.
IDLE_SECONDS = 600.0
#: Waits after consecutive failures, in seconds.
BACKOFF = (30, 60, 300, 900, 1800)
#: Attempts before an outgoing message is left `failed`.
MAX_ATTEMPTS = 4
#: Other folders refreshed on each poll, in rotation.
FOLDER_SWEEP = 3
#: The shortest poll of an Outlook account, in seconds.
OUTLOOK_MIN_POLL = 60
#: The search index: a batch and a breath until caught up, then a look a minute.
INDEX_PAUSE = 2.0
INDEX_IDLE = 60.0

_sweep_cursor: dict[str, int] = {}


@contextlib.contextmanager
def session_scope() -> Iterator[Session]:
    engine()
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _backoff(failures: int) -> float:
    return float(BACKOFF[min(max(failures, 1), len(BACKOFF)) - 1])


def _prefs() -> dict[str, Any]:
    with session_scope() as db:
        return mailsync.mail_prefs(db)


def _guard() -> Guard:
    with session_scope() as db:
        return mailsync.guard_for(db)


# Fetching.


def _fetch_once(account_id: str, prefs: dict[str, Any]) -> int:
    """One sync: INBOX, then a few other folders in rotation. Returns how many
    messages arrived. Runs in a thread."""
    guard = _guard()
    limit = int(prefs.get("mailSyncLimit") or mail.DEFAULT_LIMIT)
    keep = mailsync.keep_setting(prefs) != "off"
    with session_scope() as db:
        account = db.get(MailAccount, account_id)
        if account is None or account.enabled is False or not account.can_connect:
            return 0
        count = len(mailsync.sync_folder(db, account, folder="INBOX", limit=limit, guard=guard, keep_files=keep).fresh)
        others = [name for name in mailsync.selectable_folders(account) if name.upper() != "INBOX"]
        if others:
            start = _sweep_cursor.get(account_id, 0) % len(others)
            step = min(FOLDER_SWEEP, len(others))
            for offset in range(step):
                folder = others[(start + offset) % len(others)]
                try:
                    count += len(mailsync.sync_folder(db, account, folder=folder, limit=limit, guard=guard, keep_files=keep).fresh)
                except AthenaError as exc:
                    log.info("sweep of a folder failed for %s: %s", account_id, exc.message)
            _sweep_cursor[account_id] = (start + step) % len(others)
        return count


def _record_failure(account_id: str, error: str) -> int:
    with session_scope() as db:
        account = db.get(MailAccount, account_id)
        if account is None:
            return 99
        account.fail_count = int(account.fail_count or 0) + 1
        account.last_error = error
        return int(account.fail_count)


def _wait_for_mail(account_id: str) -> bool:
    """Hold an IDLE connection open until something changes. Runs in a thread.
    Its own connection: a socket parked in IDLE cannot do anything else."""
    guard = _guard()
    with session_scope() as db:
        account = db.get(MailAccount, account_id)
        if account is None or account.enabled is False or not account.can_connect or account.idle_enabled is False:
            return False
        if account.is_outlook:
            return False
        client = mail.connect(account, guard=guard)
    try:
        if not mail.supports_idle(client):
            return False
        return mail.idle(client, "INBOX", timeout=IDLE_SECONDS)
    finally:
        mail.close(client)


def _backfill_once(account_id: str, prefs: dict[str, Any]) -> int:
    """One batch of an outstanding backfill. Returns how many are still
    missing (0 when there is nothing to do). Runs in a thread."""
    guard = _guard()
    with session_scope() as db:
        account = db.get(MailAccount, account_id)
        if account is None or account.enabled is False or not account.can_connect:
            return 0
        state = account.loads(account.backfill_json, {}) or {}
        if not state.get("running"):
            return 0
        folder = str(state.get("folder") or "INBOX")
        try:
            stored, remaining, _rows = mailsync.backfill_batch(
                db, account, folder=folder, guard=guard, keep_files=mailsync.keep_setting(prefs) == "all")
        except AthenaError as exc:
            state.update({"running": False, "error": exc.message})
            account.backfill_json = MailAccount.dumps(state)
            return 0
        state["done"] = int(state.get("done", 0)) + stored
        state["remaining"] = remaining
        state["error"] = None
        if remaining == 0:
            queue = [str(name) for name in (state.get("queue") or []) if name]
            if queue:
                state["folder"], state["queue"], state["remaining"] = queue[0], queue[1:], None
                remaining = 1
            else:
                state["running"] = False
                state["finishedAt"] = now_ms()
        account.backfill_json = MailAccount.dumps(state)
        return remaining


def _is_outlook(account_id: str) -> bool:
    with session_scope() as db:
        account = db.get(MailAccount, account_id)
        return bool(account is not None and account.is_outlook)


async def _account_loop(account_id: str, stop: asyncio.Event) -> None:
    """Keep one account current while the app runs."""
    outlook = await asyncio.to_thread(_is_outlook, account_id)
    while not stop.is_set():
        prefs = await asyncio.to_thread(_prefs)
        try:
            remaining = await asyncio.to_thread(_backfill_once, account_id, prefs)
        except Exception as exc:  # noqa: BLE001  the loop must never die
            log.warning("backfill error for %s: %s", account_id, type(exc).__name__)
            remaining = 0
        if remaining:
            await _sleep(stop, 1)
            continue

        if not prefs.get("mailAutoFetch", True):
            await _sleep(stop, 30)
            continue

        try:
            count = await asyncio.to_thread(_fetch_once, account_id, prefs)
        except AthenaError as exc:
            failures = await asyncio.to_thread(_record_failure, account_id, exc.message)
            await _sleep(stop, _backoff(failures))
            continue
        except Exception as exc:  # noqa: BLE001  recorded, then backed off
            failures = await asyncio.to_thread(_record_failure, account_id, "Mail could not be fetched.")
            log.warning("mail sync error for %s: %s", account_id, type(exc).__name__)
            await _sleep(stop, _backoff(failures))
            continue
        if count:
            log.info("%s new message(s) for %s", count, account_id)

        poll = max(OUTLOOK_MIN_POLL if outlook else 30, int(prefs.get("mailPollSeconds") or 300))
        if prefs.get("mailIdle", True) and not outlook:
            try:
                woke = await asyncio.wait_for(asyncio.to_thread(_wait_for_mail, account_id), timeout=IDLE_SECONDS + 30)
                if woke:
                    continue
            except TimeoutError:
                continue
            except AthenaError as exc:
                log.info("idle unavailable for %s: %s", account_id, exc.message)
            except Exception as exc:  # noqa: BLE001  IDLE is an optimisation
                log.info("idle failed for %s: %s", account_id, type(exc).__name__)
        await _sleep(stop, poll)


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    """Sleep, waking at once when the app shuts down."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


# Sending.


def _due() -> list[str]:
    """Queued messages whose undo window has closed."""
    with session_scope() as db:
        return list(db.scalars(
            select(MailOutgoing.id).where(MailOutgoing.status == "queued", MailOutgoing.send_at <= now_ms())
            .order_by(MailOutgoing.send_at).limit(10)
        ))


@dataclass
class _Job:
    """One send, detached from the session: SQLite must not hold a write lock
    across an SMTP conversation."""

    account: MailAccount
    message: Any
    bcc: list[str]
    guard: Guard
    folder: str | None
    #: For an Outlook account: the message as the bridge sends it.
    outlook: dict[str, Any] | None = None


def sender_name(account: MailAccount) -> str:
    name = (account.name or "").strip()
    return "" if not name or "@" in name else name


def _claim(outgoing_id: str) -> _Job | None:
    """Move one row to `sending`, committed before the socket opens, so two
    overlapping ticks can never send the same message twice."""
    guard = _guard()
    with session_scope() as db:
        row = db.get(MailOutgoing, outgoing_id)
        if row is None or row.status != "queued":
            return None
        account = db.get(MailAccount, row.account_id)
        if account is None:
            row.status = "failed"
            row.error = "The account this was written from no longer exists."
            return None
        row.status = "sending"
        row.attempts = int(row.attempts or 0) + 1
        # Inline parts first, in the order their cid: numbers were given.
        files = list(db.scalars(select(MailUpload).where(MailUpload.outgoing_id == row.id)
                                .order_by(MailUpload.inline.desc(), MailUpload.created_at)))
        if account.is_outlook:
            from src import outlookmail

            job = _Job(account=account, message=None, bcc=row.loads(row.bcc_json, []), guard=guard, folder=None,
                       outlook=outlookmail.outgoing_mail(db, row, files))
            db.flush()
            db.expunge(account)
            return job
        try:
            message = mailsend.build(
                sender=(account.address or account.smtp_username or account.username or ""),
                sender_name=sender_name(account), to=row.loads(row.to_json, []), cc=row.loads(row.cc_json, []),
                subject=row.subject or "", body=row.body or "", html=row.html or "", attachments=files,
                in_reply_to=row.in_reply_to or "", references=row.references or "",
            )
        except AthenaError as exc:
            row.status = "failed"
            row.error = exc.message
            return None
        job = _Job(account=account, message=message, bcc=row.loads(row.bcc_json, []), guard=guard,
                   folder=mailsync.sent_folder(account))
        db.flush()
        db.expunge(account)
        return job


def _finish(outgoing_id: str, error: str | None, *, retry: bool = True) -> None:
    with session_scope() as db:
        row = db.get(MailOutgoing, outgoing_id)
        if row is None:
            return
        if error is None:
            row.status = "sent"
            row.sent_at = now_ms()
            row.error = None
            if row.reply_to_id:
                original = db.get(MailMessage, row.reply_to_id)
                if original is not None:
                    original.answered = True
            # The copy in Sent carries the files now.
            db.execute(delete(MailUpload).where(MailUpload.outgoing_id == row.id))
            return
        row.error = error
        # Safe to retry: `sending` was committed first, so a message that left is never here.
        row.status = "failed" if not retry or int(row.attempts or 0) >= MAX_ATTEMPTS else "queued"
        row.send_at = now_ms() + 60_000


def _send_one(outgoing_id: str) -> None:
    """Take one row from queued to sent, or record why not. Runs in a thread."""
    job = _claim(outgoing_id)
    if job is None:
        return
    try:
        if job.outlook is not None:
            from src import outlookmail

            # Outlook files it in Sent Items; the next pass brings it here.
            outlookmail.send(job.account, job.outlook)
        else:
            mailsend.send(job.account, job.message, bcc=job.bcc, guard=job.guard)
    except AthenaError as exc:
        # Outlook that stopped answering may still send it: never try a second time.
        _finish(outgoing_id, exc.message, retry=not (job.outlook is not None and exc.message == _outlook_timeout()))
        return
    except Exception as exc:  # noqa: BLE001  the row says what happened
        _finish(outgoing_id, f"The message could not be sent ({type(exc).__name__}).")
        return
    _finish(outgoing_id, None)
    _file_in_sent(job)


def _outlook_timeout() -> str:
    from src import outlookbridge

    return outlookbridge.TIMED_OUT


def _file_in_sent(job: _Job) -> None:
    """Copy the sent message into Sent. Best effort, after the send: a server
    that refuses the APPEND has not stopped the message from arriving."""
    if not job.folder or not job.account.can_connect or job.outlook is not None:
        return
    try:
        client = mail.connect(job.account, guard=job.guard)
        try:
            mail.append(client, job.folder, job.message.as_bytes())
        finally:
            mail.close(client)
    except Exception as exc:  # noqa: BLE001  server-dependent
        log.info("could not file the sent message: %s", type(exc).__name__)


def send_due() -> int:
    """Send everything that is due, now. For the outbox loop and for tests."""
    ids = _due()
    for outgoing_id in ids:
        _send_one(outgoing_id)
    return len(ids)


async def _outbox_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            for outgoing_id in await asyncio.to_thread(_due):
                await asyncio.to_thread(_send_one, outgoing_id)
        except Exception as exc:  # noqa: BLE001  the loop must never die
            log.warning("outbox tick failed: %s", type(exc).__name__)
        await _sleep(stop, OUTBOX_TICK)


async def _index_loop(stop: asyncio.Event) -> None:
    """Build and keep the full-text index, a batch at a time."""
    from src import mailindex

    while not stop.is_set():
        try:
            def batch() -> int:
                with session_scope() as db:
                    return mailindex.index_batch(db, mailsync.mail_prefs(db))

            changed = await asyncio.to_thread(batch)
        except Exception as exc:  # noqa: BLE001  the loop must never die
            log.warning("mail index pass failed: %s", type(exc).__name__)
            changed = 0
        await _sleep(stop, INDEX_PAUSE if changed else INDEX_IDLE)


# Lifecycle.


class Worker:
    """One task per account (IDLE blocks), plus the outbox and the index."""

    def __init__(self) -> None:
        self.stop = asyncio.Event()
        self.tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        def accounts() -> list[str]:
            with session_scope() as db:
                return [a.id for a in db.scalars(select(MailAccount)) if a.enabled is not False and a.can_connect]

        ids = await asyncio.to_thread(accounts)
        for account_id in ids:
            self.tasks.append(asyncio.create_task(_account_loop(account_id, self.stop)))
        self.tasks.append(asyncio.create_task(_outbox_loop(self.stop)))
        self.tasks.append(asyncio.create_task(_index_loop(self.stop)))

    async def restart(self) -> None:
        await self.shutdown()
        self.stop = asyncio.Event()
        self.tasks = []
        await self.start()

    async def shutdown(self) -> None:
        self.stop.set()
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.tasks = []


worker: Worker | None = None
_LOOP: asyncio.AbstractEventLoop | None = None


def enabled() -> bool:
    return os.environ.get("ATHENA_LITE_MAIL_WORKER", "1").strip() not in {"0", "false", "off", "no"}


async def start_worker() -> Worker | None:
    global worker, _LOOP
    if not enabled():
        return None
    if worker is not None:
        return worker
    _LOOP = asyncio.get_running_loop()
    worker = Worker()
    await worker.start()
    return worker


async def stop_worker() -> None:
    global worker, _LOOP
    if worker is not None:
        await worker.shutdown()
    worker = None
    _LOOP = None


def notify_accounts_changed() -> None:
    """Ask the worker to re-read the account list, if one runs. Safe from any
    thread; never waits and never raises."""
    current = worker
    if current is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = _LOOP
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(lambda: loop.create_task(current.restart()))
        return
    loop.create_task(current.restart())
