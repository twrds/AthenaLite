"""Mail as plain functions: what the chat tools call, and what the routes share.

Nothing here opens a socket. `queue_send` writes an outgoing row, exactly as
`POST /api/mail/send` does, and the worker in `src/mailwork.py` sends it once
its undo window has passed. A chat tool must ask the person before it calls
`queue_send`.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, true
from sqlalchemy.orm import Session

from core.database import MailAccount, MailMessage, MailNewDraft, MailOutgoing, MailUpload, new_id, now_ms
from core.exceptions import BadRequest, NotFound
from src import mail, mailcompose, mailindex, mailsend, mailsync

#: A plain-text body handed to a chat tool, at most.
BODY_LIMIT = 20_000
#: Words of a search, at most.
MAX_SEARCH_TERMS = 6
#: The furthest ahead a message may be scheduled.
MAX_SCHEDULE_MS = 366 * 24 * 60 * 60 * 1000
#: The longest undo window.
MAX_DELAY_SECONDS = 3600


# Searching.


def search_terms(q: str) -> list[str]:
    """The words of a search, each escaped for LIKE."""
    words = [w for w in (q or "").split() if w]
    return [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in words[:MAX_SEARCH_TERMS]]


def search_condition(db: Session, q: str) -> Any:
    """Where a search's matches are: the full-text index's answer, plus LIKE
    over the mail the index does not reach. Every word must appear."""
    hits = mailindex.search(db, q)
    floor = mailindex.coverage_floor(db)
    like = true()
    for term in search_terms(q):
        needle = f"%{term}%"
        like = and_(like, (
            MailMessage.subject.like(needle, escape="\\") | MailMessage.from_address.like(needle, escape="\\")
            | MailMessage.from_name.like(needle, escape="\\") | MailMessage.body.like(needle, escape="\\")
        ))
    if floor is None:
        return MailMessage.id.in_(hits) if hits else like
    below = and_(MailMessage.date_at < int(floor), like)
    return or_(MailMessage.id.in_(hits), below) if hits else below


def _sender(row: MailMessage) -> str:
    name, address = (row.from_name or "").strip(), (row.from_address or "").strip()
    if name and address and name != address:
        return f"{name} <{address}>"
    return address or name


def _date(ms: int | None) -> str | None:
    if not ms:
        return None
    return dt.datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="minutes")


def summary(row: MailMessage) -> dict[str, Any]:
    attachments = row.loads(row.attachments_json, []) or []
    return {
        "id": row.id, "accountId": row.account_id, "folder": row.folder, "from": _sender(row),
        "to": row.loads(row.to_json, []) or [], "subject": row.subject or "", "date": _date(row.date_at),
        "snippet": row.snippet or "", "unread": not row.seen, "starred": bool(row.flagged),
        "hasAttachments": bool(attachments),
    }


def list_messages(
    db: Session, *, account_id: str | None = None, folder: str | None = "INBOX", query: str | None = None,
    limit: int = 30, unread: bool = False,
) -> list[dict[str, Any]]:
    """Cached messages, newest first, as summaries. `folder=None` or "" looks
    in every folder (one row per message)."""
    statement = select(MailMessage)
    if account_id:
        statement = statement.where(MailMessage.account_id == account_id)
    if folder:
        statement = statement.where(MailMessage.folder == folder)
    if unread:
        statement = statement.where(or_(MailMessage.seen.is_(False), MailMessage.seen.is_(None)))
    if (query or "").strip():
        statement = statement.where(search_condition(db, query or ""))
    limit = max(1, min(200, int(limit or 30)))
    rows = list(db.scalars(statement.order_by(MailMessage.date_at.desc().nullslast()).limit(limit * (1 if folder else 3))))
    if not folder:
        rows = mail.distinct_messages(rows)
    return [summary(row) for row in rows[:limit]]


def get_message(db: Session, message_id: str) -> dict[str, Any]:
    """One message as text: the body capped at `BODY_LIMIT`, and its attachments by name."""
    row = db.get(MailMessage, message_id)
    if row is None:
        raise NotFound("No such message.")
    body = row.body or ""
    cut = len(body) > BODY_LIMIT
    attachments = row.loads(row.attachments_json, []) or []
    return {
        **summary(row), "cc": row.loads(row.cc_json, []) or [], "messageId": row.message_id,
        "body": body[:BODY_LIMIT] + ("\n\n[Cut here: the message is longer.]" if cut else ""), "truncated": cut,
        "attachments": [{"index": i, "name": a.get("name") or "attachment", "type": a.get("type") or "", "bytes": a.get("bytes") or 0}
                        for i, a in enumerate(attachments) if isinstance(a, dict)],
    }


# Accounts.


def account_or_404(db: Session, account_id: str) -> MailAccount:
    account = db.get(MailAccount, account_id) if account_id else None
    if account is None:
        raise NotFound("No such mail account.")
    return account


def _default_account(db: Session, *, sending: bool) -> MailAccount:
    for account in db.scalars(select(MailAccount).order_by(MailAccount.created_at)):
        if account.enabled is not False and (account.can_send or not sending):
            return account
    raise BadRequest("Add a mail account first, in Settings, Mail.")


def _account_for(db: Session, payload: dict[str, Any], *, sending: bool) -> MailAccount:
    account_id = str(payload.get("accountId") or "").strip()
    return account_or_404(db, account_id) if account_id else _default_account(db, sending=sending)


def _list(payload: dict[str, Any], key: str) -> list[str]:
    value = payload.get(key)
    if value is None:
        return []
    if isinstance(value, str):
        value = [part for part in value.replace(";", ",").split(",")]
    if not isinstance(value, list):
        raise BadRequest(f"'{key}' must be a list of addresses.")
    return [str(v).strip() for v in value if str(v).strip()]


# Sending.


def claim_uploads(db: Session, account_id: str, ids: list[str]) -> list[MailUpload]:
    """The uploads named, in order. Unclaimed ones only, so a stale compose
    window cannot attach a file to a second message."""
    if not ids:
        return []
    rows = {row.id: row for row in db.scalars(select(MailUpload).where(MailUpload.id.in_(list(ids)[:60])))}
    out: list[MailUpload] = []
    for upload_id in ids:
        row = rows.get(upload_id)
        if row is None or row.outgoing_id:
            raise BadRequest("One of those attachments is no longer available.")
        if row.account_id and row.account_id != account_id:
            raise BadRequest("That attachment belongs to another account.")
        out.append(row)
    return out


def _forwarded_files(db: Session, account: MailAccount, original: MailMessage, indexes: list[Any]) -> list[MailUpload]:
    out: list[MailUpload] = []
    for raw in indexes[:20]:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        name, mime, payload = mailsync.attachment_bytes(db, account, original, index, guard=mailsync.guard_for(db))
        row = MailUpload(id=new_id(), outgoing_id=None, account_id=account.id, name=name[:255],
                         content_type=str(mime or "application/octet-stream").split(";")[0][:120], size_bytes=len(payload),
                         data=payload, inline=False, content_id=f"{new_id()}@athena-lite.invalid", created_at=now_ms())
        db.add(row)
        out.append(row)
    return out


def send_message(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Queue a message: the body of `POST /api/mail/send`. Returns
    `{outgoing, delaySeconds, scheduled, droppedImages}`. Opens no socket.

    Payload: accountId, to, cc, bcc, subject, body (text), html, attachmentIds,
    replyToId (threads a reply), forwardOfId (threads a forward),
    forwardAttachments (indexes of the original's files), delaySeconds,
    sendAt (UTC ms), newDraftId (deleted once queued).
    """
    from core.database import get_pref

    account = _account_for(db, payload, sending=True)
    if not account.can_send:
        raise BadRequest(f"{account.name or account.address} has no outgoing server. Add one in Settings, Mail.")
    if not account.is_outlook and not (account.address or account.smtp_username or account.username or "").strip():
        raise BadRequest(f"{account.name} has no address to send from.")

    to = mailsend.clean_addresses(_list(payload, "to"))
    cc = mailsend.clean_addresses(_list(payload, "cc"))
    bcc = mailsend.clean_addresses(_list(payload, "bcc"))
    if not to and not cc and not bcc:
        raise BadRequest("Add at least one recipient.")

    ids = payload.get("attachmentIds") or []
    if not isinstance(ids, list):
        raise BadRequest("'attachmentIds' must be a list.")
    uploads = claim_uploads(db, account.id, [str(i) for i in ids])

    original = db.get(MailMessage, str(payload["replyToId"])) if payload.get("replyToId") else None
    forwarded = db.get(MailMessage, str(payload["forwardOfId"])) if payload.get("forwardOfId") else None
    if forwarded is not None and isinstance(payload.get("forwardAttachments"), list):
        uploads += _forwarded_files(db, account, forwarded, payload["forwardAttachments"])

    html = ""
    text = str(payload.get("body") or "")
    dropped = 0
    raw_html = str(payload.get("html") or "")
    if raw_html.strip():
        inline = [u for u in uploads if u.inline]
        cleaned = mailcompose.clean(raw_html, cids={i: u.content_id for i, u in enumerate(inline)})
        html = mailcompose.document(cleaned["html"])
        text = cleaned["text"]
        dropped = cleaned["droppedImages"]
        # Only the inline images the final HTML points at go out.
        keep = {inline[i].id for i in cleaned["used"] if i < len(inline)}
        for upload in inline:
            if upload.id not in keep:
                db.delete(upload)
        uploads = [u for u in uploads if not u.inline or u.id in keep]
        for item in cleaned["embedded"]:
            row = MailUpload(id=new_id(), outgoing_id=None, account_id=account.id, name="signature",
                             content_type=item["content_type"], size_bytes=len(item["data"]), data=item["data"],
                             inline=True, content_id=item["content_id"], created_at=now_ms())
            db.add(row)
            uploads.append(row)
    if len(text) > mailsend.MAX_BODY_CHARS:
        raise BadRequest("That message is too long to send.")
    mailcompose.check_size([u.size_bytes or 0 for u in uploads])

    mode = str(get_pref(db, "mailSendMode", "undo") or "undo")
    scheduled = False
    if payload.get("sendAt"):
        when = max(now_ms(), int(payload["sendAt"]))
        if when > now_ms() + MAX_SCHEDULE_MS:
            raise BadRequest("A message can be scheduled up to a year ahead.")
        delay = 0
        scheduled = when > now_ms() + 1000
    else:
        if payload.get("delaySeconds") is not None:
            delay = int(payload["delaySeconds"])
        elif mode == "undo":
            delay = int(get_pref(db, "mailSendDelay", 300) or 0)
        else:
            delay = 0
        delay = max(0, min(MAX_DELAY_SECONDS, delay))
        when = now_ms() + delay * 1000

    in_reply_to = references = None
    if original is not None and original.message_id:
        # `mailsend.build` adds In-Reply-To to the end of the chain.
        in_reply_to = original.message_id
        references = (original.references or "").strip() or None
    elif forwarded is not None and forwarded.message_id:
        references = " ".join(p for p in [(forwarded.references or "").strip(), forwarded.message_id] if p)

    outgoing = MailOutgoing(
        id=new_id(), account_id=account.id, to_json=MailOutgoing.dumps(to), cc_json=MailOutgoing.dumps(cc),
        bcc_json=MailOutgoing.dumps(bcc), subject=str(payload.get("subject") or "").strip()[:998], body=text,
        html=html or None, scheduled=scheduled, in_reply_to=in_reply_to, references=references,
        reply_to_id=original.id if original is not None else None,
        forward_of_id=forwarded.id if forwarded is not None and original is None else None, status="queued", send_at=when, attempts=0,
        created_at=now_ms(),
    )
    db.add(outgoing)
    for upload in uploads:
        upload.outgoing_id = outgoing.id
    if payload.get("newDraftId"):
        db.execute(delete(MailNewDraft).where(MailNewDraft.id == str(payload["newDraftId"]), MailNewDraft.account_id == account.id))
    db.commit()
    return {"outgoing": outgoing.to_dict(), "delaySeconds": delay, "scheduled": scheduled, "droppedImages": dropped}


