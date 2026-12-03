"""A remote calendar and the copy here, kept the same.

**Down** (`sync`): a CalDAV calendar's events for the window (four months
back, thirteen ahead) are merged into the rows by UID and RECURRENCE-ID: a
known event is updated in place (its id, and its meeting notes, stay), a
new one is added, and one the server no longer has goes here too. A
calendar link is read whole, only when it changed (ETag, Last-Modified).

**Up** (`write_back`, `push_pending`): on a CalDAV calendar this account may
write to, an event made or changed here is PUT to the server by its own
address, and one deleted here is DELETEd. When the server cannot be reached
the row keeps `pending` and the next pass tries again. When both sides
changed an event, the server wins (it is what every other device sees) and
the calendar's `last_error` says which event.

These functions are synchronous and run in a worker thread (a route, the
background worker, or a chat tool through `asyncio.to_thread`). The HTTP in
`src/caldav.py` is async and runs here with `asyncio.run`, under the egress
log purpose "calendar".
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import netlog
from core.database import CalendarEvent, CalendarSource, get_pref, new_id, now_ms
from core.egress import Guard, policy_from
from core.exceptions import AthenaError, BadRequest
from src import caldav, ical
from src.ical import VEvent

log = logging.getLogger("athena.calendarsync")

DAY_MS = 86_400_000
WINDOW_BACK_DAYS = 120
WINDOW_AHEAD_DAYS = 400

T = TypeVar("T")


def run(coro: Coroutine[Any, Any, T]) -> T:
    """Run one of caldav's coroutines from a worker thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        with netlog.purpose("calendar"):
            return asyncio.run(coro)
    coro.close()
    raise RuntimeError("Calendar requests run in a worker thread, not on the event loop.")


def guard_for(db: Session) -> Guard:
    """The app's guard. A calendar the person added counts as turned on."""
    return Guard(policy_from(get_pref(db, "networkPolicy", "open")), endpoint_enabled=True,
                 allowed_hosts=frozenset(get_pref(db, "allowedHosts", []) or []))


def login_of(source: CalendarSource) -> caldav.Login:
    return caldav.Login(source.username or "", source.password or "")


def window(now: int | None = None) -> tuple[int, int]:
    moment = now if now is not None else now_ms()
    return moment - WINDOW_BACK_DAYS * DAY_MS, moment + WINDOW_AHEAD_DAYS * DAY_MS


@dataclass
class Report:
    added: int = 0
    updated: int = 0
    removed: int = 0
    kept: int = 0
    pushed: int = 0
    overridden: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unchanged: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"added": self.added, "updated": self.updated, "removed": self.removed, "pushed": self.pushed,
                "overridden": list(self.overridden), "errors": list(self.errors), "unchanged": self.unchanged}


# Rows and VEvents.


def vevent_of(row: CalendarEvent) -> VEvent:
    return VEvent(uid=row.uid, title=row.title or "", description=row.description or "", location=row.location or "",
                  url=row.url or "", start_at=row.start_at, end_at=row.end_at, all_day=bool(row.all_day), tzid=row.tzid or "",
                  rrule=row.rrule or "", exdates=row.exdates, recurrence_at=row.recurrence_at, status=row.status or "confirmed",
                  organizer=row.organizer, attendees=row.attendees, sequence=int(row.sequence or 0))


def apply(row: CalendarEvent, item: VEvent) -> None:
    """The server's version onto the row. Keeps the row's id and notes."""
    row.title = item.title
    row.description = item.description
    row.location = item.location
    row.url = item.url or None
    row.start_at = item.start_at
    row.end_at = item.end_at
    row.all_day = item.all_day
    row.tzid = item.tzid or None
    row.rrule = item.rrule or None
    row.exdates_json = CalendarEvent.dumps(item.exdates)
    row.recurrence_at = item.recurrence_at
    row.status = item.status or "confirmed"
    row.organizer_json = CalendarEvent.dumps(item.organizer) if item.organizer else None
    row.attendees_json = CalendarEvent.dumps(item.attendees) if item.attendees else None
    row.sequence = item.sequence or None
    row.updated_at = now_ms()


