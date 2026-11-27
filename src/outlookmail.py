"""Outlook accounts in the mail store: what `src/outlookbridge.py` reads,
stored exactly as IMAP mail is, and the page's actions sent back to Outlook.

Every Outlook message is turned into RFC 822 by the bridge and parsed by
`mail.parse_message`, so the Mail page, search and the chat tools see the
same rows they see for IMAP. What differs is identity: an Outlook item has an
EntryID, not a UID. It is kept in `MailMessage.remote_id`, and `uid` is a
52-bit number made from it (small enough for JavaScript), so the
(account, folder, uid) rule still holds. A clash moves to the next number.

A pass over a folder looks at the newest `mailSyncLimit` items (new mail,
flag changes, and deletions within that window) and at what Outlook says
changed since the last pass (older mail moved in or flagged).
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from core.database import MailAccount, MailMessage, MailPart, MailUpload, new_id, now_ms
from core.exceptions import BadRequest
from src import mail, mailsync, outlookbridge

log = logging.getLogger("athena.outlookmail")

#: How far before the last pass a change filter reaches: Outlook compares in whole minutes.
MARGIN_MS = 120_000
#: Bits of a uid: below 2**53, so JavaScript holds it exactly.
UID_BITS = 52


def bridge() -> outlookbridge.OutlookBridge:
    return outlookbridge.default()


def is_outlook(account: Any) -> bool:
    return bool(getattr(account, "is_outlook", False))


def _store(account: MailAccount) -> str:
    if not account.outlook_store:
        raise BadRequest(f"{account.name} is not linked to a mailbox in Outlook.")
    return str(account.outlook_store)


def uid_for(entry_id: str, taken: set[int]) -> int:
    """A stable uid for an EntryID, not one in `taken`."""
    salt = 0
    while True:
        digest = hashlib.sha256(f"{salt}:{entry_id}".encode()).digest()
        uid = (int.from_bytes(digest[:8], "big") & ((1 << UID_BITS) - 1)) or 1
        if uid not in taken:
            taken.add(uid)
            return uid
        salt += 1


def _flags(info: dict[str, Any]) -> str:
    return " ".join(flag for flag, on in (("\\Seen", info.get("seen")), ("\\Flagged", info.get("flagged")),
                                          ("\\Answered", info.get("answered"))) if on)


def _parse(entry: dict[str, Any], uid: int) -> mail.Fetched:
    item = mail.parse_message(entry["raw"], uid=uid, flags=_flags(entry))
    # A file too large to carry arrives as an empty part; its real size is listed here.
    for index, size in enumerate(entry.get("sizes") or []):
        if index < len(item.attachments) and not item.attachments[index].get("bytes"):
            item.attachments[index]["bytes"] = int(size)
    return item


def _folder_records(found: list[dict[str, Any]]) -> list[mail.Folder]:
    return [mail.Folder(name=f["name"], label=f["label"], role=f.get("role") or "", depth=int(f.get("depth") or 0))
            for f in found]


def save_folders(account: MailAccount, found: list[dict[str, Any]]) -> list[mail.Folder]:
    """Folders, roles and unread counts on the account, as an IMAP sync leaves them."""
    records = _folder_records(found)
    account.folders_json = MailAccount.dumps([f.to_dict() for f in records])
    special = mail.special_folders(records)
    account.special_json = MailAccount.dumps(special)
    account.unread_json = MailAccount.dumps({f["name"]: int(f.get("unread") or 0) for f in found})
    return records


def _store_new(db: Session, account: MailAccount, folder: str, entry_id: str, entry: dict[str, Any], uid: int,
               folder_id: str, keep_files: bool) -> MailMessage:
    item = _parse(entry, uid)
    row = mailsync._new_row(account, folder, item)  # noqa: SLF001  the same row an IMAP sync makes
    row.remote_id = entry_id
    row.remote_folder = folder_id or None
    mailsync._store_new(db, row, item, keep_files=keep_files)  # noqa: SLF001
    return row


def sync_folder(db: Session, account: MailAccount, *, folder: str = "INBOX", limit: int = mail.DEFAULT_LIMIT,
                keep_files: bool = True) -> mailsync.SyncResult:
    """One pass over one Outlook folder. See the module docstring."""
    store = _store(account)
    limit = max(1, min(mail.MAX_LIMIT, int(limit or mail.DEFAULT_LIMIT)))
    marks = account.loads(account.outlook_sync_json, {}) or {}
    since = marks.get(folder)
    held: dict[str, tuple[str, int | None]] = {}
    taken: set[int] = set()
    for row_id, remote_id, uid, date_at in db.execute(select(
        MailMessage.id, MailMessage.remote_id, MailMessage.uid, MailMessage.date_at,
    ).where(MailMessage.account_id == account.id, MailMessage.folder == folder)):
        taken.add(int(uid))
        if remote_id:
            held[str(remote_id)] = (row_id, date_at)

    started = now_ms()
    read = bridge().read_folder(store, folder, limit=limit, since_ms=(int(since) - MARGIN_MS) if since else None,
                                known=set(held), with_files=keep_files)
    found = bridge().folders(store)

    result = mailsync.SyncResult(fetched=len(read["window"]))
    present: set[str] = set()
    for info in [*read["window"], *read["changed"]]:
        entry_id = info["entryId"]
        if entry_id in present:
            continue
        present.add(entry_id)
        if entry_id in held:
            row = db.get(MailMessage, held[entry_id][0])
            if row is None:
                continue
            state = (bool(info["seen"]), bool(info["flagged"]), bool(info["answered"]) or bool(row.answered))
            if (bool(row.seen), bool(row.flagged), bool(row.answered)) != state:
                result.updated += 1
            row.seen, row.flagged, row.answered = state
            continue
        entry = read["messages"].get(entry_id)
        if entry is None:
            continue
        row = _store_new(db, account, folder, entry_id, entry, uid_for(entry_id, taken), read["folderId"], keep_files)
        result.fresh.append(row)

    # Gone from Outlook: anything held that the window covers but did not list.
    oldest = read.get("oldestMs")
    gone = [row_id for entry_id, (row_id, date_at) in held.items() if entry_id not in present and (
        read.get("complete") or (oldest is not None and date_at is not None and int(date_at) > int(oldest)))]
    db.flush()
    if gone:
        mailsync.forget(db, gone)

    result.folders = save_folders(account, found)
    result.unread = {f["name"]: int(f.get("unread") or 0) for f in found}
    marks[folder] = started
    account.outlook_sync_json = MailAccount.dumps(marks)
    account.last_sync_at = now_ms()
    account.last_error = None
    account.fail_count = 0
    db.commit()
    return result


def backfill_batch(db: Session, account: MailAccount, *, folder: str, batch: int = mailsync.BATCH,
                   keep_files: bool = False) -> tuple[int, int, list[MailMessage]]:
    """One batch of older mail not held yet. Returns (stored, still missing, rows)."""
    store = _store(account)
    rows = list(db.execute(select(MailMessage.remote_id, MailMessage.uid).where(
        MailMessage.account_id == account.id, MailMessage.folder == folder)))
    known = {str(remote_id) for remote_id, _uid in rows if remote_id}
    taken = {int(uid) for _remote_id, uid in rows}
    oldest = db.scalar(select(func.min(MailMessage.date_at)).where(MailMessage.account_id == account.id,
                                                                   MailMessage.folder == folder))
    read = bridge().read_older(store, folder, before_ms=int(oldest) if oldest else None, known=known, batch=batch,
                               with_files=keep_files)
    fresh = [
        _store_new(db, account, folder, entry_id, entry, uid_for(entry_id, taken), read["folderId"], keep_files)
        for entry_id, entry in read["messages"].items()
    ]
    db.commit()
    return len(fresh), int(read.get("remaining") or 0), fresh


def refetch(db: Session, account: MailAccount, message: MailMessage, *, keep_files: bool = True) -> MailMessage:
    entry = bridge().read_message(_store(account), _remote(message), with_files=keep_files)
    if not entry:
        raise BadRequest("Outlook no longer has that message.")
    item = _parse(entry, int(message.uid))
    message.body = item.body
    message.html = item.html or None
    message.snippet = item.snippet
    message.references = item.references or None
    message.attachments_json = MailMessage.dumps(item.attachments)
    message.size_bytes = item.size_bytes
    mailsync.store_parts(db, message.id, item.inline)
    if keep_files and item.files:
        mailsync.store_files(db, message.id, item.files)
    else:
        db.execute(delete(MailPart).where(MailPart.message_id == message.id, MailPart.kind == "attachment"))
    db.commit()
    return message


def attachment_bytes(db: Session, account: MailAccount, message: MailMessage, index: int, *,
                     keep: str = "new") -> tuple[str, str, bytes]:
    """An attachment Outlook still holds and the sync did not keep."""
    name, mime, payload = bridge().fetch_attachment(_store(account), _remote(message), index)
    if keep != "off" and payload and len(payload) <= mail.MAX_ATTACHMENT_BYTES:
        db.add(MailPart(id=new_id(), message_id=message.id, kind="attachment", idx=index, content_id="",
                        content_type=str(mime or "application/octet-stream")[:120], name=str(name or "attachment")[:255],
                        size_bytes=len(payload), data=payload, created_at=now_ms()))
        db.commit()
    return name, mime, payload


def _remote(message: MailMessage) -> str:
    if not message.remote_id:
        raise BadRequest("That message has no Outlook id. Sync the folder again.")
    return str(message.remote_id)


# The page's actions.


def test(db: Session, account: MailAccount) -> dict[str, Any]:
    """Outlook answers and lists this mailbox's folders, or a sentence why not."""
    status = bridge().status()
    if not status["available"]:
        account.last_error = status["reason"]
        db.commit()
        return {"ok": False, "error": status["reason"]}
    try:
        records = save_folders(account, bridge().folders(_store(account)))
    except outlookbridge.OutlookError as exc:
        account.last_error = exc.message
        db.commit()
        return {"ok": False, "error": exc.message}
    account.last_error = None
    db.commit()
    return {"ok": True, "folders": [f.to_dict() for f in records], "account": account.to_dict()}


