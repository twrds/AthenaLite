"""The database tells the live stream what changed.

One hook on the session instead of a `publish()` in every route: each flush
notes which tables it touched, and the commit that lands them publishes one
event per topic (src/live.py). Tables not listed here are left out.
Later stages add their tables (mail, calendar, runs and so on) to `TOPICS`.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

log = logging.getLogger("athena.livehooks")

#: Table to topic.
TOPICS: dict[str, str] = {
    "preferences": "prefs",
    "chat_sessions": "chats",
    "mail_accounts": "mail",
    "mail_messages": "mail",
    "mail_outgoing": "mail",
    "mail_new_drafts": "mail",
    "mail_drafts": "mail",
    "mail_parts": "mail",
    "mail_uploads": "mail",
    "calendar_sources": "calendar",
    "calendar_events": "calendar",
    "agents": "agents",
    "agent_runs": "agents",
    # Workflows and schedules share the agents topic: one page, and Home shows all three.
    "workflows": "agents",
    "workflow_runs": "agents",
    "schedules": "agents",
    "connections": "connections",
    # Claude Desktop's proposals show under Needs you on Home; its requests in Settings.
    "claude_proposals": "agents",
    "claude_requests": "claude",
}

_installed = False


def _note(session: Session, instances: Any) -> None:
    pending = session.info.setdefault("live", {})
    for obj in instances:
        topic = TOPICS.get(getattr(obj, "__tablename__", ""))
        if topic is None:
            continue
        entry = pending.setdefault(topic, {"count": 0, "keys": []})
        entry["count"] += 1
        key = getattr(obj, "key", None) or getattr(obj, "id", None)
        if key is not None and len(entry["keys"]) < 20:
            entry["keys"].append(str(key))


def _after_flush(session: Session, _context: Any) -> None:
    _note(session, session.new)
    _note(session, session.dirty)
    _note(session, session.deleted)


def _after_commit(session: Session) -> None:
    pending = session.info.pop("live", None)
    if not pending:
        return
    from src import live

    for topic, entry in pending.items():
        try:
            live.publish(topic, entry)
        except Exception:  # noqa: BLE001  never fails the commit
            log.debug("live publish for %s failed", topic)


def _after_rollback(session: Session) -> None:
    session.info.pop("live", None)


def install() -> None:
    global _installed
    if _installed:
        return
    event.listen(Session, "after_flush", _after_flush)
    event.listen(Session, "after_commit", _after_commit)
    event.listen(Session, "after_rollback", _after_rollback)
    _installed = True
