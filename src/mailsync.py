"""One folder, fetched and reconciled against what is already stored.

Shared by the sync route and the background worker. A message already held
is updated in flags only (read, starred, answered): a UID within a folder
names one message for as long as UIDVALIDITY holds.

Also here: the "fetch everything" batches, attachments (kept with their
message, or fetched from the server when opened), storage figures, and the
special folders (Trash, Sent) an account has.
"""

from __future__ import annotations

import contextlib
import logging
import re
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from core.database import MailAccount, MailDraft, MailMessage, MailPart, get_pref, new_id, now_ms
from core.egress import Guard, policy_from
from core.exceptions import AthenaError, BadRequest
from src import mail

log = logging.getLogger("athena.mailsync")


def guard_for(db: Session, *, account: bool = True) -> Guard:
    """The app's guard. A mail server the person added counts as turned on
    (`account=True`); an image host named by a sender does not."""
    return Guard(policy_from(get_pref(db, "networkPolicy", "open")), endpoint_enabled=account,
                 allowed_hosts=frozenset(get_pref(db, "allowedHosts", []) or []))


def mail_prefs(db: Session) -> dict[str, Any]:
    """The mail preferences, with their defaults."""
    defaults = {"mailRender": "always", "mailKeepAttachments": "new", "mailAutoFetch": True, "mailPollSeconds": 300,
                "mailIdle": True, "mailSendMode": "undo", "mailSendDelay": 300, "mailMarkRead": True,
                "mailSyncLimit": mail.DEFAULT_LIMIT, "mailIndexLimit": 5_000}
    return {key: get_pref(db, key, value) for key, value in defaults.items()}


@dataclass
class SyncResult:
    fetched: int = 0
    fresh: list[MailMessage] = field(default_factory=list)
    folders: list[Any] = field(default_factory=list)
    unread: dict[str, int] = field(default_factory=dict)
    #: Rows whose flags changed on the server since the last look.
    updated: int = 0


def store_parts(db: Session, message_id: str, inline: list[dict[str, Any]]) -> None:
    """Replace a message's inline images, so a re-sync never doubles them."""
    db.execute(delete(MailPart).where(MailPart.message_id == message_id, MailPart.kind == "inline"))
    for index, part in enumerate(inline):
        db.add(MailPart(
            id=new_id(), message_id=message_id, kind="inline", idx=index,
            content_id=str(part.get("cid") or "")[:255],
            content_type=str(part.get("type") or "application/octet-stream")[:120],
            name=str(part.get("name") or "")[:255], size_bytes=len(part.get("data") or b""),
            data=part.get("data") or b"", created_at=now_ms(),
        ))


#: What the sync keeps of attachments: `new` (mail as it arrives, and any
#: attachment opened later), `all` (the backfilled history too), `off`
#: (names and sizes only; opening one fetches it).
KEEP_ATTACHMENTS = ("new", "all", "off")


def keep_setting(prefs: dict[str, Any] | None) -> str:
    value = str((prefs or {}).get("mailKeepAttachments") or "new")
    return value if value in KEEP_ATTACHMENTS else "new"


def store_files(db: Session, message_id: str, files: list[dict[str, Any]]) -> None:
    """Keep a message's attachments with it, replacing any kept before."""
    db.execute(delete(MailPart).where(MailPart.message_id == message_id, MailPart.kind == "attachment"))
    for item in files:
        db.add(MailPart(
            id=new_id(), message_id=message_id, kind="attachment", idx=int(item.get("index") or 0), content_id="",
            content_type=str(item.get("type") or "application/octet-stream")[:120],
            name=str(item.get("name") or "attachment")[:255], size_bytes=len(item.get("data") or b""),
            data=item.get("data") or b"", created_at=now_ms(),
        ))


def stored_file(db: Session, message_id: str, index: int) -> MailPart | None:
    return db.scalars(
        select(MailPart).where(MailPart.message_id == message_id, MailPart.kind == "attachment", MailPart.idx == index).limit(1)
    ).first()