def set_flags(account: MailAccount, message: MailMessage, *, seen: bool | None, flagged: bool | None) -> None:
    bridge().set_flags(_store(account), _remote(message), seen=seen, flagged=flagged)


def move(db: Session, account: MailAccount, message: MailMessage, *, destination: str, permanent: bool) -> None:
    """Move, delete to Deleted Items, or delete for good. The local row goes;
    the next pass of the destination brings the message back in its new place."""
    store, entry_id = _store(account), _remote(message)
    trash = mailsync.trash_folder(account)
    if permanent:
        bridge().delete(store, entry_id, permanent=True)
    elif destination and destination != trash:
        bridge().move(store, entry_id, destination)
    else:
        bridge().delete(store, entry_id)
    mailsync.forget(db, [message.id])


def create_folder(db: Session, account: MailAccount, name: str) -> list[dict[str, Any]]:
    records = save_folders(account, bridge().create_folder(_store(account), name))
    db.commit()
    return [f.to_dict() for f in records]


def delete_folder(db: Session, account: MailAccount, name: str) -> list[dict[str, Any]]:
    records = save_folders(account, bridge().delete_folder(_store(account), name))
    db.commit()
    return [f.to_dict() for f in records]


# Sending, for the outbox.


def outgoing_mail(db: Session, row: Any, uploads: list[MailUpload]) -> dict[str, Any]:
    """An outgoing row as the bridge sends it. The original of a reply or a
    forward is named by its EntryID, so Outlook threads it."""
    original = db.get(MailMessage, row.reply_to_id) if row.reply_to_id else None
    forwarded = db.get(MailMessage, row.forward_of_id) if getattr(row, "forward_of_id", None) else None
    return {
        "to": row.loads(row.to_json, []), "cc": row.loads(row.cc_json, []), "bcc": row.loads(row.bcc_json, []),
        "subject": row.subject or "", "html": row.html or "", "text": row.body or "",
        "replyTo": original.remote_id if original is not None and original.account_id == row.account_id else None,
        "forwardOf": forwarded.remote_id if forwarded is not None and forwarded.account_id == row.account_id else None,
        "inReplyTo": row.in_reply_to or "", "references": row.references or "",
        "attachments": [{"name": u.name or "attachment", "type": u.content_type or "application/octet-stream",
                         "data": bytes(u.data or b""), "inline": bool(u.inline), "cid": u.content_id or ""} for u in uploads],
    }