def same(row: CalendarEvent, item: VEvent) -> bool:
    mine = vevent_of(row)
    keys = ("title", "description", "location", "url", "start_at", "end_at", "all_day", "rrule", "exdates", "recurrence_at",
            "status", "organizer", "attendees")
    return all(getattr(mine, k) == getattr(item, k) for k in keys) and (mine.tzid or "") == (item.tzid or "")


def resource(db: Session, source_id: str, uid: str) -> list[CalendarEvent]:
    """The rows one server resource holds: the event and its changed occurrences."""
    rows = list(db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source_id, CalendarEvent.uid == uid)))
    return sorted(rows, key=lambda r: (r.recurrence_at is not None, r.recurrence_at or 0))


def ics_of(rows: list[CalendarEvent], name: str = "Project Athena") -> str:
    return ical.write_events([vevent_of(r) for r in rows if r.pending != "delete"], name=name)


# Up.


def can_write(source: CalendarSource) -> bool:
    return (source.kind or "") == "caldav" and not source.read_only and bool(source.url)


def _push_uid(db: Session, source: CalendarSource, uid: str, guard: Guard) -> None:
    rows = [r for r in resource(db, source.id, uid) if r.pending != "delete"]
    if not rows:
        return
    href = next((r.href for r in rows if r.href), "") or ""
    etag = next((r.etag for r in rows if r.etag), "") or ""
    text = ics_of(rows, source.name or "Calendar")
    new_href, new_etag = run(caldav.put(source.url or "", login_of(source), guard, uid=uid, text=text, href=href, etag=etag))
    for row in rows:
        row.href = new_href
        row.etag = new_etag or None
        row.pending = None


def write_back(db: Session, source: CalendarSource, row: CalendarEvent, guard: Guard | None = None) -> bool:
    """An event's resource onto its CalDAV calendar, now. A local calendar has
    nothing to do. On failure the rows stay `pending` and the reason is on
    the calendar; the local change stands. Does not commit."""
    if not can_write(source):
        return True
    for other in resource(db, source.id, row.uid):
        if other.pending != "delete":
            other.pending = "put"
    try:
        _push_uid(db, source, row.uid, guard or guard_for(db))
    except caldav.Stale:
        source.last_error = f"The server had a newer version of {row.title or 'an event'}. Refresh to get it."
        return False
    except AthenaError as exc:
        source.last_error = exc.message
        log.info("calendar %s: %s not written back: %s", source.id, row.uid, exc.message)
        return False
    source.last_error = None
    return True


def remove_remote(db: Session, source: CalendarSource, rows: list[CalendarEvent], guard: Guard | None = None) -> bool:
    """A whole resource off its server, then out of the database. On failure
    the rows stay, marked `pending = "delete"` (hidden everywhere), for the
    next pass. Does not commit."""
    href = next((r.href for r in rows if r.href), "")
    if not can_write(source) or not href:
        for row in rows:
            db.delete(row)
        return True
    etag = next((r.etag for r in rows if r.etag), "") or ""
    try:
        run(caldav.remove(href, login_of(source), guard or guard_for(db), etag=etag))
    except caldav.Stale:
        # Changed elsewhere meanwhile: delete it anyway, without the version check.
        try:
            run(caldav.remove(href, login_of(source), guard or guard_for(db)))
        except AthenaError as exc:
            return _keep_for_later(source, rows, exc)
    except AthenaError as exc:
        return _keep_for_later(source, rows, exc)
    for row in rows:
        db.delete(row)
    return True


def _keep_for_later(source: CalendarSource, rows: list[CalendarEvent], exc: AthenaError) -> bool:
    for row in rows:
        row.pending = "delete"
    source.last_error = exc.message
    return False


def push_pending(db: Session, source: CalendarSource, guard: Guard, report: Report | None = None) -> Report:
    """Everything the server is still owed for this calendar."""
    report = report or Report()
    if not can_write(source):
        return report
    rows = list(db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source.id, CalendarEvent.pending.is_not(None))))
    deletes = {r.uid for r in rows if r.pending == "delete" and r.recurrence_at is None}
    puts = {r.uid for r in rows if r.pending == "put"} - deletes
    for uid in deletes:
        remove_remote(db, source, resource(db, source.id, uid), guard)
    for uid in puts:
        try:
            _push_uid(db, source, uid, guard)
            report.pushed += 1
        except caldav.Stale:
            for row in resource(db, source.id, uid):
                row.pending = None
            report.overridden.append(next((r.title for r in resource(db, source.id, uid) if r.title), uid))
        except AthenaError as exc:
            report.errors.append(exc.message)
    return report