def _new_row(account: MailAccount, folder: str, item: mail.Fetched) -> MailMessage:
    return MailMessage(
        id=new_id(), account_id=account.id, folder=folder, uid=item.uid,
        message_id=item.message_id or None, in_reply_to=item.in_reply_to or None, references=item.references or None,
        subject=item.subject, from_name=item.from_name, from_address=item.from_address,
        to_json=MailMessage.dumps(item.to), cc_json=MailMessage.dumps(item.cc), date_at=item.date_at,
        body=item.body, html=item.html or None, snippet=item.snippet,
        attachments_json=MailMessage.dumps(item.attachments), size_bytes=item.size_bytes,
        seen=item.seen, flagged=item.flagged, answered=item.answered, created_at=now_ms(),
    )


def _store_new(db: Session, row: MailMessage, item: mail.Fetched, *, keep_files: bool) -> None:
    db.add(row)
    if item.inline or (keep_files and item.files):
        db.flush()
        if item.inline:
            store_parts(db, row.id, item.inline)
        if keep_files and item.files:
            store_files(db, row.id, item.files)


#: One sync or backfill per folder at a time. Adding an Outlook mailbox starts
#: the worker's sync and the page's sync together; without this both store
#: the same mail and the second fails on the unique (account, folder, uid).
_folder_locks: dict[tuple[str, str], threading.Lock] = {}
_folder_locks_guard = threading.Lock()


@contextlib.contextmanager
def folder_lock(db: Session, account: MailAccount, folder: str) -> Iterator[None]:
    """Wait for any other sync of this folder, then read the account afresh so
    this one sees what the other stored."""
    key = (str(account.id), folder)
    with _folder_locks_guard:
        lock = _folder_locks.setdefault(key, threading.Lock())
    with lock:
        if account in db and not db.is_modified(account):
            db.refresh(account)
        yield


def sync_folder(
    db: Session,
    account: MailAccount,
    *,
    folder: str = "INBOX",
    limit: int = mail.DEFAULT_LIMIT,
    guard: Guard | None = None,
    client: Any = None,
    keep_files: bool = True,
) -> SyncResult:
    """Fetch the newest `limit` messages of `folder` and bring the database in
    line. See `_sync_folder`. New messages in the inbox are handed to the
    schedules that wait for mail (src/scheduler.py), except on an account's
    first sync, which only brings in what was already there."""
    with folder_lock(db, account, folder):
        first = account.last_sync_at is None
        result = _sync_folder(db, account, folder=folder, limit=limit, guard=guard, client=client, keep_files=keep_files)
    if result.fresh and not first and _is_inbox(account, folder):
        from src import mailsave

        try:
            mailsave.auto_save(db, account, result.fresh)
        except Exception:  # noqa: BLE001  saving attachments never fails a sync
            log.exception("saving attachments of new mail failed")
    if result.fresh:
        from src import scheduler

        try:
            scheduler.note_mail(folder, result.fresh, first=first)
        except Exception:  # noqa: BLE001  a schedule never fails a sync
            log.exception("handing new mail to the schedules failed")
    return result


def _is_inbox(account: MailAccount, folder: str) -> bool:
    """The folder new mail arrives in: INBOX on IMAP, the Inbox in Outlook."""
    return str(folder).upper() == "INBOX" or str(folder).split("/")[-1].lower() == "inbox"


