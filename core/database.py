"""The database: one SQLite file in the data folder, in WAL mode.

Migrations are additive only. A new column is added to its model as
nullable, and `_add_missing_columns()` adds it to an existing file on start.
Nothing is ever dropped, renamed or retyped automatically.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from typing import Any

from sqlalchemy import (
    Boolean,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.types import TypeDecorator

from core import config, secret_storage


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return uuid.uuid4().hex


class EncryptedText(TypeDecorator):
    """Text sealed with the app key on the way in, opened on the way out."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return secret_storage.encrypt(str(value))

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        return secret_storage.decrypt(value)


class Base(DeclarativeBase):
    pass


class Preference(Base):
    __tablename__ = "preferences"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="null")
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class Secret(Base):
    """A credential, sealed. `hint` is the last four characters for display."""

    __tablename__ = "secrets"

    name: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str] = mapped_column(EncryptedText, default="")
    hint: Mapped[str] = mapped_column(String(16), default="")
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class EgressEvent(Base):
    """One request that left this computer, or was blocked. Metadata only:
    never a body, a header or a key."""

    __tablename__ = "egress_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[int] = mapped_column(Integer, index=True)
    method: Mapped[str] = mapped_column(String(16), default="")
    host: Mapped[str] = mapped_column(String(255), default="")
    path: Mapped[str] = mapped_column(String(255), default="")
    scope: Mapped[str] = mapped_column(String(16), default="public")
    purpose: Mapped[str] = mapped_column(String(40), default="other")
    bytes_out: Mapped[int] = mapped_column(Integer, default=0)
    bytes_in: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[int] = mapped_column(Integer, default=0)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    #: sent, failed or blocked
    result: Mapped[str] = mapped_column(String(16), default="sent")
    reason: Mapped[str] = mapped_column(String(300), default="")


class Endpoint(Base):
    """A model server the person added: a cloud provider with a key, or any
    OpenAI-compatible server by address (key optional)."""

    __tablename__ = "endpoints"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    label: Mapped[str] = mapped_column(String(120), default="")
    provider: Mapped[str] = mapped_column(String(40), default="openai-compatible")
    base_url: Mapped[str] = mapped_column(String(500), default="")
    api_key: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200), default="New chat")
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, index=True)
    #: {"provider", "model", ...} when this chat uses another model than the default.
    model_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Folders attached to this chat: a JSON list of absolute paths.
    folders_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: None for a chat. "agent" for the chat behind an agent run and "helper"
    #: for a helper's (src/helpers.py), both kept out of Recent chats, chat
    #: search and @ mentions.
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: True when this chat does not use memory ("Don't use memory in this chat").
    memory_off: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: The app this chat is about (its folder name in Vault/Apps): the chat
    #: beside the app, or a chat that made or changed it.
    app_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    #: What the model wrote about the older messages once they no longer fit
    #: in its room (src/contextfit.py), and the last message it covers (seq).
    #: Messages up to there are sent as this summary.
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_upto: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The tool areas this chat has opened (src/toolareas.py), a JSON list; they stay open.
    open_areas_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: For a helper (kind "helper", src/helpers.py): the chat or agent run's chat that asked for it.
    #: Deleting that chat deletes its helpers.
    parent_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)


class ChatMessage(Base):
    """One message. `role` is user, assistant or tool. `meta_json` keeps what
    the page shows beside the text: steps, files, sources, attachments, errors."""

    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text, default="")
    tool_calls_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)



# Mail. A normal IMAP inbox: accounts, cached messages and their parts, the
# outbox, files waiting to go out, and drafts. Passwords are sealed and never
# serialised; `to_dict()` only says whether one is saved.


