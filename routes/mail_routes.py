"""Mail: accounts, sync, reading, folders, drafts, the outbox and sending.

**Sending is a row.** `POST /mail/send` writes a `MailOutgoing` row and
returns; the worker in `src/mailwork.py` sends it once `send_at` has passed.

**Remote images come through the app, by index.** The page's CSP allows
images from the app only. `/messages/{id}/remote/{index}` fetches image
`index` of the message's own sanitised HTML, through the guard, re-checking
every redirect. It never takes a URL, so it cannot be used as a proxy.

**Blocking work runs in a thread.** `imaplib` blocks, so handlers that talk
to a server are plain `def` and FastAPI runs them in its thread pool.

Passwords are write-only: no response ever carries one.

**Outlook accounts go through Outlook.** For an account on "Outlook on this
PC" (`provider` "outlook") every action below is handed to
`src/outlookmail.py`, which asks classic Outlook through the COM bridge.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Body, Depends, File, Form, Response, UploadFile
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from core import netlog
from core.database import (
    MailAccount,
    MailDraft,
    MailMessage,
    MailNewDraft,
    MailOutgoing,
    MailPart,
    MailUpload,
    get_db,
    get_pref,
    new_id,
    now_ms,
)
from core.egress import HostScope, assert_allowed
from core.exceptions import AthenaError, BadRequest, EgressDenied, NotFound
from src import mail, mailcompose, mailhtml, mailindex, mailsend, mailservice, mailsync, outlookbridge, outlookmail

log = logging.getLogger("athena.routes.mail")

router = APIRouter(prefix="/mail", tags=["mail"])

#: Rows per page of the list.
LIST_LIMIT = 200
#: The image proxy's wait and the most it carries.
IMAGE_TIMEOUT = 15.0
MAX_IMAGE_BYTES = 8_000_000
#: What the image proxy and the inline route serve. No SVG: it is markup.
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp", "image/x-icon",
               "image/vnd.microsoft.icon"}
#: Attachment types served as plain downloads, whatever the message says.
ACTIVE_TYPES = {"text/html", "image/svg+xml", "application/xhtml+xml", "text/xml", "application/xml", "text/javascript",
                "application/javascript"}
#: How long an upload no message claimed is kept.
UPLOAD_TTL_MS = 24 * 60 * 60 * 1000


def _account(db: Session, account_id: str) -> MailAccount:
    return mailservice.account_or_404(db, account_id)


def _message(db: Session, message_id: str) -> MailMessage:
    row = db.get(MailMessage, message_id)
    if row is None:
        raise NotFound("No such message.")
    return row


def _wake_worker() -> None:
    from src import mailwork

    mailwork.notify_accounts_changed()


def _needs_password(account: MailAccount) -> None:
    if account.enabled is False:
        raise BadRequest(f"{account.name} is switched off.")
    if account.is_outlook and not account.can_connect:
        raise BadRequest(f"{account.name} is not linked to a mailbox in Outlook.")
    if not account.can_connect:
        raise BadRequest(f"{account.name} has no password saved.")


def _int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise BadRequest(f"'{value}' is not a number.") from exc


# Accounts.


@router.get("/accounts")
def list_accounts(db: Session = Depends(get_db)) -> dict[str, Any]:
    prefs = mailsync.mail_prefs(db)
    accounts = []
    for row in db.scalars(select(MailAccount).order_by(MailAccount.created_at)):
        item = row.to_dict()
        # The signature also travels as a tree, so the composer builds it with elements.
        item["signatureNodes"] = mailhtml.sanitise(row.signature)["nodes"] if row.signature else []
        accounts.append(item)
    return {
        "accounts": accounts,
        "settings": {
            "mailSyncLimit": int(prefs["mailSyncLimit"] or mail.DEFAULT_LIMIT),
            "mailRender": str(prefs["mailRender"] or "always"),
            "mailKeepAttachments": mailsync.keep_setting(prefs),
            "mailAutoFetch": bool(prefs["mailAutoFetch"]),
            "mailPollSeconds": int(prefs["mailPollSeconds"] or 300),
            "mailIdle": bool(prefs["mailIdle"]),
            "mailSendMode": str(prefs["mailSendMode"] or "undo"),
            "mailSendDelay": int(prefs["mailSendDelay"] or 0),
            "mailMarkRead": bool(prefs["mailMarkRead"]),
            "mailIndexLimit": mailindex.limit_from(prefs),
            "mailIndex": mailindex.status(db, prefs),
        },
    }


@router.get("/outlook/status")
def outlook_status() -> dict[str, Any]:
    """Whether classic Outlook on this PC can be used, and its mailboxes."""
    return outlookbridge.default().status()


@router.get("/guess")
def guess(email: str = "") -> dict[str, Any]:
    """Server settings for an address, for fields the person can see and change."""
    return mailsend.guess_servers(email)


@router.post("/accounts")
def upsert_account(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Add or edit an account. Blank passwords leave the saved ones alone;
    blank servers are guessed from the address. `{"provider": "outlook",
    "store": id}` adds a mailbox in Outlook on this PC."""
    if payload.get("provider") == "outlook" and not payload.get("id"):
        account = outlookmail.add_account(db, payload)
        _wake_worker()
        return {"account": account.to_dict()}
    if payload.get("id"):
        existing = _account(db, str(payload["id"]))
        if existing.is_outlook:
            return _edit_outlook(db, existing, payload)
    address = str(payload.get("address") or "").strip()[:255]
    guessed = mailsend.guess_servers(address) if address else {}
    host = str(payload.get("host") or guessed.get("imapHost") or "").strip()[:255]
    if not host:
        raise BadRequest("A mail account needs a server address.")
    if guessed and guessed.get("supported") is False and host == guessed.get("imapHost"):
        raise BadRequest(str(guessed.get("note")))
    use_tls = bool(payload.get("useTls", guessed.get("imapTls", True)))
    username = str(payload.get("username") or "").strip()[:255] or address

    account = None
    if payload.get("id"):
        account = _account(db, str(payload["id"]))
    else:
        # The same mailbox saved twice is one account.
        account = db.scalars(select(MailAccount).where(MailAccount.host == host, MailAccount.username == username)).first()
        if account is None:
            account = MailAccount(id=new_id(), name="", host="", created_at=now_ms())
            db.add(account)

    account.name = str(payload.get("name") or "").strip()[:120] or address or host
    account.address = address
    account.host = host
    account.port = _int(payload.get("port")) or (guessed.get("imapPort") if guessed and not payload.get("host") else None) or (993 if use_tls else 143)
    account.use_tls = use_tls
    account.username = username
    if "enabled" in payload:
        account.enabled = bool(payload.get("enabled"))
    elif account.enabled is None:
        account.enabled = True
    if payload.get("password"):
        account.password = str(payload["password"])

    smtp_host = str(payload.get("smtpHost") or "").strip()[:255]
    if not smtp_host and "smtpHost" not in payload:
        smtp_host = str(guessed.get("smtpHost") or "") if guessed else ""
    smtp_tls = bool(payload.get("smtpUseTls", guessed.get("smtpTls", True) if guessed else True))
    account.smtp_host = smtp_host or None
    account.smtp_port = _int(payload.get("smtpPort")) or (guessed.get("smtpPort") if guessed and not payload.get("smtpHost") else None) or (465 if smtp_tls else 587)
    account.smtp_use_tls = smtp_tls
    account.smtp_username = str(payload.get("smtpUsername") or "").strip()[:255] or None
    if payload.get("smtpPassword"):
        account.smtp_password = str(payload["smtpPassword"])
    if "idleEnabled" in payload:
        account.idle_enabled = bool(payload.get("idleEnabled"))
    signature = str(payload.get("signature") or "")
    if "signature" in payload:
        account.signature = (mailcompose.clean(signature, embed=False)["html"] or None) if signature.strip() else None
    if "signatureAuto" in payload:
        account.signature_auto = bool(payload.get("signatureAuto"))
    # A re-typed password gets another go at once.
    account.fail_count = 0
    account.updated_at = now_ms()
    db.commit()
    _wake_worker()
    return {"account": account.to_dict()}