def _sync_folder(
    db: Session,
    account: MailAccount,
    *,
    folder: str = "INBOX",
    limit: int = mail.DEFAULT_LIMIT,
    guard: Guard | None = None,
    client: Any = None,
    keep_files: bool = True,
) -> SyncResult:
    """Fetch the newest `limit` messages of `folder` and bring the database in
    line. A passed `client` is reused and left open for its owner. An Outlook
    account is read through Outlook instead (`src/outlookmail.py`)."""
    if getattr(account, "is_outlook", False):
        from src import outlookmail

        return outlookmail.sync_folder(db, account, folder=folder, limit=limit, keep_files=keep_files)
    owned = client is None
    if client is None:
        client = mail.connect(account, guard=guard)
    try:
        fetched = mail.fetch(client, folder, limit=limit)
        folders = mail.list_folders(client)
        special = mail.special_folders(folders)
        # Only folders that hold mail, and only the first forty: STATUS is a round trip each.
        unread = mail.unread_counts(client, [f.name for f in folders if f.selectable][:40])
    finally:
        if owned:
            mail.close(client)

    existing: dict[int, MailMessage] = {}
    uids = sorted({item.uid for item in fetched})
    for offset in range(0, len(uids), 500):
        for row in db.scalars(select(MailMessage).where(
            MailMessage.account_id == account.id, MailMessage.folder == folder,
            MailMessage.uid.in_(uids[offset:offset + 500]),
        )):
            existing[row.uid] = row

    result = SyncResult(fetched=len(fetched), folders=folders, unread=unread)
    for item in fetched:
        row = existing.get(item.uid)
        if row is not None:
            if (bool(row.seen), bool(row.flagged), bool(row.answered)) != (item.seen, item.flagged, item.answered):
                result.updated += 1
            row.seen, row.flagged, row.answered = item.seen, item.flagged, item.answered
            continue
        row = _new_row(account, folder, item)
        _store_new(db, row, item, keep_files=keep_files)
        result.fresh.append(row)

    account.folders_json = MailAccount.dumps([f.to_dict() for f in folders])
    if special:
        account.special_json = MailAccount.dumps(special)
    if unread:
        account.unread_json = MailAccount.dumps(unread)
    account.last_sync_at = now_ms()
    account.last_error = None
    account.fail_count = 0
    db.commit()
    return result


# Fetching everything.

#: Messages per batch during a backfill: progress moves visibly and a dropped
#: connection costs one batch.
BATCH = 100


def missing_uids(db: Session, account_id: str, folder: str, uids: list[int]) -> list[int]:
    """Which of `uids` are not stored yet, newest first."""
    held = set(db.scalars(select(MailMessage.uid).where(MailMessage.account_id == account_id, MailMessage.folder == folder)))
    return sorted((uid for uid in uids if uid not in held), reverse=True)


def backfill_batch(
    db: Session, account: MailAccount, *, folder: str, guard: Guard | None = None, batch: int = BATCH, keep_files: bool = False,
) -> tuple[int, int, list[MailMessage]]:
    """Fetch one batch of what is missing. Returns (stored, still missing, rows)."""
    with folder_lock(db, account, folder):
        return _backfill_batch(db, account, folder=folder, guard=guard, batch=batch, keep_files=keep_files)


def _backfill_batch(
    db: Session, account: MailAccount, *, folder: str, guard: Guard | None = None, batch: int = BATCH, keep_files: bool = False,
) -> tuple[int, int, list[MailMessage]]:
    if getattr(account, "is_outlook", False):
        from src import outlookmail

        return outlookmail.backfill_batch(db, account, folder=folder, batch=batch, keep_files=keep_files)
    client = mail.connect(account, guard=guard)
    try:
        wanted = missing_uids(db, account.id, folder, mail.all_uids(client, folder))
        if not wanted:
            return 0, 0, []
        chunk = wanted[:batch]
        fetched = mail.fetch_uids(client, folder, chunk)
    finally:
        mail.close(client)

    fresh: list[MailMessage] = []
    for item in fetched:
        row = _new_row(account, folder, item)
        _store_new(db, row, item, keep_files=keep_files)
        fresh.append(row)
    db.commit()
    return len(fresh), max(0, len(wanted) - len(chunk)), fresh