def queue_send(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Queue a message (the payload of `POST /api/mail/send`) and return the
    outgoing row. The worker sends it after the undo window. Ask first."""
    return send_message(db, payload)["outgoing"]


# Drafts.


def save_new_draft(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Save a new email that is not sent. With `id`, that draft is updated.
    Payload: id, accountId (the first account when absent), to, cc, subject, body, source."""
    draft_id = str(payload.get("id") or "").strip()
    if draft_id:
        row = db.get(MailNewDraft, draft_id)
        if row is None:
            raise NotFound("That draft is gone.")
    else:
        row = MailNewDraft(id=new_id(), account_id="", created_at=now_ms())
    account = account_or_404(db, str(payload["accountId"])) if payload.get("accountId") else (
        db.get(MailAccount, row.account_id) if row.account_id else None) or _default_account(db, sending=False)
    row.account_id = account.id
    row.to_json = MailNewDraft.dumps(mailsend.clean_addresses(_list(payload, "to")))
    row.cc_json = MailNewDraft.dumps(mailsend.clean_addresses(_list(payload, "cc")))
    row.subject = str(payload.get("subject") or "").strip()[:998]
    row.body = str(payload.get("body") or "")
    row.source = "chat" if payload.get("source") == "chat" else "user"
    row.updated_at = now_ms()
    if not draft_id:
        db.add(row)
    db.commit()
    return row.to_dict()


def unread_by_folder(db: Session, account_id: str) -> dict[str, int]:
    return {str(name): int(count) for name, count in db.execute(
        select(MailMessage.folder, func.count()).where(MailMessage.account_id == account_id)
        .where(or_(MailMessage.seen.is_(False), MailMessage.seen.is_(None))).group_by(MailMessage.folder))}
