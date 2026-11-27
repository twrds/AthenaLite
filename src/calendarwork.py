"""Calendar links and CalDAV calendars, refreshed without anyone pressing Refresh.

One pass over every remote calendar (`calendarsync.sync`): shortly after the
app starts, every `calendarRefreshMinutes` after that, and at once when
`poke()` is called (a calendar was added or its sign-in changed). A calendar
whose server fails waits longer each time (`BACKOFF`) with the reason on
its row; the others are not held up by it. Each pass runs in a thread,
because CalDAV is a blocking round trip and the loop has streams to serve.

The page hears about changes through the database hook (topic `calendar`).

Set `ATHENA_LITE_CALENDAR_WORKER=0` to keep it from starting (tests do).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from typing import Any

from sqlalchemy import select

from core.database import CalendarSource, SessionLocal, engine, get_pref, now_ms
from core.exceptions import AthenaError

log = logging.getLogger("athena.calendarwork")

FIRST_DELAY = 8.0
DEFAULT_MINUTES = 15
MIN_MINUTES = 5
#: Minutes to wait after consecutive failures.
BACKOFF = (5, 15, 30, 60, 180)

_wake: asyncio.Event | None = None
_stop: asyncio.Event | None = None
_task: asyncio.Task | None = None
_loop: asyncio.AbstractEventLoop | None = None


def enabled() -> bool:
    return os.environ.get("ATHENA_LITE_CALENDAR_WORKER", "1").strip().lower() not in {"0", "false", "off", "no"}


def interval_seconds(minutes: Any) -> float:
    try:
        value = int(minutes)
    except (TypeError, ValueError):
        value = DEFAULT_MINUTES
    return float(max(MIN_MINUTES, value) * 60)


def _due(source: CalendarSource, now: int) -> bool:
    failures = int(source.fail_count or 0)
    if not failures or not source.updated_at:
        return True
    wait = BACKOFF[min(failures, len(BACKOFF)) - 1] * 60_000
    return now - int(source.updated_at) >= wait


def sync_all(*, force: bool = False) -> dict[str, int]:
    """One pass, in the calling thread. Returns counts."""
    from src import calendarsync

    engine()
    summary = {"calendars": 0, "synced": 0, "failed": 0}
    db = SessionLocal()
    try:
        now = now_ms()
        ids = [s.id for s in db.scalars(select(CalendarSource).where(CalendarSource.kind.in_(("caldav", "ics", "outlook"))))
               if force or _due(s, now)]
    finally:
        db.close()
    for source_id in ids:
        summary["calendars"] += 1
        db = SessionLocal()
        try:
            source = db.get(CalendarSource, source_id)
            if source is None:
                continue
            try:
                calendarsync.sync(db, source)
                summary["synced"] += 1
            except AthenaError as exc:
                summary["failed"] += 1
                log.info("calendar %s did not refresh: %s", source_id, exc.message)
            except Exception as exc:  # noqa: BLE001  one calendar never stops the others
                summary["failed"] += 1
                log.warning("calendar %s refresh failed: %s", source_id, type(exc).__name__)
                db.rollback()
        finally:
            db.close()
    return summary


def _minutes() -> Any:
    engine()
    db = SessionLocal()
    try:
        return get_pref(db, "calendarRefreshMinutes", DEFAULT_MINUTES)
    finally:
        db.close()


async def _run() -> None:
    assert _wake is not None and _stop is not None
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_wake.wait(), timeout=FIRST_DELAY)
    while not _stop.is_set():
        _wake.clear()
        try:
            await asyncio.to_thread(sync_all)
        except Exception as exc:  # noqa: BLE001  the worker never dies
            log.warning("calendar pass failed: %s", type(exc).__name__)
        try:
            wait = interval_seconds(await asyncio.to_thread(_minutes))
        except Exception:  # noqa: BLE001
            wait = float(DEFAULT_MINUTES * 60)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_wake.wait(), timeout=wait)


def poke() -> None:
    """Run a pass soon. Safe from any thread; nothing when the worker is off."""
    loop, wake = _loop, _wake
    if loop is None or wake is None or loop.is_closed():
        return
    loop.call_soon_threadsafe(wake.set)


def running() -> bool:
    return _task is not None and not _task.done()


async def start_worker() -> bool:
    global _wake, _stop, _task, _loop
    if not enabled() or running():
        return running()
    _loop = asyncio.get_running_loop()
    _wake = asyncio.Event()
    _stop = asyncio.Event()
    _task = asyncio.create_task(_run(), name="calendar-refresh")
    return True


async def stop_worker() -> None:
    global _wake, _stop, _task, _loop
    if _stop is not None:
        _stop.set()
    if _wake is not None:
        _wake.set()
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await _task
    _task = _wake = _stop = _loop = None