def refetch(db: Session, account: MailAccount, message: MailMessage, *, guard: Guard | None = None, keep_files: bool = True) -> MailMessage:
    """The message again from the server, parsed as mail is parsed now."""
    if getattr(account, "is_outlook", False):
        from src import outlookmail

        return outlookmail.refetch(db, account, message, keep_files=keep_files)
    if not account.can_connect:
        raise BadRequest("That account has no password saved.")
    client = mail.connect(account, guard=guard)
    try:
        fetched = mail.fetch_uids(client, message.folder or "INBOX", [int(message.uid)])
    finally:
        mail.close(client)
    if not fetched:
        raise BadRequest("The server no longer has that message.")
    item = fetched[0]
    message.body = item.body
    message.html = item.html or None
    message.snippet = item.snippet
    message.references = item.references or None
    message.attachments_json = MailMessage.dumps(item.attachments)
    message.size_bytes = item.size_bytes
    store_parts(db, message.id, item.inline)
    if keep_files and item.files:
        store_files(db, message.id, item.files)
    else:
        db.execute(delete(MailPart).where(MailPart.message_id == message.id, MailPart.kind == "attachment"))
    db.commit()
    return message


# Attachments.


def attachment_bytes(
    db: Session, account: MailAccount, message: MailMessage, index: int, *, guard: Guard | None = None, keep: str = "new",
) -> tuple[str, str, bytes]:
    """(name, type, bytes) of one attachment: from the kept copy, else from
    the server, and then kept for next time unless keeping is off."""
    listed = message.loads(message.attachments_json, []) or []
    if index < 0 or index >= len(listed):
        raise BadRequest("That message has no attachment at that position.")
    part = stored_file(db, message.id, index)
    if part is not None and part.data:
        return str(part.name or "attachment"), str(part.content_type or "application/octet-stream"), bytes(part.data)
    if getattr(account, "is_outlook", False):
        from src import outlookmail

        return outlookmail.attachment_bytes(db, account, message, index, keep=keep)
    if not account.can_connect:
        raise BadRequest("That attachment was not kept and the account has no password saved.")
    client = mail.connect(account, guard=guard)
    try:
        name, mime, payload = mail.fetch_attachment(client, message.folder or "INBOX", int(message.uid), index)
    finally:
        mail.close(client)
    if keep != "off" and payload and len(payload) <= mail.MAX_ATTACHMENT_BYTES:
        db.add(MailPart(id=new_id(), message_id=message.id, kind="attachment", idx=index, content_id="",
                        content_type=str(mime or "application/octet-stream")[:120], name=str(name or "attachment")[:255],
                        size_bytes=len(payload), data=payload, created_at=now_ms()))
        db.commit()
    return name, mime, payload


def safe_filename(name: str) -> str:
    base = Path(str(name or "attachment").replace("\\", "/")).name
    base = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", base).strip(" .") or "attachment"
    return base[:150]


def read_attachment(
    db: Session, account: MailAccount, message: MailMessage, index: int, *, guard: Guard | None = None,
    keep: str = "new", limit: int = 60_000, hints: bool = False, rows: str | None = None, sheet: str | None = None,
) -> dict[str, Any]:
    """An attachment's text, read with `src/office.py` from a temporary copy.
    `hints`, `rows` and `sheet` are read_file's, for the model."""
    from src import office

    name, mime, payload = attachment_bytes(db, account, message, index, guard=guard, keep=keep)
    out: dict[str, Any] = {"name": name, "mime": mime, "bytes": len(payload)}
    with tempfile.TemporaryDirectory(prefix="athena-mail-") as folder:
        path = Path(folder) / safe_filename(name)
        path.write_bytes(payload)
        try:
            read = office.read_file(path, max_chars=max(1, int(limit)), hints=hints, rows=rows, sheet=sheet)
        except AthenaError as exc:
            return {**out, "kind": "", "text": "", "truncated": False, "note": exc.message, "summary": name}
    return {**out, "kind": read["kind"], "text": read["text"], "truncated": read["truncated"], "summary": name}


# Storage.