def send(account: MailAccount, outgoing: dict[str, Any]) -> None:
    bridge().send(_store(account), outgoing)


# Adding an account.


def add_account(db: Session, payload: dict[str, Any]) -> MailAccount:
    """Add (or find) the account for one Outlook mailbox: `{"provider": "outlook", "store": id}`."""
    status = bridge().status()
    if not status["available"]:
        raise BadRequest(status["reason"])
    store_id = str(payload.get("store") or "").strip()
    store = next((s for s in status["stores"] if s["id"] == store_id), None)
    if store is None:
        raise BadRequest("Outlook has no mailbox like that. Pick one from the list.")
    account = db.scalars(select(MailAccount).where(MailAccount.provider == "outlook",
                                                   MailAccount.outlook_store == store_id)).first()
    if account is None:
        account = MailAccount(id=new_id(), name="", host="", created_at=now_ms())
        db.add(account)
    account.provider = "outlook"
    account.outlook_store = store_id
    account.address = str(store.get("address") or "")[:255]
    account.name = (str(payload.get("name") or "").strip() or store.get("address") or store.get("name") or "Outlook")[:120]
    account.host = ""
    account.port = None
    account.username = ""
    account.password = None
    account.smtp_host = None
    account.idle_enabled = False
    if "enabled" in payload:
        account.enabled = bool(payload.get("enabled"))
    elif account.enabled is None:
        account.enabled = True
    account.fail_count = 0
    account.updated_at = now_ms()
    try:
        save_folders(account, bridge().folders(store_id))
    except outlookbridge.OutlookError as exc:
        account.last_error = exc.message
    db.commit()
    return account