# Down.


def merge(db: Session, source: CalendarSource, items: list[caldav.Item], *, window_start: int | None = None,
          window_end: int | None = None, report: Report | None = None) -> Report:
    """Server events into the rows. Without a window (a calendar link) the
    list is the whole calendar, so anything missing from it goes."""
    report = report or Report()
    existing: dict[tuple[str, int | None], CalendarEvent] = {}
    for row in db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source.id)):
        existing.setdefault((row.uid, row.recurrence_at), row)
    seen: set[tuple[str, int | None]] = set()
    seen_uids: set[str] = set()
    for item in items:
        for event in item.events:
            key = (event.uid[:255], event.recurrence_at)
            if not key[0] or key in seen:
                continue
            seen.add(key)
            seen_uids.add(key[0])
            row = existing.get(key)
            if row is None:
                row = CalendarEvent(id=new_id(), source_id=source.id, uid=key[0], start_at=event.start_at, created_at=now_ms())
                apply(row, event)
                row.href = item.href or None
                row.etag = item.etag or None
                db.add(row)
                existing[key] = row
                report.added += 1
                continue
            if row.pending is not None:
                report.kept += 1  # ours is newer, or still to be deleted there
                continue
            if not same(row, event):
                apply(row, event)
                report.updated += 1
            else:
                report.kept += 1
            row.href = item.href or row.href
            row.etag = item.etag or row.etag
    for key, row in existing.items():
        if key in seen or row.pending is not None:
            continue
        if window_start is not None and window_end is not None and key[0] not in seen_uids and not _in_window(row, window_start, window_end):
            continue
        db.delete(row)
        report.removed += 1
    return report


def _in_window(row: CalendarEvent, start: int, end: int) -> bool:
    if row.rrule:
        return row.start_at <= end
    last = row.end_at or row.start_at
    return last >= start and row.start_at <= end


def _record_failure(db: Session, source: CalendarSource, message: str) -> None:
    source.last_error = message
    source.fail_count = int(source.fail_count or 0) + 1
    source.updated_at = now_ms()
    db.commit()


def sync(db: Session, source: CalendarSource, *, guard: Guard | None = None, now: int | None = None) -> Report:
    """One pass for one remote calendar: push what is owed, read, merge.
    Commits. Raises the read's error after noting it on the calendar."""
    kind = source.kind or "local"
    if kind == "outlook":
        from src import outlookcalsync

        return outlookcalsync.sync(db, source)
    if kind not in ("caldav", "ics"):
        raise BadRequest(f"{source.name} is on this computer; there is nothing to refresh.")
    if not source.url:
        raise BadRequest(f"{source.name} has no address saved.")
    guard = guard or guard_for(db)
    moment = now if now is not None else now_ms()
    report = Report()
    try:
        if kind == "caldav":
            push_pending(db, source, guard, report)
            db.commit()
            start, end = window(moment)
            items = run(caldav.fetch_items(source.url, login_of(source), guard, window_start=start, window_end=end))
            merge(db, source, items, window_start=start, window_end=end, report=report)
        else:
            link = run(caldav.fetch_link(source.url, guard, login=login_of(source), etag=source.http_etag or "",
                                         modified=source.http_modified or ""))
            if link.status == 304:
                report.unchanged = True
            else:
                events = ical.parse_events(link.text)
                merge(db, source, [caldav.Item(href="", etag="", events=events)], report=report)
                source.http_etag = link.etag or None
                source.http_modified = link.modified or None
                if not (source.name or "").strip():
                    source.name = ical.calendar_name(link.text) or source.host() or "Calendar"
    except AthenaError as exc:
        db.rollback()
        fresh = db.get(CalendarSource, source.id)
        if fresh is not None:
            _record_failure(db, fresh, exc.message)
        raise
    source.last_sync_at = moment
    source.fail_count = 0
    if report.overridden:
        source.last_error = f"The server had newer versions of: {', '.join(report.overridden[:3])}. Its versions were kept."
    elif report.errors:
        source.last_error = report.errors[0]
    else:
        source.last_error = None
    source.updated_at = moment
    db.commit()
    return report