class JSONMixin:
    """Helpers for TEXT columns that hold JSON. A malformed value reads as the
    default instead of raising."""

    @staticmethod
    def loads(raw: str | None, default: Any) -> Any:
        if not raw:
            return default
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return default

    @staticmethod
    def dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class MailAccount(Base, JSONMixin):
    """A mailbox: IMAP in, SMTP out. Without `smtp_host` it reads and cannot send.

    With `provider` "outlook" it is a mailbox in classic Outlook on this PC,
    read and sent through `src/outlookbridge.py`: no servers, no password."""

    __tablename__ = "mail_accounts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(255), default="")
    host: Mapped[str] = mapped_column(String(255), default="")
    port: Mapped[int | None] = mapped_column(Integer, nullable=True, default=993)
    #: Implicit TLS (993). False means STARTTLS, or plain IMAP on this computer
    #: and your own network only (the guard refuses it anywhere else).
    use_tls: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    username: Mapped[str] = mapped_column(String(255), default="")
    password: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    #: Folders the server listed, as records: name, label, role, depth, selectable.
    folders_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    last_sync_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    smtp_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    smtp_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: True for implicit TLS (465). False means STARTTLS (587).
    smtp_use_tls: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    smtp_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    smtp_password: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    #: Whether the worker holds an IDLE connection open for this account.
    idle_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Consecutive failures, for the worker's backoff.
    fail_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: SPECIAL-USE roles to folder names: {"trash": "Trash", "sent": "Sent"}.
    special_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Unread per folder, from IMAP STATUS.
    unread_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: A "fetch everything" run: {folder, queue, running, done, remaining, error}.
    backfill_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The signature, as the restricted HTML the composer produces.
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature_auto: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: None or "imap" for an IMAP account, "outlook" for Outlook on this PC.
    provider: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Outlook's StoreID of the mailbox this account reads.
    outlook_store: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Per folder, when the last pass started (ms): the next pass asks Outlook what changed since.
    outlook_sync_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int | None] = mapped_column(Integer, nullable=True, default=now_ms)

    @property
    def is_outlook(self) -> bool:
        return (self.provider or "").strip().lower() == "outlook"

    @property
    def can_connect(self) -> bool:
        if self.is_outlook:
            return bool(self.outlook_store)
        return bool(self.password) and bool((self.host or "").strip())

    @property
    def can_send(self) -> bool:
        if self.is_outlook:
            return bool(self.outlook_store)
        return bool((self.smtp_host or "").strip())

    def to_dict(self) -> dict[str, Any]:
        if self.is_outlook:
            return self._outlook_dict()
        return {
            "id": self.id,
            "provider": "imap",
            "name": self.name or "",
            "address": self.address or "",
            "host": self.host or "",
            "port": self.port or (993 if self.use_tls is not False else 143),
            "useTls": self.use_tls is not False,
            "username": self.username or "",
            "passwordSaved": bool(self.password),
            "enabled": self.enabled is not False,
            "folders": self.loads(self.folders_json, []),
            "lastSyncAt": self.last_sync_at,
            "lastError": self.last_error,
            "smtpHost": self.smtp_host or "",
            "smtpPort": self.smtp_port or (465 if self.smtp_use_tls is not False else 587),
            "smtpUseTls": self.smtp_use_tls is not False,
            "smtpUsername": self.smtp_username or "",
            "smtpPasswordSaved": bool(self.smtp_password),
            "canSend": self.can_send,
            "canConnect": self.can_connect,
            "idleEnabled": self.idle_enabled is not False,
            "special": self.loads(self.special_json, {}),
            "unread": self.loads(self.unread_json, {}),
            "backfill": self.loads(self.backfill_json, {}),
            "signature": self.signature or "",
            "signatureAuto": bool(self.signature_auto),
        }

    def _outlook_dict(self) -> dict[str, Any]:
        """An Outlook account has no servers and no password: those fields
        are empty, and Outlook does the sending."""
        return {
            "id": self.id,
            "provider": "outlook",
            "outlookStore": self.outlook_store or "",
            "name": self.name or "",
            "address": self.address or "",
            "host": "",
            "port": None,
            "useTls": True,
            "username": "",
            "passwordSaved": False,
            "enabled": self.enabled is not False,
            "folders": self.loads(self.folders_json, []),
            "lastSyncAt": self.last_sync_at,
            "lastError": self.last_error,
            "smtpHost": "",
            "smtpPort": None,
            "smtpUseTls": True,
            "smtpUsername": "",
            "smtpPasswordSaved": False,
            "canSend": self.can_send,
            "canConnect": self.can_connect,
            "idleEnabled": False,
            "special": self.loads(self.special_json, {}),
            "unread": self.loads(self.unread_json, {}),
            "backfill": self.loads(self.backfill_json, {}),
            "signature": self.signature or "",
            "signatureAuto": bool(self.signature_auto),
        }


