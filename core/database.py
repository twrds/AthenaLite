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
