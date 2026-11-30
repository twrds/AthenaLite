"""Tokens generated: every token a model wrote, for the counter in the sidebar.

`providers.stream_chat` reports each answer here: while it streams, an
estimate from the text so far (about 4 characters a token), and when it ends,
the exact count the server gave (or the estimate, from a server that gives
none). So chats, agents, apps, chat titles and memory reviews all count.

The total and the last two weeks, day by day, are kept in one preference
(`tokensGenerated`) in the database on this computer. Nothing here is sent
anywhere. The live stream (topic `tokens`) carries the total, answers in
flight included, so the counter rolls up while an answer streams.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from typing import Any

log = logging.getLogger("athena.tokens")

PREF = "tokensGenerated"
#: Days kept, for Today and the last 7 days.
KEEP_DAYS = 14
#: Characters per token, for an answer still streaming or a server that gives no count.
CHARS_PER_TOKEN = 4
#: How often an answer in flight tells the live stream, in seconds.
LIVE_EVERY = 0.25

_lock = threading.Lock()
_stored: dict[str, Any] | None = None
_live: dict[str, int] = {}
_told: dict[str, float] = {}


def estimate(chars: int) -> int:
    return (max(0, int(chars)) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _today() -> str:
    return dt.date.today().isoformat()


def _load() -> dict[str, Any]:
    global _stored
    if _stored is None:
        from core.database import SessionLocal, engine, get_pref

        engine()
        db = SessionLocal()
        try:
            raw = get_pref(db, PREF) or {}
        finally:
            db.close()
        days = raw.get("days") if isinstance(raw, dict) and isinstance(raw.get("days"), dict) else {}
        _stored = {"total": max(0, int(raw.get("total") or 0)) if isinstance(raw, dict) else 0,
                   "days": {str(k): max(0, int(v or 0)) for k, v in days.items()}}
    return _stored


def _save(state: dict[str, Any]) -> None:
    from core.database import SessionLocal, engine, set_pref

    engine()
    db = SessionLocal()
    try:
        set_pref(db, PREF, state)
        db.commit()
    finally:
        db.close()


def summary() -> dict[str, int]:
    """`{total, today, week}`, answers in flight included in all three."""
    with _lock:
        state = _load()
        flying = sum(_live.values())
        days = state["days"]
        start = dt.date.today() - dt.timedelta(days=6)
        week = sum(n for day, n in days.items() if day >= start.isoformat())
        return {"total": state["total"] + flying, "today": days.get(_today(), 0) + flying, "week": week + flying}


def _publish() -> None:
    from src import live

    live.publish("tokens", summary())


def progress(key: str, tokens: int) -> None:
    """An answer still streaming has written about this many tokens."""
    try:
        with _lock:
            _live[key] = max(0, int(tokens))
            now = time.monotonic()
            due = now - _told.get(key, 0.0) >= LIVE_EVERY
            if due:
                _told[key] = now
        if due:
            _publish()
    except Exception:  # noqa: BLE001  a counter is never worth failing an answer
        log.debug("could not count tokens in flight", exc_info=True)


def finish(key: str, tokens: int) -> None:
    """The answer ended: add what it wrote to the total."""
    try:
        with _lock:
            _live.pop(key, None)
            _told.pop(key, None)
            tokens = max(0, int(tokens))
            if tokens:
                state = _load()
                state["total"] += tokens
                today = _today()
                state["days"][today] = state["days"].get(today, 0) + tokens
                cutoff = (dt.date.today() - dt.timedelta(days=KEEP_DAYS - 1)).isoformat()
                state["days"] = {d: n for d, n in state["days"].items() if d >= cutoff}
                _save(state)
        _publish()
    except Exception:  # noqa: BLE001  a counter is never worth failing an answer
        log.debug("could not count tokens", exc_info=True)


def reset() -> None:
    """For tests: forget what is held in memory (the database is the test's own)."""
    global _stored
    with _lock:
        _stored = None
        _live.clear()
        _told.clear()