def _edit_outlook(db: Session, account: MailAccount, payload: dict[str, Any]) -> dict[str, Any]:
    """An Outlook account has no servers or password to edit: its name, its
    signature and whether it is on."""
    if str(payload.get("name") or "").strip():
        account.name = str(payload["name"]).strip()[:120]
    if "enabled" in payload:
        account.enabled = bool(payload.get("enabled"))
    if "signature" in payload:
        signature = str(payload.get("signature") or "")
        account.signature = (mailcompose.clean(signature, embed=False)["html"] or None) if signature.strip() else None
    if "signatureAuto" in payload:
        account.signature_auto = bool(payload.get("signatureAuto"))
    account.fail_count = 0
    account.updated_at = now_ms()
    db.commit()
    _wake_worker()
    return {"account": account.to_dict()}


@router.delete("/accounts/{account_id}")
def delete_account(account_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Remove the account and everything cached from it."""
    account = _account(db, account_id)
    ids = list(db.scalars(select(MailMessage.id).where(MailMessage.account_id == account_id)))
    mailsync.forget(db, ids)
    outgoing = list(db.scalars(select(MailOutgoing.id).where(MailOutgoing.account_id == account_id)))
    if outgoing:
        db.execute(delete(MailUpload).where(MailUpload.outgoing_id.in_(outgoing)))
    db.execute(delete(MailUpload).where(MailUpload.account_id == account_id))
    db.execute(delete(MailOutgoing).where(MailOutgoing.account_id == account_id))
    db.execute(delete(MailNewDraft).where(MailNewDraft.account_id == account_id))
    db.delete(account)
    db.commit()
    _wake_worker()
    return {"ok": True, "deletedMessages": len(ids)}


@router.post("/accounts/{account_id}/test")
def test_account(account_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Connect, log in, list folders, disconnect. A failure is a sentence, not an error page."""
    account = _account(db, account_id)
    if account.is_outlook:
        return outlookmail.test(db, account)
    if not account.can_connect:
        return {"ok": False, "error": "No password saved for this account yet."}
    try:
        client = mail.connect(account, guard=mailsync.guard_for(db))
    except AthenaError as exc:
        account.last_error = exc.message
        db.commit()
        return {"ok": False, "error": exc.message}
    try:
        folders = mail.list_folders(client)
    finally:
        mail.close(client)
    account.folders_json = MailAccount.dumps([f.to_dict() for f in folders])
    special = mail.special_folders(folders)
    if special:
        account.special_json = MailAccount.dumps(special)
    account.last_error = None
    db.commit()
    return {"ok": True, "folders": [f.to_dict() for f in folders], "account": account.to_dict()}


@router.post("/accounts/{account_id}/sync")
def sync_account(account_id: str, payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Fetch a folder and store what is new. Re-syncing updates flags only."""
    account = _account(db, account_id)
    _needs_password(account)
    prefs = mailsync.mail_prefs(db)
    folder = str(payload.get("folder") or "INBOX").strip() or "INBOX"
    limit = _int(payload.get("limit")) or int(prefs["mailSyncLimit"] or mail.DEFAULT_LIMIT)
    try:
        result = mailsync.sync_folder(db, account, folder=folder, limit=limit, guard=mailsync.guard_for(db),
                                      keep_files=mailsync.keep_setting(prefs) != "off")
    except AthenaError as exc:
        db.rollback()
        account.last_error = exc.message
        account.fail_count = int(account.fail_count or 0) + 1
        db.commit()
        raise
    return {
        "ok": True, "fetched": result.fetched, "new": len(result.fresh), "updated": result.updated,
        "folders": [f.to_dict() for f in result.folders], "unread": result.unread, "account": account.to_dict(),
    }


@router.post("/accounts/{account_id}/backfill")
def start_backfill(account_id: str, payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Ask for a whole folder (or with scope "account", every folder) and
    return at once. The worker fetches it a batch at a time."""
    account = _account(db, account_id)
    _needs_password(account)
    folder = str(payload.get("folder") or "INBOX").strip() or "INBOX"
    state: dict[str, Any] = {"folder": folder, "running": True, "done": 0, "remaining": None, "error": None, "startedAt": now_ms()}
    if payload.get("scope") == "account":
        folders = mailsync.selectable_folders(account)
        if folders:
            state["folder"], state["queue"] = folders[0], folders[1:]
        state["scope"] = "account"
    account.backfill_json = MailAccount.dumps(state)
    db.commit()
    _wake_worker()
    return {"ok": True, "account": account.to_dict()}


@router.post("/accounts/{account_id}/backfill/stop")
def stop_backfill(account_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Stop after the batch in flight. What arrived stays."""
    account = _account(db, account_id)
    state = account.loads(account.backfill_json, {}) or {}
    state["running"] = False
    state["stoppedAt"] = now_ms()
    account.backfill_json = MailAccount.dumps(state)
    db.commit()
    return {"ok": True, "account": account.to_dict()}


@router.get("/storage")
def mail_storage(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"storage": mailsync.storage(db)}


@router.post("/storage/compact")
def compact_storage(payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Drop stored markup and images of mail older than `days`. Text and search stay."""
    days = max(1, min(3650, _int(payload.get("days"), 365) or 365))
    count, freed = mailsync.drop_html_before(db, now_ms() - days * 86_400_000)
    return {"ok": True, "messages": count, "freedBytes": freed, "storage": mailsync.storage(db)}


# Reading.


@router.get("/messages")
def list_messages(
    accountId: str = "", folder: str = "INBOX", q: str = "", before: int = 0, unread: bool = False, limit: int = LIST_LIMIT,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """A page of a folder, newest first. `before` is the date of the last row
    shown; the next page is what was sent before it."""
    limit = max(1, min(LIST_LIMIT, int(limit or LIST_LIMIT)))
    statement = select(MailMessage)
    if accountId:
        statement = statement.where(MailMessage.account_id == accountId)
    if folder:
        statement = statement.where(MailMessage.folder == folder)
    if unread:
        statement = statement.where(or_(MailMessage.seen.is_(False), MailMessage.seen.is_(None)))
    if q.strip():
        statement = statement.where(mailservice.search_condition(db, q))
    if before > 0:
        statement = statement.where(MailMessage.date_at < int(before))
    rows = list(db.scalars(statement.order_by(MailMessage.date_at.desc().nullslast()).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    counted = select(func.count()).select_from(MailMessage)
    reach = select(func.min(MailMessage.date_at))
    if accountId:
        counted, reach = counted.where(MailMessage.account_id == accountId), reach.where(MailMessage.account_id == accountId)
    if folder:
        counted, reach = counted.where(MailMessage.folder == folder), reach.where(MailMessage.folder == folder)
    oldest = db.scalar(reach) if accountId else None
    return {
        "messages": [m.to_dict() for m in rows],
        "total": int(db.scalar(counted) or 0),
        "oldest": int(oldest) if oldest else None,
        "more": more,
        "unread": mailservice.unread_by_folder(db, accountId) if accountId else {},
    }


@router.get("/messages/{message_id}")
def get_message(message_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The message, its reply draft, and when there is HTML a sanitised tree.
    The tree is made on every read, so a fix to the sanitiser reaches mail
    already stored. Remote image addresses stay on the server."""
    row = _message(db, message_id)
    draft = db.scalars(select(MailDraft).where(MailDraft.message_id == message_id).limit(1)).first()
    mode = str(get_pref(db, "mailRender", "always") or "always")
    payload: dict[str, Any] = {"message": row.to_dict(include_body=True), "draft": draft.to_dict() if draft else None, "render": mode}
    if mode != "text" and (row.html or "").strip():
        parts = db.scalars(select(MailPart).where(MailPart.message_id == message_id, MailPart.kind == "inline").order_by(MailPart.idx))
        tree = mailhtml.sanitise(row.html or "", inline={p.content_id: p.idx for p in parts if p.content_id})
        tree.pop("remote", None)
        payload["html"] = tree
    return payload


@router.get("/messages/{message_id}/inline/{index}")
def inline_part(message_id: str, index: int, db: Session = Depends(get_db)) -> Response:
    """One `cid:` image. It came inside the message, so no network is used."""
    part = db.scalars(select(MailPart).where(MailPart.message_id == message_id, MailPart.kind == "inline",
                                             MailPart.idx == index).limit(1)).first()
    if part is None or not part.data:
        raise NotFound("No such image.")
    content_type = str(part.content_type or "").split(";")[0].strip().lower()
    if content_type not in IMAGE_TYPES:
        raise BadRequest("That part is not an image that can be shown.")
    return Response(content=part.data, media_type=content_type,
                    headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


def _http_client() -> httpx.Client:
    """The client for remote images. A seam for tests."""
    return httpx.Client(timeout=IMAGE_TIMEOUT, follow_redirects=False, trust_env=False)


def _check_image_url(db: Session, url: str) -> None:
    destination = assert_allowed(url, mailsync.guard_for(db, account=False))
    # A sender must not use this route to reach this computer or your network.
    if destination.scope is not HostScope.PUBLIC:
        raise EgressDenied("Images from this computer or your own network are not loaded from mail.")


def _fetch_image(db: Session, url: str) -> tuple[str, bytes]:
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "image/*"}
    with netlog.purpose("mail images"), _http_client() as http:
        for _ in range(4):
            _check_image_url(db, url)
            with http.stream("GET", url, headers=headers) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location", "")
                    if not location:
                        raise BadRequest("That image redirected to nowhere.")
                    url = str(httpx.URL(url).join(location))
                    continue
                if response.status_code >= 400:
                    raise BadRequest(f"The image server answered {response.status_code}.")
                content_type = str(response.headers.get("content-type", "")).split(";")[0].strip().lower()
                if content_type not in IMAGE_TYPES:
                    raise BadRequest("That address did not return an image.")
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise BadRequest("That image is too large to show.")
                return content_type, bytes(data)
    raise BadRequest("That image redirected too many times.")


@router.get("/messages/{message_id}/remote/{index}")
def remote_image(message_id: str, index: int, db: Session = Depends(get_db)) -> Response:
    """Fetch remote image `index` of this message, because the person asked."""
    row = _message(db, message_id)
    urls = mailhtml.sanitise(row.html or "").get("remote", []) if (row.html or "").strip() else []
    if not 0 <= index < len(urls):
        raise NotFound("No such image.")
    try:
        content_type, data = _fetch_image(db, urls[index])
    except httpx.HTTPError as exc:
        raise BadRequest("Could not load that image.") from exc
    return Response(content=data, media_type=content_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def _attachment(db: Session, message_id: str) -> tuple[MailMessage, MailAccount, str]:
    message = _message(db, message_id)
    account = db.get(MailAccount, message.account_id)
    if account is None:
        raise BadRequest("That account is gone.")
    return message, account, mailsync.keep_setting(mailsync.mail_prefs(db))


@router.get("/messages/{message_id}/attachments/{index}")
def attachment_file(message_id: str, index: int, db: Session = Depends(get_db)) -> Response:
    """The attachment itself, as a download."""
    message, account, keep = _attachment(db, message_id)
    name, mime, payload = mailsync.attachment_bytes(db, account, message, index, guard=mailsync.guard_for(db), keep=keep)
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "._- ") or "attachment"
    media = str(mime or "").split(";")[0].strip().lower() or "application/octet-stream"
    if media in ACTIVE_TYPES or "html" in media or media.endswith("+xml") or "javascript" in media:
        # Never served as something the browser would run from the app's origin.
        media = "application/octet-stream"
    return Response(
        content=payload, media_type=media,
        headers={"Content-Disposition": f"attachment; filename=\"{safe}\"; filename*=UTF-8''{quote(name)}",
                 "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"},
    )


@router.get("/messages/{message_id}/attachments/{index}/text")
def attachment_text(message_id: str, index: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    """What an attachment says (PDF, Word, Excel, PowerPoint, CSV, text)."""
    message, account, keep = _attachment(db, message_id)
    return mailsync.read_attachment(db, account, message, index, guard=mailsync.guard_for(db), keep=keep)


@router.post("/messages/{message_id}/attachments/{index}/keep")
def attachment_keep(message_id: str, index: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Save the attachment into the Vault's Attachments folder."""
    vault_path = get_pref(db, "vaultPath")
    if not vault_path or not Path(vault_path).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    message, account, keep = _attachment(db, message_id)
    name, _mime, payload = mailsync.attachment_bytes(db, account, message, index, guard=mailsync.guard_for(db), keep=keep)
    folder = Path(vault_path) / "Attachments"
    folder.mkdir(exist_ok=True)
    target = folder / mailsync.safe_filename(name)
    stem, suffix, number = target.stem, target.suffix, 2
    while target.exists():
        target = folder / f"{stem} {number}{suffix}"
        number += 1
    target.write_bytes(payload)
    rel = f"Attachments/{target.name}"
    try:
        from src import vaultservice

        vaultservice.touch(rel)
    except Exception:  # noqa: BLE001  the index catches up on its next scan
        pass
    return {"ok": True, "path": rel, "name": target.name, "display": f"Vault/{rel}", "entry": {"path": rel, "name": target.name}}


@router.post("/messages/{message_id}/refetch")
def message_refetch(message_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The message fetched again from the server and parsed again."""
    message, account, keep = _attachment(db, message_id)
    row = mailsync.refetch(db, account, message, guard=mailsync.guard_for(db), keep_files=keep != "off")
    return {"ok": True, "message": row.to_dict(include_body=True)}


# Writing to the server.


@router.patch("/messages/{message_id}")
def flag_message(message_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Mark read or starred, here and on the server. If the server cannot be
    reached the change stands here and `serverError` says why."""
    row = _message(db, message_id)
    account = _account(db, row.account_id)
    seen = payload.get("seen", payload.get("read"))
    flagged = payload.get("flagged", payload.get("starred"))
    changes: list[tuple[str, bool]] = []
    if seen is not None:
        row.seen = bool(seen)
        changes.append(("\\Seen", bool(seen)))
    if flagged is not None:
        row.flagged = bool(flagged)
        changes.append(("\\Flagged", bool(flagged)))
    db.commit()
    if changes and account.is_outlook:
        try:
            outlookmail.set_flags(account, row, seen=None if seen is None else bool(seen),
                                  flagged=None if flagged is None else bool(flagged))
        except AthenaError as exc:
            return {"message": row.to_dict(), "serverError": exc.message}
        return {"message": row.to_dict()}
    if changes and account.can_connect:
        try:
            client = mail.connect(account, guard=mailsync.guard_for(db))
            try:
                for flag, on in changes:
                    mail.set_flag(client, row.folder, row.uid, flag, on=on)
            finally:
                mail.close(client)
        except AthenaError as exc:
            return {"message": row.to_dict(), "serverError": exc.message}
    return {"message": row.to_dict()}


@router.post("/messages/{message_id}/move")
def move_message(message_id: str, payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Move a message. With no folder it goes to Trash; `permanent` expunges
    it. The local row goes either way; the next sync of the destination
    brings it back in its new place."""
    row = _message(db, message_id)
    account = _account(db, row.account_id)
    _needs_password(account)
    permanent = bool(payload.get("permanent"))
    destination = str(payload.get("folder") or "").strip()
    if not permanent and not destination:
        destination = mailsync.trash_folder(account) or ""
        if not destination:
            raise BadRequest("Could not tell which folder is Trash on this account. Pick a folder.")
    if not permanent and destination == row.folder:
        return {"ok": True, "movedTo": destination}
    if account.is_outlook:
        outlookmail.move(db, account, row, destination=destination, permanent=permanent)
        return {"ok": True, "movedTo": None if permanent else destination}
    client = mail.connect(account, guard=mailsync.guard_for(db))
    try:
        if permanent:
            mail.delete_message(client, row.folder, row.uid)
        else:
            mail.move(client, row.folder, row.uid, destination)
    finally:
        mail.close(client)
    mailsync.forget(db, [message_id])
    return {"ok": True, "movedTo": None if permanent else destination}


@router.delete("/messages/{message_id}")
def delete_message(message_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Move to Trash. Expunging is `/move` with `permanent`."""
    return move_message(message_id, {"folder": "", "permanent": False}, db)


@router.post("/folders")
def create_folder(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    account = _account(db, str(payload.get("accountId") or ""))
    name = str(payload.get("name") or "").strip()
    if not name:
        raise BadRequest("A folder needs a name.")
    _needs_password(account)
    if account.is_outlook:
        return {"ok": True, "folders": outlookmail.create_folder(db, account, name)}
    client = mail.connect(account, guard=mailsync.guard_for(db))
    try:
        mail.create_folder(client, name)
        folders = [f.to_dict() for f in mail.list_folders(client)]
    finally:
        mail.close(client)
    account.folders_json = MailAccount.dumps(folders)
    db.commit()
    return {"ok": True, "folders": folders}


@router.post("/folders/delete")
def remove_folder(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Delete a folder and every message in it, on the server. `confirm` must
    be the folder's name."""
    account = _account(db, str(payload.get("accountId") or ""))
    name = str(payload.get("name") or "").strip()
    if not name:
        raise BadRequest("Which folder?")
    if str(payload.get("confirm") or "").strip() != name:
        raise BadRequest(f"Type the folder's name, '{name}', to confirm. Every message in it is deleted on the server.")
    _needs_password(account)
    if account.is_outlook:
        folders = outlookmail.delete_folder(db, account, name)
    else:
        client = mail.connect(account, guard=mailsync.guard_for(db))
        try:
            mail.delete_folder(client, name)
            folders = [f.to_dict() for f in mail.list_folders(client)]
        finally:
            mail.close(client)
    ids = list(db.scalars(select(MailMessage.id).where(MailMessage.account_id == account.id, MailMessage.folder == name)))
    mailsync.forget(db, ids)
    account.folders_json = MailAccount.dumps(folders)
    db.commit()
    return {"ok": True, "folders": folders, "deletedMessages": len(ids)}


# Sending.


@router.post("/send")
def send_mail(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Queue a message. Nothing here opens a socket; the worker sends it once
    its undo window has passed."""
    return mailservice.send_message(db, payload)


def _sweep_uploads(db: Session) -> None:
    """Drop files of compose windows that were closed without sending."""
    db.execute(delete(MailUpload).where(MailUpload.outgoing_id.is_(None), MailUpload.created_at < now_ms() - UPLOAD_TTL_MS))
    db.commit()


@router.post("/uploads")
async def add_upload(file: UploadFile = File(...), accountId: str = Form(""), inline: bool = Form(False),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    """Take a file into the database so a message can carry it. No network."""
    data = await file.read(mailcompose.MAX_FILE_BYTES + 1)
    if not data:
        raise BadRequest("That file is empty.")
    if len(data) > mailcompose.MAX_FILE_BYTES:
        raise BadRequest(f"Files can be up to {mailcompose.human(mailcompose.MAX_FILE_BYTES)}.")
    content_type = (file.content_type or "application/octet-stream").split(";")[0].strip()
    if inline and content_type not in mailcompose.INLINE_TYPES:
        raise BadRequest("Images in the message must be PNG, JPEG, GIF or WebP. Attach other files instead.")
    upload = MailUpload(
        id=new_id(), outgoing_id=None, account_id=(accountId or "").strip() or None,
        name=(file.filename or "attachment").replace("/", "_").replace("\\", "_")[:255], content_type=content_type[:120],
        size_bytes=len(data), data=data, inline=bool(inline),
        # The app's own Content-ID, never one taken from the upload.
        content_id=f"{new_id()}@athena-lite.invalid", created_at=now_ms(),
    )
    db.add(upload)
    db.commit()
    _sweep_uploads(db)
    return {"upload": upload.to_dict()}


@router.delete("/uploads/{upload_id}")
def drop_upload(upload_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    row = db.get(MailUpload, upload_id)
    if row is None:
        raise NotFound("No such attachment.")
    if row.outgoing_id:
        raise BadRequest("That message is already queued.")
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.get("/outbox")
def list_outbox(db: Session = Depends(get_db)) -> dict[str, Any]:
    """What is waiting, and what recently went or failed."""
    rows = list(db.scalars(select(MailOutgoing).order_by(MailOutgoing.created_at.desc()).limit(50)))
    files: dict[str, list[dict[str, Any]]] = {}
    if rows:
        for upload in db.scalars(select(MailUpload).where(MailUpload.outgoing_id.in_([r.id for r in rows]))):
            files.setdefault(str(upload.outgoing_id), []).append(upload.to_dict())
    out = []
    for row in rows:
        item = row.to_dict()
        attached = [f for f in files.get(row.id, []) if not f["inline"]]
        item["attachments"] = attached
        item["inlineCount"] = len(files.get(row.id, [])) - len(attached)
        out.append(item)
    return {"outgoing": out}


@router.post("/outbox/{outgoing_id}/cancel")
def cancel_outgoing(outgoing_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Undo, while the row still says queued."""
    row = db.get(MailOutgoing, outgoing_id)
    if row is None:
        raise NotFound("No such message.")
    if row.status != "queued":
        raise BadRequest("That one has already left." if row.status in ("sending", "sent") else f"That message is {row.status}.")
    row.status = "cancelled"
    db.commit()
    return {"outgoing": row.to_dict()}


@router.delete("/outbox/{outgoing_id}")
def forget_outgoing(outgoing_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Clear a finished row from the list. Never a live one."""
    row = db.get(MailOutgoing, outgoing_id)
    if row is None:
        raise NotFound("No such message.")
    if row.status in ("queued", "sending"):
        raise BadRequest("Cancel it first.")
    db.execute(delete(MailUpload).where(MailUpload.outgoing_id == row.id))
    db.delete(row)
    db.commit()
    return {"ok": True}


# Drafts.


@router.put("/messages/{message_id}/draft")
def save_draft(message_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Keep a reply as it is written. To, Cc and Subject left out stay as
    they are; empty ones go back to what the email says."""
    _message(db, message_id)
    draft = db.scalars(select(MailDraft).where(MailDraft.message_id == message_id).limit(1)).first()
    if draft is None:
        draft = MailDraft(id=new_id(), message_id=message_id, created_at=now_ms())
        db.add(draft)
    draft.body = str(payload.get("body") or "")
    draft.source = "user"
    for key, column in (("to", "to_json"), ("cc", "cc_json")):
        if payload.get(key) is not None:
            if not isinstance(payload[key], list):
                raise BadRequest(f"'{key}' must be a list of addresses.")
            cleaned = mailsend.clean_addresses(payload[key])
            setattr(draft, column, MailDraft.dumps(cleaned) if cleaned else None)
    if payload.get("subject") is not None:
        draft.subject = str(payload["subject"]).strip()[:998] or None
    draft.updated_at = now_ms()
    db.commit()
    return {"draft": draft.to_dict()}


@router.delete("/messages/{message_id}/draft")
def discard_draft(message_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(delete(MailDraft).where(MailDraft.message_id == message_id))
    db.commit()
    return {"ok": True}


@router.get("/drafts")
def list_drafts(accountId: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    """Reply drafts and new emails not yet sent, newest first."""
    out: list[dict[str, Any]] = []
    statement = select(MailDraft, MailMessage).join(MailMessage, MailMessage.id == MailDraft.message_id)
    if accountId:
        statement = statement.where(MailMessage.account_id == accountId)
    for draft, message in db.execute(statement.order_by(MailDraft.updated_at.desc()).limit(500)):
        out.append({**draft.to_dict(), "kind": "reply", "accountId": message.account_id, "message": message.to_dict()})
    fresh = select(MailNewDraft)
    if accountId:
        fresh = fresh.where(MailNewDraft.account_id == accountId)
    for row in db.scalars(fresh.order_by(MailNewDraft.updated_at.desc()).limit(500)):
        out.append({**row.to_dict(), "kind": "new"})
    out.sort(key=lambda d: -(d.get("updatedAt") or 0))
    return {"drafts": out}


@router.post("/new-drafts")
def add_new_draft(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"draft": mailservice.save_new_draft(db, {**payload, "id": None, "source": "user"})}


@router.put("/new-drafts/{draft_id}")
def save_new_draft(draft_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"draft": mailservice.save_new_draft(db, {**payload, "id": draft_id, "source": "user"})}


@router.delete("/new-drafts/{draft_id}")
def drop_new_draft(draft_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(delete(MailNewDraft).where(MailNewDraft.id == draft_id))
    db.commit()
    return {"ok": True}