class MailMessage(Base, JSONMixin):
    """One fetched message, cached whole: text for reading and search, the
    original HTML kept verbatim and sanitised on every read."""

    __tablename__ = "mail_messages"
    __table_args__ = (
        UniqueConstraint("account_id", "folder", "uid", name="uq_mail_account_folder_uid"),
        Index("ix_mail_listing", "account_id", "folder", "date_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    account_id: Mapped[str] = mapped_column(String(32), index=True)
    folder: Mapped[str] = mapped_column(String(255), default="INBOX")
    uid: Mapped[int] = mapped_column(Integer)
    message_id: Mapped[str | None] = mapped_column(String(512), nullable=True, index=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(512), nullable=True)
    #: RFC 822 References, kept so a reply threads correctly.
    references: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    from_name: Mapped[str | None] = mapped_column(String(255), nullable=True, default="")
    from_address: Mapped[str | None] = mapped_column(String(255), nullable=True, default="", index=True)
    to_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    cc_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    date_at: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    #: Read only when used: it is most of the database.
    html: Mapped[str | None] = mapped_column(Text, nullable=True, deferred=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    #: Names, types and sizes.
    attachments_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seen: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    flagged: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    answered: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    #: For Outlook mail: the item's EntryID, and its folder's. `uid` is made from the EntryID.
    remote_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    remote_folder: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)

    def to_dict(self, *, include_body: bool = False) -> dict[str, Any]:
        attachments = self.loads(self.attachments_json, []) or []
        payload: dict[str, Any] = {
            "id": self.id,
            "accountId": self.account_id,
            "folder": self.folder,
            "uid": self.uid,
            "messageId": self.message_id,
            "subject": self.subject or "",
            "from": {"name": self.from_name or "", "address": self.from_address or ""},
            "to": self.loads(self.to_json, []),
            "cc": self.loads(self.cc_json, []),
            "dateAt": self.date_at,
            "snippet": self.snippet or "",
            "attachments": attachments,
            "hasAttachments": bool(attachments),
            "sizeBytes": self.size_bytes,
            "seen": bool(self.seen),
            "flagged": bool(self.flagged),
            "answered": bool(self.answered),
        }
        if include_body:
            payload["body"] = self.body or ""
            payload["hasHtml"] = bool((self.html or "").strip())
        return payload


class MailPart(Base, JSONMixin):
    """An inline image (`inline`) or a kept attachment (`attachment`) of a message."""

    __tablename__ = "mail_parts"
    __table_args__ = (Index("ix_mail_parts_message", "message_id", "idx"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    message_id: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="inline")
    idx: Mapped[int] = mapped_column(Integer, default=0)
    content_id: Mapped[str | None] = mapped_column(String(255), nullable=True, default="")
    content_type: Mapped[str | None] = mapped_column(String(120), nullable=True, default="application/octet-stream")
    name: Mapped[str | None] = mapped_column(String(255), nullable=True, default="")
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class MailOutgoing(Base, JSONMixin):
    """A message on its way out, or one that went. The undo window is
    `send_at`; the worker sends a queued row once it has passed."""

    __tablename__ = "mail_outgoing"
    __table_args__ = (Index("ix_mail_outgoing_due", "status", "send_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    account_id: Mapped[str] = mapped_column(String(32), index=True)
    to_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    cc_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    bcc_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    subject: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    #: The plain-text part, always written.
    body: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    html: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(512), nullable=True)
    references: Mapped[str | None] = mapped_column(Text, nullable=True)
    reply_to_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: The message this forwards, so Outlook can forward the item itself.
    forward_of_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: queued, sending, sent, failed or cancelled.
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    send_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sent_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "accountId": self.account_id,
            "to": self.loads(self.to_json, []),
            "cc": self.loads(self.cc_json, []),
            "bcc": self.loads(self.bcc_json, []),
            "subject": self.subject or "",
            "body": self.body or "",
            "html": self.html or "",
            "scheduled": bool(self.scheduled),
            "status": self.status or "queued",
            "sendAt": self.send_at,
            "sentAt": self.sent_at,
            "error": self.error,
            "replyToId": self.reply_to_id,
            "createdAt": self.created_at,
        }


class MailUpload(Base, JSONMixin):
    """A file waiting to go out with a message. `outgoing_id` is empty while
    the message is still being written."""

    __tablename__ = "mail_uploads"
    __table_args__ = (Index("ix_mail_uploads_outgoing", "outgoing_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    outgoing_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True, default="")
    content_type: Mapped[str | None] = mapped_column(String(120), nullable=True, default="application/octet-stream")
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    #: An image placed in the body, sent as a `cid:` part.
    inline: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    content_id: Mapped[str | None] = mapped_column(String(255), nullable=True, default="")
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name or "",
            "contentType": self.content_type or "application/octet-stream",
            "size": self.size_bytes or 0,
            "inline": bool(self.inline),
            "contentId": self.content_id or "",
        }


class MailDraft(Base, JSONMixin):
    """A reply being written to a received message."""

    __tablename__ = "mail_drafts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    message_id: Mapped[str] = mapped_column(String(32), index=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    source: Mapped[str | None] = mapped_column(String(16), nullable=True, default="user")
    #: Overrides for the reply's To, Cc and Subject. Empty means taken from the email.
    to_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    cc_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int | None] = mapped_column(Integer, nullable=True, default=now_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "messageId": self.message_id,
            "body": self.body or "",
            "source": self.source or "user",
            "to": self.loads(self.to_json, None) if self.to_json else None,
            "cc": self.loads(self.cc_json, None) if self.cc_json else None,
            "subject": self.subject,
            "updatedAt": self.updated_at or self.created_at,
        }


class MailNewDraft(Base, JSONMixin):
    """A new email that has not been sent. Nothing here sends."""

    __tablename__ = "mail_new_drafts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    account_id: Mapped[str] = mapped_column(String(32), index=True)
    to_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    cc_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    subject: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    body: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    #: user, or chat when a chat tool wrote it.
    source: Mapped[str | None] = mapped_column(String(16), nullable=True, default="user")
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int | None] = mapped_column(Integer, nullable=True, default=now_ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "accountId": self.account_id,
            "to": self.loads(self.to_json, []) or [],
            "cc": self.loads(self.cc_json, []) or [],
            "subject": self.subject or "",
            "body": self.body or "",
            "source": self.source or "user",
            "createdAt": self.created_at,
            "updatedAt": self.updated_at or self.created_at,
        }


# Calendar. Calendars ("sources") and their events. A local calendar lives
# only here; a calendar link (.ics) and a CalDAV calendar are copies of a
# remote one, kept current by src/calendarsync.py. Passwords are sealed and
# never serialised.


class CalendarSource(Base, JSONMixin):
    """One calendar.

    `kind` says where its events live:

    - **local**: in this database only. Always editable.
    - **ics**: a calendar link, read again in the background. Read only.
    - **caldav**: a collection on a CalDAV server, two-way. `read_only` is
      set when the server says this account may not write to it.

    - **outlook**: a calendar folder in classic Outlook on this PC
      (`src/outlookcalsync.py`). `url` is the folder's EntryID, `server` the
      store's. Two-way through Outlook.
    """

    __tablename__ = "calendar_sources"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="")
    kind: Mapped[str] = mapped_column(String(16), default="local")
    #: Shown on the Calendar page. Hidden calendars keep syncing.
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    read_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    #: The link (ics) or the collection address (caldav). A calendar link can
    #: carry a secret token, so `to_dict()` gives only its host.
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    #: The account's own address on a CalDAV server (calendar-user-address-set),
    #: written as ORGANIZER when an event with people is saved there.
    account_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: The address that was typed, kept so the calendar can be found again.
    server: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: For a calendar link: the server's ETag and Last-Modified from the last read.
    http_etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    http_modified: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_sync_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Consecutive failures, for the worker's backoff.
    fail_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int | None] = mapped_column(Integer, nullable=True, default=now_ms)

    @property
    def is_remote(self) -> bool:
        return (self.kind or "local") != "local"

    @property
    def writable(self) -> bool:
        kind = self.kind or "local"
        return kind in ("local", "outlook") or (kind == "caldav" and not self.read_only)

    def host(self) -> str:
        from urllib.parse import urlsplit

        try:
            return (urlsplit(self.url or "").hostname or "").lower()
        except ValueError:
            return ""

    def to_dict(self) -> dict[str, Any]:
        kind = self.kind or "local"
        return {
            "id": self.id,
            "name": self.name or "",
            "kind": kind,
            "enabled": self.enabled is not False,
            "readOnly": not self.writable,
            "host": self.host(),
            # A CalDAV collection address is not a secret; a calendar link may be.
            "url": (self.url or "") if kind == "caldav" else "",
            "server": (self.server or "") if kind == "caldav" else "",
            "username": self.username or "",
            "passwordSaved": bool(self.password),
            "lastSyncAt": self.last_sync_at,
            "lastError": self.last_error,
        }