def storage(db: Session) -> dict[str, Any]:
    """What the mail cache weighs, measured."""
    counted = db.execute(select(
        func.count(MailMessage.id),
        func.sum(func.length(func.coalesce(MailMessage.body, ""))),
        func.sum(func.length(func.coalesce(MailMessage.html, ""))),
    )).one()
    parts = db.execute(select(func.count(MailPart.id), func.sum(func.coalesce(MailPart.size_bytes, 0)))).one()
    messages, text, html, images = int(counted[0] or 0), int(counted[1] or 0), int(counted[2] or 0), int(parts[1] or 0)
    return {
        "messages": messages, "textBytes": text, "htmlBytes": html, "inlineImages": int(parts[0] or 0),
        "inlineBytes": images, "totalBytes": text + html + images,
        "perMessage": int((text + html + images) / messages) if messages else 0, "databaseBytes": _database_bytes(),
    }


def _database_bytes() -> int:
    from core import config

    try:
        return config.settings.db_path.stat().st_size
    except OSError:
        return 0


def drop_html_before(db: Session, cutoff_ms: int) -> tuple[int, int]:
    """Forget the markup and stored parts of mail older than `cutoff_ms`. The
    text stays, so those messages are still readable and searchable."""
    old = (MailMessage.date_at.is_not(None), MailMessage.date_at < cutoff_ms, MailMessage.html.is_not(None))
    sized = list(db.execute(select(MailMessage.id, func.length(MailMessage.html)).where(*old)))
    if not sized:
        return 0, 0
    ids = [message_id for message_id, _size in sized]
    freed = sum(int(size or 0) for _id, size in sized)
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        freed += int(db.scalar(select(func.sum(func.coalesce(MailPart.size_bytes, 0))).where(MailPart.message_id.in_(batch))) or 0)
        db.execute(update(MailMessage).where(MailMessage.id.in_(batch)).values(html=None))
        db.execute(delete(MailPart).where(MailPart.message_id.in_(batch)))
    db.commit()
    return len(ids), freed


def forget(db: Session, message_ids: list[str]) -> None:
    """Remove cached messages with their drafts, parts and index entries."""
    if not message_ids:
        return
    from src import mailindex

    for offset in range(0, len(message_ids), 500):
        batch = message_ids[offset:offset + 500]
        db.execute(delete(MailDraft).where(MailDraft.message_id.in_(batch)))
        db.execute(delete(MailPart).where(MailPart.message_id.in_(batch)))
        db.execute(delete(MailMessage).where(MailMessage.id.in_(batch)))
    db.commit()
    mailindex.forget(db, list(message_ids))


# Folders.


def folder_names(account: MailAccount) -> list[str]:
    out: list[str] = []
    for entry in account.loads(account.folders_json, []) or []:
        if isinstance(entry, str):
            out.append(entry)
        elif isinstance(entry, dict) and entry.get("name"):
            out.append(str(entry["name"]))
    return out


def selectable_folders(account: MailAccount) -> list[str]:
    """Wire names of every folder that can hold mail, INBOX first."""
    names: list[str] = []
    for entry in account.loads(account.folders_json, []) or []:
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict) and entry.get("name") and entry.get("selectable", True):
            names.append(str(entry["name"]))
    names = [name for name in names if name]
    names.sort(key=lambda name: name.upper() != "INBOX")
    return names


def trash_folder(account: MailAccount) -> str | None:
    """Where deleting sends things: SPECIAL-USE first, then the name, else None."""
    special = account.loads(account.special_json, {}) or {}
    named = str(special.get("trash") or "").strip()
    if named:
        return named
    return mail.guess_trash(folder_names(account))


def sent_folder(account: MailAccount) -> str | None:
    special = account.loads(account.special_json, {}) or {}
    named = str(special.get("sent") or "").strip()
    if named:
        return named
    for folder in folder_names(account):
        tail = folder.lower().rsplit("/", 1)[-1].rsplit(".", 1)[-1]
        if tail in {"sent", "sent items", "sent mail", "sent messages", "skickat", "gesendet"}:
            return folder
    return None
