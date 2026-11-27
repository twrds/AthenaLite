"""Outlook calendars on the Calendar page.

A calendar of kind `outlook` is a calendar folder in classic Outlook on this
PC (`url` holds the folder's EntryID, `server` the store's). Its events are
copied into the calendar table for a window around today, one row per
occurrence, so the page, search, meeting notes and the chat tools treat it
like any other calendar. Outlook keeps the repeat rules: an occurrence's row
has `recurrence_at` (its start) and no rule, and "this event" or "all
events" goes back to Outlook as one occurrence or the series.

Changes go to Outlook first (`src/outlookcalendar.py`), then the days they
touch are copied again. A meeting with attendees is sent by Outlook itself.

All-day events: the calendar table keeps them at midnight UTC of their date,
Outlook at local midnight. `_to_table` and `_to_outlook` convert.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import CalendarEvent, CalendarSource, new_id, now_ms
from core.exceptions import BadRequest
from src import outlookbridge, outlookcalendar

DAY_MS = 86_400_000
WINDOW_BEFORE_DAYS = 90
WINDOW_AFTER_DAYS = 400


def window(now: int | None = None) -> tuple[int, int]:
    moment = now if now is not None else now_ms()
    return moment - WINDOW_BEFORE_DAYS * DAY_MS, moment + WINDOW_AFTER_DAYS * DAY_MS


def _bridge() -> outlookbridge.OutlookBridge:
    return outlookbridge.default()


def status() -> dict[str, Any]:
    """{available, reason, calendars} for Settings, Calendar."""
    bridge = _bridge()
    state = bridge.status()
    if not state["available"]:
        return {"available": False, "reason": state["reason"], "calendars": []}
    try:
        found = outlookcalendar.calendars(bridge)
    except outlookbridge.OutlookError as exc:
        return {"available": False, "reason": exc.message, "calendars": []}
    return {"available": True, "reason": "", "calendars": found}


def add(db: Session, store_id: str, folder_id: str, position: int) -> CalendarSource:
    """Add one Outlook calendar and copy its events."""
    found = next((c for c in outlookcalendar.calendars(_bridge()) if c["id"] == folder_id and c["storeId"] == store_id), None)
    if found is None:
        raise BadRequest("Outlook has no such calendar open.")
    if db.scalars(select(CalendarSource).where(CalendarSource.kind == "outlook", CalendarSource.url == folder_id)).first():
        raise BadRequest("That calendar is already added.")
    stores = {s["id"]: s for s in _bridge().stores()}
    name = found["name"] if found["default"] is False else (found["store"] if "@" in found["store"] else "Outlook")
    source = CalendarSource(id=new_id(), kind="outlook", url=folder_id, server=store_id, name=name[:120], enabled=True,
                            read_only=False, position=position,
                            account_email=(stores.get(store_id, {}).get("address") or None))
    db.add(source)
    db.flush()
    sync(db, source)
    return source


# ─────────────────────────────── Copying ───────────────────────────────


def _to_table(event: dict[str, Any]) -> tuple[int, int]:
    """Outlook's start and end as the table keeps them."""
    start, end = int(event["startMs"]), int(event["endMs"] or event["startMs"])
    if not event.get("allDay"):
        return start, end

    def utc_midnight(ms: int) -> int:
        day = dt.datetime.fromtimestamp(ms / 1000).date()
        return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)

    return utc_midnight(start), utc_midnight(end)


def _to_outlook(ms: int, all_day: bool) -> int:
    """A time from the page or a tool as Outlook takes it: an all-day date
    (midnight UTC) becomes local midnight of that date."""
    if not all_day:
        return int(ms)
    day = dt.datetime.fromtimestamp(int(ms) / 1000, dt.UTC).date()
    return int(dt.datetime(day.year, day.month, day.day).timestamp() * 1000)


def _fill(row: CalendarEvent, event: dict[str, Any]) -> None:
    start, end = _to_table(event)
    row.title = event["title"]
    row.location = event["location"]
    row.description = event["description"]
    row.start_at, row.end_at = start, end
    row.all_day = bool(event["allDay"])
    row.recurrence_at = start if event["occurrence"] else None
    row.rrule = None
    row.status = "cancelled" if event["cancelled"] else "confirmed"
    row.organizer_json = CalendarEvent.dumps(event["organizer"]) if event.get("organizer") else None
    row.attendees_json = CalendarEvent.dumps(event["attendees"]) if event.get("attendees") else None
    row.href = event["entryId"]
    row.etag = str(event.get("modifiedMs") or "")
    row.pending = None
    row.updated_at = now_ms()


def _day(row: CalendarEvent) -> str:
    return dt.datetime.fromtimestamp(row.start_at / 1000, dt.UTC if row.all_day else None).date().isoformat()