class CalendarEvent(Base, JSONMixin):
    """One event, or one changed occurrence of a repeating event.

    **Times are UTC milliseconds.** An all-day event stores midnight UTC of
    its date and is shown with UTC getters: a date, not an instant. `tzid`
    is the zone a repeating event's wall-clock time belongs to, so "every
    Monday at 9" stays at 9 across a daylight saving change.

    A repeat is kept as its RRULE and expanded when a window is asked for.
    An occurrence changed on its own is a second row with the same `uid`
    and `recurrence_at` (the start it replaces), as RECURRENCE-ID does in
    iCalendar.
    """

    __tablename__ = "calendar_events"
    __table_args__ = (
        Index("ix_calendar_events_window", "source_id", "start_at"),
        Index("ix_calendar_events_uid", "source_id", "uid"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(String(32), index=True)
    uid: Mapped[str] = mapped_column(String(255), default="")
    #: Set on an occurrence changed on its own: the start of the occurrence it replaces.
    recurrence_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    description: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    location: Mapped[str | None] = mapped_column(Text, nullable=True, default="")
    #: The event's own link (iCalendar URL), if it has one.
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_at: Mapped[int] = mapped_column(Integer, default=0)
    end_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    all_day: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    tzid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: RFC 5545 RRULE without the "RRULE:" prefix. Empty means it happens once.
    rrule: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Occurrences removed from a series, as UTC millisecond starts.
    exdates_json: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")
    #: confirmed, tentative or cancelled.
    status: Mapped[str | None] = mapped_column(String(16), nullable=True, default="confirmed")
    #: {"name", "address"} or empty.
    organizer_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: [{"name", "address", "kind", "response"}]: kind is required, optional
    #: or resource; response is none, accepted, declined, tentative or organizer.
    attendees_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: iCalendar SEQUENCE, raised on every change written back.
    sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: CalDAV: the event's address on the server and the version last seen.
    href: Mapped[str | None] = mapped_column(Text, nullable=True)
    etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: What the server is still owed: "put", "delete", or empty.
    pending: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Meeting notes in the Vault, by occurrence start: {"<ms>": "Meetings/..."}.
    notes_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int | None] = mapped_column(Integer, nullable=True, default=now_ms)

    @property
    def attendees(self) -> list[dict[str, Any]]:
        value = self.loads(self.attendees_json, [])
        return value if isinstance(value, list) else []

    @property
    def organizer(self) -> dict[str, Any] | None:
        value = self.loads(self.organizer_json, None)
        return value if isinstance(value, dict) and (value.get("address") or value.get("name")) else None

    @property
    def exdates(self) -> list[int]:
        value = self.loads(self.exdates_json, [])
        return [int(v) for v in value if isinstance(v, (int, float))] if isinstance(value, list) else []

    @property
    def notes(self) -> dict[str, str]:
        value = self.loads(self.notes_json, {})
        return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sourceId": self.source_id,
            "uid": self.uid or "",
            "recurrenceAt": self.recurrence_at,
            "title": self.title or "",
            "description": self.description or "",
            "location": self.location or "",
            "url": self.url or "",
            "startAt": self.start_at,
            "endAt": self.end_at,
            "allDay": bool(self.all_day),
            "tz": self.tzid or "",
            "rrule": self.rrule or "",
            "exdates": self.exdates,
            "status": self.status or "confirmed",
            "organizer": self.organizer,
            "attendees": self.attendees,
            "pending": self.pending or None,
        }


