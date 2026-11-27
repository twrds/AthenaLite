"""Calendar: calendars, the agenda, events and meeting notes.

Handlers are plain `def`: adding a calendar, a refresh and a change to a
CalDAV event are blocking round trips, so FastAPI runs them in its thread
pool and the event loop stays free (the same rule as the mail routes).

Passwords are write-only: no answer ever carries one, and a calendar link
(which can hold a secret token) comes back as its host only.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.database import get_db
from core.exceptions import BadRequest
from src import calendarservice, calendarwork

router = APIRouter(prefix="/calendar", tags=["calendar"])


def _calendars(db: Session) -> list[dict[str, Any]]:
    return [s.to_dict() for s in calendarservice.sources(db)]


def _int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise BadRequest("That time was not understood.") from exc


@router.get("/calendars")
def list_calendars(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"calendars": _calendars(db)}


@router.get("/outlook")
def outlook_calendars(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Calendars in classic Outlook on this PC, each marked when already added."""
    from src import outlookcalsync

    found = outlookcalsync.status()
    added = {s.url for s in calendarservice.sources(db) if s.kind == "outlook"}
    for calendar in found["calendars"]:
        calendar["added"] = calendar["id"] in added
    return found


@router.post("/calendars")
def add_calendar(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """`{"kind": "local", "name"}`, or `{"address", "username"?, "password"?, "name"?}`.
    Answers `needsLogin` when the address wants a user name and password."""
    result = calendarservice.add(db, payload)
    if result["calendars"]:
        calendarwork.poke()
    return {**result, "all": _calendars(db)}


@router.patch("/calendars/{source_id}")
def edit_calendar(source_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    source = calendarservice.update_source(db, source_id, payload)
    return {"calendar": source.to_dict()}


@router.delete("/calendars/{source_id}")
def remove_calendar(source_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    removed = calendarservice.remove_source(db, source_id)
    return {"ok": True, "events": removed}


@router.post("/calendars/{source_id}/refresh")
def refresh_calendar(source_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    report = calendarservice.refresh(db, source_id)
    source = calendarservice.source_or_404(db, source_id)
    return {"ok": True, **report.to_dict(), "calendar": source.to_dict()}


@router.get("/agenda")
def agenda(start: int = 0, end: int = 0, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Every occurrence between two instants (UTC ms). Defaults to this week."""
    if not start or not end:
        now = dt.datetime.now(dt.UTC)
        start = int((now - dt.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        end = start + 7 * calendarservice.DAY_MS
    return {"events": calendarservice.agenda(db, start, end), "calendars": _calendars(db), "start": start, "end": end}


@router.get("/events/{event_id}")
def get_event(event_id: str, occurrenceAt: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:  # noqa: N803
    return {"event": calendarservice.event_entry(db, event_id, _int(occurrenceAt))}


@router.post("/events")
def create_event(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"event": calendarservice.create_event(db, payload)}


@router.patch("/events/{event_id}")
def update_event(event_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"event": calendarservice.update_event(db, event_id, payload)}


@router.delete("/events/{event_id}")
def delete_event(event_id: str, occurrenceAt: str = "", scope: str = "series", db: Session = Depends(get_db)) -> dict[str, Any]:  # noqa: N803
    return calendarservice.delete_event(db, event_id, occurrence_at=_int(occurrenceAt), scope=scope)


@router.post("/events/{event_id}/note")
def meeting_note(event_id: str, payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    return calendarservice.meeting_note(db, event_id, _int(payload.get("occurrenceAt")))