def sync(db: Session, source: CalendarSource, start: int | None = None, end: int | None = None) -> Any:
    """Copy the events of [start, end) (default: the whole window) from
    Outlook. Rows in that span that Outlook no longer has are dropped; a
    meeting note stays with an occurrence that moved on the same day."""
    from src.calendarsync import Report

    if start is None or end is None:
        start, end = window()
    report = Report()
    try:
        events = outlookcalendar.events(_bridge(), source.server or "", source.url or "", start, end)
    except outlookbridge.OutlookError as exc:
        source.last_error = exc.message
        source.fail_count = int(source.fail_count or 0) + 1
        db.commit()
        raise
    held = {row.uid: row for row in db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source.id))
            if row.start_at < end and (row.end_at or row.start_at) > start}
    seen: set[str] = set()
    for event in events:
        uid = event["id"]
        seen.add(uid)
        row = held.get(uid)
        if row is None:
            row = CalendarEvent(id=new_id(), source_id=source.id, uid=uid, created_at=now_ms())
            db.add(row)
            report.added += 1
        elif row.etag != str(event.get("modifiedMs") or "") or row.start_at != _to_table(event)[0]:
            report.updated += 1
        _fill(row, event)
    gone = [row for uid, row in held.items() if uid not in seen]
    # A moved occurrence comes back under a new id: keep its meeting note.
    fresh = {(r.href, _day(r)): r for r in db.new if isinstance(r, CalendarEvent) and r.source_id == source.id}
    for row in gone:
        if row.notes_json:
            heir = fresh.get((row.href, _day(row)))
            if heir is not None and not heir.notes_json:
                notes = row.notes
                heir.notes_json = CalendarEvent.dumps({str(heir.recurrence_at if heir.recurrence_at is not None else 0): v
                                                       for v in notes.values()})
        db.delete(row)
        report.removed += 1
    source.last_sync_at = now_ms()
    source.last_error = None
    source.fail_count = 0
    db.commit()
    return report


def _resync_around(db: Session, source: CalendarSource, *times: int | None) -> None:
    """Copy again the days a change touched."""
    known = [int(t) for t in times if t is not None]
    if not known:
        sync(db, source)
        return
    sync(db, source, min(known) - 2 * DAY_MS, max(known) + 2 * DAY_MS)


# ─────────────────────────────── Changes ───────────────────────────────


def _changes(payload: dict[str, Any], start: int | None, end: int | None, all_day: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("title", "location", "description"):
        if key in payload:
            out[key] = payload.get(key) or ""
    moved, resized, toggled = (payload.get(k) is not None for k in ("startAt", "endAt", "allDay"))
    if moved or resized or toggled:
        out["allDay"] = all_day
        if (moved or toggled) and start is not None:
            out["startMs"] = _to_outlook(start, all_day)
        if (resized or toggled) and end is not None:
            out["endMs"] = _to_outlook(end, all_day)
    if "attendees" in payload:
        out["attendees"] = [p["address"] for p in payload.get("attendees") or [] if p.get("address")]
    return out


def create(db: Session, source: CalendarSource, payload: dict[str, Any], start: int, end: int | None, all_day: bool) -> CalendarEvent:
    if payload.get("rrule"):
        raise BadRequest("Set up repeating events in Outlook. They show here once Outlook has them.")
    end = end if end is not None else start + (DAY_MS if all_day else 3_600_000)
    data = _changes({**payload, "startAt": start}, start, end, all_day)
    data.setdefault("title", "Untitled")
    made = outlookcalendar.add_event(_bridge(), source.server or "", source.url or "", data)
    _resync_around(db, source, start, end)
    row = db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source.id, CalendarEvent.uid == made["id"])).first()
    if row is None:
        raise BadRequest("Outlook made the event, but it did not show up yet. Refresh the calendar.")
    return row


def update(db: Session, source: CalendarSource, row: CalendarEvent, payload: dict[str, Any], *, scope: str,
           start: int | None, end: int | None, all_day: bool) -> CalendarEvent | None:
    """Change one occurrence (`scope` "occurrence") or the event or series.
    Returns the row as copied again, when it can be found."""
    if payload.get("rrule"):
        raise BadRequest("Change how an event repeats in Outlook.")
    if str(payload.get("sourceId") or source.id) != source.id:
        raise BadRequest("Move events between Outlook calendars in Outlook.")
    # The page sends every field; only what differs from the copy is a change.
    payload = dict(payload)
    for key, now in (("startAt", row.start_at), ("endAt", row.end_at), ("allDay", bool(row.all_day))):
        if key in payload and payload[key] is not None and (bool(payload[key]) if key == "allDay" else int(payload[key])) == now:
            payload.pop(key)
    start = start if payload.get("startAt") is not None or payload.get("allDay") is not None else row.start_at
    end = end if payload.get("endAt") is not None or payload.get("allDay") is not None else row.end_at
    for key in ("title", "location", "description"):
        if key in payload and (payload[key] or "") == (getattr(row, key) or ""):
            payload.pop(key)
    one = row.recurrence_at is not None and scope == "occurrence"
    if row.recurrence_at is not None and not one and any(payload.get(k) is not None for k in ("startAt", "endAt", "allDay")):
        raise BadRequest("Change the times of one occurrence here, or of the whole series in Outlook.")
    occurrence_ms = _to_outlook(row.recurrence_at, bool(row.all_day)) if one else None
    changed = outlookcalendar.edit_event(_bridge(), source.server or "", row.href or "",
                                         _changes(payload, start, end, all_day), occurrence_ms=occurrence_ms)
    before = row.start_at
    if row.recurrence_at is not None and not one:
        sync(db, source)  # the whole series changed
    else:
        _resync_around(db, source, before, start, end)
    return db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source.id, CalendarEvent.uid == changed["id"])).first()


def delete(db: Session, source: CalendarSource, row: CalendarEvent, *, scope: str) -> dict[str, Any]:
    one = row.recurrence_at is not None and scope in ("occurrence", "this")
    occurrence_ms = _to_outlook(row.recurrence_at, bool(row.all_day)) if one else None
    result = outlookcalendar.delete_event(_bridge(), source.server or "", row.href or "", occurrence_ms=occurrence_ms)
    if row.recurrence_at is not None and not one:
        sync(db, source)
    else:
        _resync_around(db, source, row.start_at, row.end_at)
    return {"cancelled": result["cancelled"], "skipped": one}