# Agents. An agent is a saved way of working: instructions, a model, what it
# may use and where its result goes. Each run is backed by a chat session of
# kind "agent", so a run is answered by the chat engine and shown like a chat.


class Agent(Base, JSONMixin):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="New agent")
    description: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    #: {"provider", "model", ...} as the chat composer picks it; None means the default model.
    model_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: {ability key: bool}, see src/agents.py ABILITIES.
    abilities_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: "auto" or "ask", as in chat.
    mode: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: Folders it works in: a JSON list of absolute paths.
    folders_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Where the result goes: {"kind": "none" | "note" | "draft", "folder", "to"}.
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    starred: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    template: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    last_run_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The connections it may use when its "connections" ability is on: a JSON list of ids.
    connections_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Memory: it reads About me and Terms (None means yes), and keeps notes of its own (None means no).
    uses_memory: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    learns: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Whether docker_run may use the internet: "allow" or "never"; None means ask.
    docker_network: Mapped[str | None] = mapped_column(String(8), nullable=True)


class AgentRun(Base, JSONMixin):
    """One run of an agent. `status` is working, needs_you, done, failed,
    stopped or interrupted. `pending_json` is the OK card it waits on."""

    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    agent_id: Mapped[str] = mapped_column(String(32), index=True)
    #: The agent's name when it ran, so a run still reads after a rename or delete.
    agent_name: Mapped[str] = mapped_column(String(120), default="")
    session_id: Mapped[str] = mapped_column(String(32), default="")
    task: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="working", index=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms, index=True)
    ended_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: What it made: {"files": [...], "note": {...}, "draft": {...}, "problem": "..."}.
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: An interrupted run the person put away from Needs you.
    dismissed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Set when the run is one step of a workflow run (src/workflowrun.py).
    workflow_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    workflow_step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: "person" (or None, for runs from before 5c) or "schedule" (src/scheduler.py).
    started_by: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: The schedule that started it, if one did.
    schedule_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)


