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

from sqlalchemy import Integer, String, Text, create_engine, event, inspect, text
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