# Workflows. A workflow is a graph of steps (agents and Python) with a layout;
# see src/workflows.py for the graph and src/workflowrun.py for a run.


class Workflow(Base, JSONMixin):
    __tablename__ = "workflows"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="New workflow")
    description: Mapped[str] = mapped_column(Text, default="")
    #: {"nodes", "edges", "sendBack", "picks", "forEach", "layout"}, see src/workflows.py.
    graph_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    starred: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    template: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    last_run_at: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WorkflowRun(Base, JSONMixin):
    """One run of a workflow. `status` is working, needs_you, done, failed,
    stopped or interrupted, as for an agent run. `steps_json` holds each
    step's state, `graph_json` the graph as it was when the run started."""

    __tablename__ = "workflow_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    workflow_id: Mapped[str] = mapped_column(String(32), index=True)
    workflow_name: Mapped[str] = mapped_column(String(120), default="")
    request: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="working", index=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms, index=True)
    ended_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The run folder, relative to the Vault.
    folder: Mapped[str | None] = mapped_column(Text, nullable=True)
    graph_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: {node id: {status, answer, fields, runId, error, tries, task, note, files, ...}}.
    steps_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: For each task: [{title, status, answers}].
    tasks_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: {"answer": {...}, "folder": {...}, "files": [...], "notes": [...]}.
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: "person" for Run, "schedule" for a run a schedule started (src/scheduler.py).
    started_by: Mapped[str | None] = mapped_column(String(16), nullable=True)
    dismissed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: The schedule that started it, if one did.
    schedule_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    #: The chat whose message started it with an @ mention (src/chat.py), if one did.
    chat_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)


class Schedule(Base, JSONMixin):
    """An agent or workflow that runs on its own: at a time (`cron`), when an
    email arrives (`words` narrows it), or when a run of another agent or
    workflow finishes (`after_kind`, `after_id`). See src/scheduler.py."""

    __tablename__ = "schedules"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="")
    #: "agent" or "workflow", and which one.
    target_kind: Mapped[str] = mapped_column(String(16), default="agent")
    target_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    #: "time", "mail" or "run".
    trigger: Mapped[str] = mapped_column(String(8), default="time")
    cron: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Mail only: it runs only when the email mentions one of these (comma separated).
    words: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    after_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: What it should work on: the task or request each run gets.
    task: Mapped[str] = mapped_column(Text, default="")
    #: "own" (as the agent or workflow says) or "note" (a note in the Vault).
    output: Mapped[str | None] = mapped_column(String(8), nullable=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    #: The next time is counted from here: set when it runs, is switched on or changed.
    anchor_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_run_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: One line about the last time it was due: started, skipped, held back.
    last_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: When it started runs in the last hour, for the loop guard: a JSON list of ms.
    fired_json: Mapped[str | None] = mapped_column(Text, nullable=True)


# Connections (src/connections.py): an MCP server by link or by command, or an
# API by its address. The key and any variables typed before a command are
# sealed and never sent to the page.


class Connection(Base, JSONMixin):
    __tablename__ = "connections"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), default="")
    #: "mcp_url", "mcp_command" or "api".
    kind: Mapped[str] = mapped_column(String(16), default="mcp_url")
    #: The link, the command line (without leading NAME=value pairs) or the API's base address.
    address: Mapped[str] = mapped_column(Text, default="")
    #: A key or token, sent as `key_name` (a header for links and APIs, a variable for commands).
    key: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    key_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: NAME=value pairs typed before a command: a JSON object, sealed.
    env: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: "connected", "needs_key", "failed" or "" (not tried yet).
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The tools it offered when last connected: [{name, title, description, inputSchema, readOnly}].
    tools_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    checked_at: Mapped[int | None] = mapped_column(Integer, nullable=True)


# Claude Desktop (src/claudeserver.py, src/proposals.py). What Claude makes or
# changes waits here until the person turns it on, applies it or discards it.


class ClaudeProposal(Base, JSONMixin):
    """A change Claude Desktop asked for. `kind` is agent, workflow, schedule or
    app; `action` is create or edit. A new agent, workflow or schedule exists
    at once, switched off (`target_id`); a new app and every edit exist only
    here (`payload_json`) until the person applies them."""

    __tablename__ = "claude_proposals"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(16), default="agent")
    action: Mapped[str] = mapped_column(String(8), default="create")
    target_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    #: The name it had when proposed, for the card when the item is gone.
    name: Mapped[str] = mapped_column(String(120), default="")
    payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: "pending", "applied" or "discarded".
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    resolved_at: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ClaudeRequest(Base):
    """One request from Claude Desktop: when, and the tool or method name.
    Never its arguments or what was answered."""

    __tablename__ = "claude_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[int] = mapped_column(Integer, default=now_ms, index=True)
    what: Mapped[str] = mapped_column(String(64), default="")
    ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class Device(Base):
    """Another device signed in over the tailnet (src/devices.py). The key itself
    is never stored: only its SHA-256."""

    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80), default="")
    key_hash: Mapped[str] = mapped_column(String(64), index=True, default="")
    #: The Tailscale login `tailscale serve` passed along when it signed in, if any.
    login: Mapped[str] = mapped_column(String(200), default="")
    agent: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    last_seen: Mapped[int] = mapped_column(Integer, default=now_ms)


_engine: Engine | None = None
SessionLocal = sessionmaker(autoflush=False, expire_on_commit=False)


def _on_connect(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def engine() -> Engine:
    global _engine
    if _engine is None:
        path = config.settings.db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(
            f"sqlite:///{path}", connect_args={"check_same_thread": False}, future=True
        )
        event.listen(_engine, "connect", _on_connect)
        SessionLocal.configure(bind=_engine)
    return _engine


def _add_missing_columns(bind: Engine) -> list[str]:
    """Add columns that exist on a model but not yet in the file. Nullable
    only, so old rows stay valid. Returns what was added."""
    added: list[str] = []
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        have = {column["name"] for column in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in have:
                continue
            kind = column.type.compile(dialect=bind.dialect)
            with bind.begin() as conn:
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}'))
            added.append(f"{table.name}.{column.name}")
    return added


def init_db() -> None:
    bind = engine()
    Base.metadata.create_all(bind)
    _add_missing_columns(bind)
    # The chat search index: created when missing and filled for older chats.
    from src import chatindex

    chatindex.ensure(bind)


def dispose() -> None:
    """Close the engine. Tests call this before pointing at a new data folder."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


def get_db() -> Iterator[Session]:
    engine()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Preferences: small JSON values by key.


def get_pref(db: Session, key: str, default: Any = None) -> Any:
    row = db.get(Preference, key)
    if row is None:
        return default
    try:
        return json.loads(row.value_json)
    except ValueError:
        return default


def set_pref(db: Session, key: str, value: Any) -> None:
    row = db.get(Preference, key)
    encoded = json.dumps(value, ensure_ascii=False)
    if row is None:
        db.add(Preference(key=key, value_json=encoded, updated_at=now_ms()))
    else:
        row.value_json = encoded
        row.updated_at = now_ms()


def set_secret(db: Session, name: str, value: str) -> None:
    row = db.get(Secret, name)
    hint = secret_storage.hint(value)
    if row is None:
        db.add(Secret(name=name, value=value, hint=hint, updated_at=now_ms()))
    else:
        row.value = value
        row.hint = hint
        row.updated_at = now_ms()


def get_secret(db: Session, name: str) -> str:
    row = db.get(Secret, name)
    return row.value if row is not None else ""
