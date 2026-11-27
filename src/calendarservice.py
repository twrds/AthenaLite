"""Calendar: what the routes and the chat tools share.

Calendars ("sources") of four kinds: on this computer (`local`), a
calendar link (`ics`, read only, read again in the background), CalDAV
(`caldav`, two-way with an app password) and Outlook on this PC (`outlook`,
two-way through classic Outlook; see `src/outlookcalsync.py`). The agenda expands repeating
events for the window asked for. Changes to a CalDAV event are written back
at once (`src/calendarsync.py`); when the server cannot be reached the
change waits and the next pass sends it.

Repeating events: "this event" changes one occurrence (a second row with
`recurrence_at`, or an EXDATE for a delete); "all events" changes the series.

Meeting notes are markdown files in the Vault, `Meetings/<date> <title>.md`,
remembered on the event so a second click opens the same note.

Synchronous on purpose: routes run in FastAPI's thread pool and chat tools
call in through `asyncio.to_thread`, because a CalDAV write is a blocking
round trip.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from core import config
from core.database import CalendarEvent, CalendarSource, get_pref, new_id, now_ms
from core.exceptions import AthenaError, BadRequest, NotFound
from src import caldav, calendarsync, ical, recurrence

DAY_MS = 86_400_000
DEFAULT_MINUTES = 60
MAX_WINDOW_DAYS = 400
MAX_ATTENDEES = 100
KINDS = ("local", "ics", "caldav", "outlook")
REPEATS = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
_ADDRESS = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


# Calendars.


def sources(db: Session) -> list[CalendarSource]:
    rows = list(db.scalars(select(CalendarSource)))
    return sorted(rows, key=lambda s: (s.position if s.position is not None else 1_000_000, s.created_at or 0))


def has_calendar(db: Session) -> bool:
    return (db.scalar(select(func.count()).select_from(CalendarSource)) or 0) > 0


def source_or_404(db: Session, source_id: str) -> CalendarSource:
    row = db.get(CalendarSource, source_id or "")
    if row is None:
        raise NotFound("There is no such calendar.")
    return row


def _next_position(db: Session) -> int:
    return int(db.scalar(select(func.max(CalendarSource.position))) or 0) + 1


def add_local(db: Session, name: str = "") -> CalendarSource:
    source = CalendarSource(id=new_id(), name=(name or "").strip()[:120] or "My calendar", kind="local", enabled=True,
                            read_only=False, position=_next_position(db))
    db.add(source)
    db.commit()
    return source


def _known(db: Session, url: str) -> CalendarSource | None:
    wanted = url.rstrip("/")
    return next((s for s in sources(db) if (s.url or "").rstrip("/") == wanted), None)


def add(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Add a calendar. `kind` "local" keeps one on this computer. Otherwise the
    address is tried as a calendar link first; when it wants a login (or is
    not a calendar file) the answer says `needsLogin` until a user name and
    password come with it, and then the address is searched for CalDAV
    calendars. Every calendar found is added."""
    kind = str(payload.get("kind") or "").strip().lower()
    if kind == "local":
        return {"calendars": [add_local(db, str(payload.get("name") or "")).to_dict()], "needsLogin": False}
    if kind == "outlook":
        from src import outlookcalsync

        source = outlookcalsync.add(db, str(payload.get("storeId") or ""), str(payload.get("folderId") or ""), _next_position(db))
        return {"calendars": [source.to_dict()], "needsLogin": False}
    address = str(payload.get("address") or payload.get("url") or "").strip()
    url = caldav.normalise(address)
    username = str(payload.get("username") or "").strip()[:255]
    password = str(payload.get("password") or "")
    name = str(payload.get("name") or "").strip()[:120]
    guard = calendarsync.guard_for(db)
    if not username:
        link = calendarsync.run(caldav.probe_link(url, guard))
        if link is None:
            return {"calendars": [], "needsLogin": True}
        if _known(db, url):
            raise BadRequest("That calendar is already added.")
        source = CalendarSource(id=new_id(), kind="ics", url=url, read_only=True, enabled=True, position=_next_position(db),
                                name=name or ical.calendar_name(link.text) or (urlsplit(url).hostname or "Calendar"))
        db.add(source)
        calendarsync.merge(db, source, [caldav.Item(href="", etag="", events=ical.parse_events(link.text))])
        source.http_etag = link.etag or None
        source.http_modified = link.modified or None
        source.last_sync_at = now_ms()
        db.commit()
        return {"calendars": [source.to_dict()], "needsLogin": False}
    if not password:
        raise BadRequest("Type the app password too.")
    login = caldav.Login(username, password)
    try:
        found = calendarsync.run(caldav.discover(url, login, guard))
    except caldav.LoginNeeded:
        raise
    except caldav.CalendarError:
        found = caldav.Discovery()  # not CalDAV; tried as a link below
    added: list[CalendarSource] = []
    for cal in found.calendars:
        if _known(db, cal.url):
            continue
        source = CalendarSource(id=new_id(), kind="caldav", url=cal.url, server=url, username=username, password=password,
                                account_email=found.email or (username if "@" in username else None), read_only=cal.read_only,
                                enabled=True, position=_next_position(db), name=(name if len(found.calendars) == 1 and name else cal.name))
        db.add(source)
        added.append(source)
    if not found.calendars:
        # Not CalDAV: maybe a calendar link behind a login.
        try:
            link = calendarsync.run(caldav.fetch_link(url, guard, login=login))
        except caldav.LoginNeeded:
            raise
        except AthenaError as exc:
            raise BadRequest("No calendars were found at that address.") from exc
        if _known(db, url):
            raise BadRequest("That calendar is already added.")
        source = CalendarSource(id=new_id(), kind="ics", url=url, username=username, password=password, read_only=True,
                                enabled=True, position=_next_position(db), name=name or ical.calendar_name(link.text) or "Calendar")
        db.add(source)
        calendarsync.merge(db, source, [caldav.Item(href="", etag="", events=ical.parse_events(link.text))])
        source.http_etag = link.etag or None
        source.last_sync_at = now_ms()
        db.commit()
        return {"calendars": [source.to_dict()], "needsLogin": False}
    if not added:
        raise BadRequest("Those calendars are already added.")
    db.commit()
    for source in added:
        try:
            calendarsync.sync(db, source)
        except AthenaError:
            pass  # the reason is on the calendar; the worker tries again
    return {"calendars": [s.to_dict() for s in added], "needsLogin": False}


def update_source(db: Session, source_id: str, payload: dict[str, Any]) -> CalendarSource:
    """Rename, show or hide, or change the link or the sign-in."""
    source = source_or_404(db, source_id)
    if "name" in payload:
        cleaned = str(payload.get("name") or "").strip()[:120]
        if not cleaned:
            raise BadRequest("A calendar needs a name.")
        source.name = cleaned
    if "enabled" in payload:
        source.enabled = bool(payload.get("enabled"))
    changed_login = False
    if source.kind in ("ics", "caldav"):
        if source.kind == "ics" and str(payload.get("address") or "").strip():
            source.url = caldav.normalise(str(payload["address"]))
            source.http_etag = None
            source.http_modified = None
            changed_login = True
        if "username" in payload:
            source.username = str(payload.get("username") or "").strip()[:255] or None
            changed_login = True
        if str(payload.get("password") or ""):
            source.password = str(payload["password"])
            changed_login = True
    source.updated_at = now_ms()
    db.commit()
    if changed_login:
        source.fail_count = 0
        db.commit()
        try:
            calendarsync.sync(db, source)
        except AthenaError:
            pass
    return source


def remove_source(db: Session, source_id: str) -> int:
    """The calendar and its copy of the events. Nothing changes on a server."""
    source = source_or_404(db, source_id)
    rows = list(db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == source.id)))
    for row in rows:
        db.delete(row)
    db.delete(source)
    db.commit()
    return len(rows)


def refresh(db: Session, source_id: str) -> calendarsync.Report:
    source = source_or_404(db, source_id)
    source.fail_count = 0
    return calendarsync.sync(db, source)


def default_calendar(db: Session) -> CalendarSource:
    """Where a new event goes when no calendar is named: the first shown
    calendar that can be changed, made on this computer when there is none."""
    for source in sources(db):
        if source.enabled is not False and source.writable:
            return source
    for source in sources(db):
        if source.writable:
            return source
    return add_local(db)


def find_calendar(db: Session, wanted: str) -> CalendarSource:
    """A calendar by id or by name (any case)."""
    text = (wanted or "").strip()
    if not text:
        return default_calendar(db)
    row = db.get(CalendarSource, text)
    if row is not None:
        return row
    for source in sources(db):
        if (source.name or "").strip().lower() == text.lower():
            return source
    names = ", ".join(s.name for s in sources(db)) or "none yet"
    raise NotFound(f"There is no calendar called {text}. The calendars are: {names}.")


# Events: reading.


def _length(row: CalendarEvent) -> int:
    length = (row.end_at or 0) - row.start_at
    if length <= 0:
        length = DAY_MS if row.all_day else DEFAULT_MINUTES * 60_000
    return length


def _mine(row: CalendarEvent, source: CalendarSource) -> bool:
    """Whether this account organises the event (or nobody does). A meeting
    someone else sent is theirs to change."""
    organizer = row.organizer
    if not organizer or not organizer.get("address") or source.kind == "local":
        return True
    own = {(source.account_email or "").lower(), (source.username or "").lower()} - {""}
    return organizer["address"].lower() in own


def _note_key(row: CalendarEvent, occurrence_at: int | None) -> str:
    if row.recurrence_at is not None:
        return str(row.recurrence_at)
    return str(occurrence_at) if row.rrule and occurrence_at is not None else "0"


def _note_of(row: CalendarEvent, master: CalendarEvent | None, occurrence_at: int | None) -> str | None:
    key = _note_key(row, occurrence_at)
    return row.notes.get(key) or (master.notes.get(key) if master is not None else None)


def entry(row: CalendarEvent, source: CalendarSource, start: int, *, master: CalendarEvent | None = None) -> dict[str, Any]:
    """One occurrence as the page and the tools see it."""
    length = _length(row)
    series = master if master is not None else row
    repeats = bool(series.rrule) or row.recurrence_at is not None
    occurrence_at = row.recurrence_at if row.recurrence_at is not None else (start if row.rrule else None)
    rule = series.rrule or ""
    return {
        "id": row.id,
        "key": f"{row.id}:{start}",
        "occurrenceAt": occurrence_at,
        "startAt": start,
        "endAt": start + length,
        "allDay": bool(row.all_day),
        "title": row.title or "(no title)",
        "location": row.location or "",
        "description": row.description or "",
        "url": row.url or "",
        "sourceId": source.id,
        "calendar": source.name or "",
        "kind": source.kind or "local",
        "readOnly": not source.writable,
        "mine": _mine(row, source),
        "repeats": repeats,
        "rrule": rule,
        "repeatText": recurrence.describe(rule) if rule else "",
        "status": row.status or "confirmed",
        "organizer": row.organizer,
        "attendees": row.attendees,
        "pending": row.pending or None,
        "note": _note_of(row, master, occurrence_at),
        "tz": series.tzid or "",
    }


def _expand(rows: list[CalendarEvent], by_source: dict[str, CalendarSource], window_start: int, window_end: int) -> list[dict[str, Any]]:
    masters: dict[tuple[str, str], CalendarEvent] = {}
    changed: dict[tuple[str, str], list[CalendarEvent]] = {}
    for row in rows:
        key = (row.source_id, row.uid)
        if row.recurrence_at is None:
            masters.setdefault(key, row)
        else:
            changed.setdefault(key, []).append(row)
    out: list[dict[str, Any]] = []
    for row in rows:
        source = by_source.get(row.source_id)
        if source is None or (row.status or "") == "cancelled":
            continue
        length = _length(row)
        key = (row.source_id, row.uid)
        if row.recurrence_at is not None:
            if row.start_at < window_end and row.start_at + length > window_start:
                out.append(entry(row, source, row.start_at, master=masters.get(key)))
            continue
        if row.rrule:
            skip = [r.recurrence_at for r in changed.get(key, []) if r.recurrence_at is not None]
            starts = recurrence.occurrences(row.start_at, row.rrule, window_start=window_start - length + 1, window_end=window_end,
                                            exdates=row.exdates + skip, tz=row.tzid or "", all_day=bool(row.all_day))
            out.extend(entry(row, source, start) for start in starts if start + length > window_start)
            continue
        if row.start_at < window_end and row.start_at + length > window_start:
            out.append(entry(row, source, row.start_at))
    out.sort(key=lambda e: (e["startAt"], not e["allDay"], e["title"].lower()))
    return out


def _live_rows(db: Session, source_ids: list[str]) -> list[CalendarEvent]:
    if not source_ids:
        return []
    return list(db.scalars(select(CalendarEvent).where(
        CalendarEvent.source_id.in_(source_ids), or_(CalendarEvent.pending.is_(None), CalendarEvent.pending != "delete"))))


def agenda(db: Session, window_start: int, window_end: int, *, source_ids: list[str] | None = None,
           include_hidden: bool = False) -> list[dict[str, Any]]:
    """Every occurrence in [window_start, window_end), in order."""
    if window_end <= window_start:
        raise BadRequest("That window ends before it starts.")
    if window_end - window_start > (MAX_WINDOW_DAYS + 1) * DAY_MS:
        raise BadRequest(f"Ask for at most {MAX_WINDOW_DAYS} days at a time.")
    by_source = {s.id: s for s in sources(db) if include_hidden or s.enabled is not False}
    if source_ids is not None:
        by_source = {k: v for k, v in by_source.items() if k in source_ids}
    return _expand(_live_rows(db, list(by_source)), by_source, window_start, window_end)


def event_or_404(db: Session, event_id: str) -> CalendarEvent:
    row = db.get(CalendarEvent, str(event_id or ""))
    if row is None or row.pending == "delete":
        raise NotFound("That event is not in the calendar any more.")
    return row


def _master(db: Session, row: CalendarEvent) -> CalendarEvent | None:
    if row.recurrence_at is None:
        return row
    return db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == row.source_id, CalendarEvent.uid == row.uid,
                                                  CalendarEvent.recurrence_at.is_(None))).first()


def event_entry(db: Session, event_id: str, occurrence_at: int | None = None) -> dict[str, Any]:
    """One event as an agenda entry: the occurrence asked for, else the next
    one from now (or the last one), else its first."""
    row = event_or_404(db, event_id)
    source = source_or_404(db, row.source_id)
    master = _master(db, row) if row.recurrence_at is not None else None
    if row.rrule and row.recurrence_at is None:
        start = occurrence_at
        if start is None:
            now = now_ms()
            later = recurrence.occurrences(row.start_at, row.rrule, window_start=now - _length(row), window_end=now + 400 * DAY_MS,
                                           exdates=row.exdates, tz=row.tzid or "", all_day=bool(row.all_day))
            start = later[0] if later else row.start_at
        return entry(row, source, int(start))
    return entry(row, source, row.start_at, master=master)


def search(db: Session, query: str, *, limit: int = 20, now: int | None = None) -> list[dict[str, Any]]:
    """Events whose title, place or notes hold every word, each at its next
    occurrence (or its last one when it is over)."""
    words = [w for w in re.split(r"\s+", (query or "").strip()) if w][:8]
    if not words:
        raise BadRequest("Say what to look for.")
    by_source = {s.id: s for s in sources(db)}
    statement = select(CalendarEvent).where(CalendarEvent.source_id.in_(list(by_source)),
                                            or_(CalendarEvent.pending.is_(None), CalendarEvent.pending != "delete"))
    for word in words:
        like = f"%{word}%"
        statement = statement.where(or_(CalendarEvent.title.ilike(like), CalendarEvent.location.ilike(like),
                                        CalendarEvent.description.ilike(like)))
    rows = list(db.scalars(statement.limit(200)))
    moment = now if now is not None else now_ms()
    out: list[dict[str, Any]] = []
    for row in rows:
        source = by_source[row.source_id]
        if row.rrule and row.recurrence_at is None:
            starts = recurrence.occurrences(row.start_at, row.rrule, window_start=moment - 365 * DAY_MS, window_end=moment + 400 * DAY_MS,
                                            exdates=row.exdates, tz=row.tzid or "", all_day=bool(row.all_day))
            upcoming = [s for s in starts if s + _length(row) > moment]
            start = upcoming[0] if upcoming else (starts[-1] if starts else row.start_at)
            out.append(entry(row, source, start))
        else:
            out.append(entry(row, source, row.start_at, master=_master(db, row) if row.recurrence_at is not None else None))
    upcoming = sorted((e for e in out if e["endAt"] > moment), key=lambda e: e["startAt"])
    past = sorted((e for e in out if e["endAt"] <= moment), key=lambda e: -e["startAt"])
    return (upcoming + past)[:limit]


# Events: writing.


def _person(value: Any) -> dict[str, str] | None:
    if isinstance(value, dict):
        name = str(value.get("name") or "").strip()[:255]
        address = str(value.get("address") or value.get("email") or "").strip()[:255]
    else:
        text = str(value or "").strip()
        match = re.match(r"^(.*?)<([^<>]+)>\s*$", text)
        name, address = (match.group(1).strip().strip('"'), match.group(2).strip()) if match else ("", text)
    if address.lower().startswith("mailto:"):
        address = address[7:]
    if not address:
        return None
    if not _ADDRESS.match(address):
        raise BadRequest(f"{address} is not an email address.")
    return {"name": name if name.lower() != address.lower() else "", "address": address}


def clean_attendees(values: Any, before: list[dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """People as {name, address, kind, response}. Someone already invited
    keeps their answer."""
    if values is None:
        return list(before or [])
    if isinstance(values, str):
        values = [v for v in re.split(r"[,;\n]", values) if v.strip()]
    known = {str(p.get("address") or "").lower(): p for p in before or []}
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for value in values if isinstance(values, list) else []:
        person = _person(value)
        if person is None or person["address"].lower() in seen:
            continue
        seen.add(person["address"].lower())
        old = known.get(person["address"].lower(), {})
        out.append({"name": person["name"] or str(old.get("name") or ""), "address": person["address"],
                    "kind": str((value.get("kind") if isinstance(value, dict) else "") or old.get("kind") or "required"),
                    "response": str(old.get("response") or "none")})
        if len(out) >= MAX_ATTENDEES:
            break
    return out


def clean_rrule(value: Any) -> str:
    text = str(value or "").strip().upper().removeprefix("RRULE:")
    if not text:
        return ""
    if len(text) > 300 or recurrence.parse_rrule(text).get("FREQ") not in REPEATS:
        raise BadRequest("That repeat is not understood.")
    return text


def _clean_link(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if not text.lower().startswith(("http://", "https://")):
        raise BadRequest("A link starts with http:// or https://.")
    return text[:2000]


def _times(payload: dict[str, Any], before: CalendarEvent | None = None) -> tuple[int, int | None, bool]:
    all_day = bool(payload.get("allDay")) if "allDay" in payload else bool(before.all_day if before else False)
    try:
        start = int(payload["startAt"]) if payload.get("startAt") is not None else (before.start_at if before else None)
    except (TypeError, ValueError) as exc:
        raise BadRequest("The start time was not understood.") from exc
    if start is None:
        raise BadRequest("Say when the event starts.")
    if "endAt" in payload:
        try:
            end = int(payload["endAt"]) if payload.get("endAt") is not None else None
        except (TypeError, ValueError) as exc:
            raise BadRequest("The end time was not understood.") from exc
    elif before is not None and before.end_at is not None:
        end = start + (before.end_at - before.start_at)
    else:
        end = None
    if all_day:
        # A date: midnight UTC of the day, the end the midnight after the last day.
        start -= start % DAY_MS
        end = (end - end % DAY_MS) if end is not None else None
        if end is None or end <= start:
            end = start + DAY_MS
    elif end is None:
        end = start + DEFAULT_MINUTES * 60_000
    if end < start:
        raise BadRequest("That event ends before it starts.")
    return start, end, all_day


def _require_writable(source: CalendarSource) -> None:
    if not source.writable:
        what = "a calendar link" if source.kind == "ics" else "read only on its server"
        raise BadRequest(f"{source.name} is {what}, so its events can't be changed here.")


def local_zone() -> str:
    """This computer's IANA zone name, when it can be found."""
    name = os.environ.get("TZ", "").strip().lstrip(":")
    if name and ical.zone(name) is not None:
        return name
    try:
        link = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in link:
            candidate = link.split("zoneinfo/", 1)[1]
            if ical.zone(candidate) is not None:
                return candidate
    except OSError:
        pass
    return ""


def _organizer(source: CalendarSource, attendees: list[dict[str, str]], before: dict[str, Any] | None) -> dict[str, str] | None:
    if before:
        return before
    if not attendees or source.kind != "caldav":
        return None
    address = source.account_email or (source.username if "@" in (source.username or "") else "")
    return {"name": "", "address": address} if address else None


def _fill(row: CalendarEvent, source: CalendarSource, payload: dict[str, Any], *, start: int, end: int | None, all_day: bool) -> None:
    if "title" in payload or not row.title:
        row.title = str(payload.get("title") or "").strip()[:500] or "Untitled"
    if "location" in payload:
        row.location = str(payload.get("location") or "").strip()[:500]
    if "description" in payload:
        row.description = str(payload.get("description") or "")[:20_000]
    if "url" in payload:
        row.url = _clean_link(payload.get("url"))
    row.start_at = start
    row.end_at = end
    row.all_day = all_day
    if "tz" in payload:
        name = str(payload.get("tz") or "").strip()
        row.tzid = name if name and ical.zone(name) is not None else None
    if "attendees" in payload:
        people = clean_attendees(payload.get("attendees"), row.attendees)
        row.attendees_json = CalendarEvent.dumps(people) if people else None
        row.organizer_json = CalendarEvent.dumps(_organizer(source, people, row.organizer)) if people else row.organizer_json
    if row.pending is None and source.kind == "caldav" and row.href:
        row.sequence = int(row.sequence or 0) + 1
    row.updated_at = now_ms()


def create_event(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    source = find_calendar(db, str(payload.get("sourceId") or payload.get("calendar") or ""))
    _require_writable(source)
    start, end, all_day = _times(payload)
    if source.kind == "outlook":
        from src import outlookcalsync

        people = clean_attendees(payload.get("attendees") or [])
        made = outlookcalsync.create(db, source, {**payload, "attendees": people}, start, end, all_day)
        return entry(made, source, made.start_at)
    row = CalendarEvent(id=new_id(), source_id=source.id, uid=f"{new_id()}@athena-lite", start_at=start, created_at=now_ms())
    row.rrule = clean_rrule(payload.get("rrule")) or None
    payload = {**payload, "attendees": payload.get("attendees") or []}
    if "tz" not in payload and row.rrule:
        payload["tz"] = local_zone()
    _fill(row, source, payload, start=start, end=end, all_day=all_day)
    db.add(row)
    db.flush()
    calendarsync.write_back(db, source, row)
    db.commit()
    return entry(row, source, row.start_at)


def _leave(db: Session, old: CalendarSource, rows: list[CalendarEvent]) -> None:
    """Rows leaving a calendar: off its server when it is CalDAV (best effort)."""
    href = next((r.href for r in rows if r.href), "")
    if calendarsync.can_write(old) and href:
        try:
            calendarsync.run(caldav.remove(href, calendarsync.login_of(old), calendarsync.guard_for(db)))
        except AthenaError as exc:
            old.last_error = f"The moved event is still on the server: {exc.message}"
    for row in rows:
        row.href = None
        row.etag = None
        row.pending = None
        row.sequence = None


def update_event(db: Session, event_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Change an event. On a repeating event, `scope` "occurrence" with
    `occurrenceAt` changes that one occurrence; "series" (the default)
    changes them all, moving the series by as much as the occurrence moved."""
    row = event_or_404(db, event_id)
    source = source_or_404(db, row.source_id)
    _require_writable(source)
    if not _mine(row, source) and any(k in payload for k in ("startAt", "endAt", "allDay", "title", "attendees", "rrule")):
        who = (row.organizer or {}).get("name") or (row.organizer or {}).get("address") or "someone else"
        raise BadRequest(f"{who} sent this invite, so only they can change it.")
    scope = "occurrence" if str(payload.get("scope") or "") in ("occurrence", "this") else "series"
    occurrence_at = payload.get("occurrenceAt")
    occurrence_at = int(occurrence_at) if occurrence_at not in (None, "") else None
    if source.kind == "outlook":
        from src import outlookcalsync

        if "attendees" in payload:
            payload = {**payload, "attendees": clean_attendees(payload.get("attendees"), row.attendees)}
        start, end, all_day = _times(payload, row) if any(k in payload for k in ("startAt", "endAt", "allDay")) else (None, None, bool(row.all_day))
        source_id, title = source.id, row.title
        changed = outlookcalsync.update(db, source, row, payload, scope=scope, start=start, end=end, all_day=all_day)
        if changed is None:
            raise NotFound(f"{title or 'The event'} changed in Outlook, but it is outside the days shown here.")
        return entry(changed, source_or_404(db, source_id), changed.start_at)

    target_id = str(payload.get("sourceId") or "")
    if target_id and target_id != row.source_id:
        if scope == "occurrence" or row.recurrence_at is not None:
            raise BadRequest("Only a whole event can move to another calendar.")
        target = source_or_404(db, target_id)
        _require_writable(target)
        rows = calendarsync.resource(db, row.source_id, row.uid)
        _leave(db, source, rows)
        for each in rows:
            each.source_id = target.id
        source = target

    if row.recurrence_at is None and row.rrule and scope == "occurrence":
        if occurrence_at is None:
            raise BadRequest("Say which occurrence to change.")
        override = db.scalars(select(CalendarEvent).where(CalendarEvent.source_id == row.source_id, CalendarEvent.uid == row.uid,
                                                          CalendarEvent.recurrence_at == occurrence_at)).first()
        if override is None:
            override = CalendarEvent(id=new_id(), source_id=row.source_id, uid=row.uid, recurrence_at=occurrence_at,
                                     title=row.title, description=row.description, location=row.location, url=row.url,
                                     start_at=occurrence_at, end_at=occurrence_at + _length(row), all_day=row.all_day,
                                     tzid=row.tzid, status=row.status, organizer_json=row.organizer_json,
                                     attendees_json=row.attendees_json, href=row.href, etag=row.etag, created_at=now_ms())
            db.add(override)
        start, end, all_day = _times(payload, override)
        _fill(override, source, payload, start=start, end=end, all_day=all_day)
        db.flush()
        calendarsync.write_back(db, source, override)
        db.commit()
        return entry(override, source, override.start_at, master=row)

    if row.recurrence_at is not None and scope == "series":
        master = _master(db, row)
        if master is not None:
            occurrence_at, row = row.recurrence_at, master

    shown_at: int | None = occurrence_at
    if row.rrule and occurrence_at is not None and payload.get("startAt") is not None:
        # Moving one occurrence of the series moves the whole series as far.
        start_wanted, end_wanted, all_day = _times(payload, row)
        delta = start_wanted - occurrence_at
        shown_at = start_wanted
        length = (end_wanted or start_wanted) - start_wanted
        start = row.start_at + delta
        if all_day:
            start -= start % DAY_MS
        end = start + (length if length > 0 else _length(row))
        if delta:
            # Skipped and changed occurrences name series starts, which moved too.
            row.exdates_json = CalendarEvent.dumps([x + delta for x in row.exdates])
            for other in calendarsync.resource(db, row.source_id, row.uid):
                if other.recurrence_at is not None:
                    other.recurrence_at += delta
    else:
        start, end, all_day = _times(payload, row)
    if "rrule" in payload:
        row.rrule = clean_rrule(payload.get("rrule")) or None
        if row.rrule and not row.tzid and not all_day:
            row.tzid = local_zone() or None
    _fill(row, source, payload, start=start, end=end, all_day=all_day)
    db.flush()
    calendarsync.write_back(db, source, row)
    db.commit()
    if row.rrule:
        return event_entry(db, row.id, shown_at)
    return entry(row, source, row.start_at)


def delete_event(db: Session, event_id: str, *, occurrence_at: int | None = None, scope: str = "series") -> dict[str, Any]:
    """Delete an event. On a repeating event, scope "occurrence" with
    `occurrence_at` skips that one; "series" deletes them all."""
    row = event_or_404(db, event_id)
    source = source_or_404(db, row.source_id)
    _require_writable(source)
    title = row.title or "(no title)"
    one = scope in ("occurrence", "this")
    if source.kind == "outlook":
        from src import outlookcalsync

        result = outlookcalsync.delete(db, source, row, scope=scope)
        return {"ok": True, "title": title, "skipped": result["skipped"], "cancelled": result["cancelled"]}
    if one and row.recurrence_at is not None:
        master = _master(db, row)
        if master is not None:
            master.exdates_json = CalendarEvent.dumps(sorted({*master.exdates, row.recurrence_at}))
            master.updated_at = now_ms()
            db.delete(row)
            db.flush()
            calendarsync.write_back(db, source, master)
            db.commit()
            return {"ok": True, "title": title, "skipped": True}
    if one and row.rrule and occurrence_at is not None:
        row.exdates_json = CalendarEvent.dumps(sorted({*row.exdates, int(occurrence_at)}))
        row.updated_at = now_ms()
        for other in calendarsync.resource(db, row.source_id, row.uid):
            if other.recurrence_at == int(occurrence_at):
                db.delete(other)
        db.flush()
        calendarsync.write_back(db, source, row)
        db.commit()
        return {"ok": True, "title": title, "skipped": True}
    calendarsync.remove_remote(db, source, calendarsync.resource(db, row.source_id, row.uid))
    db.commit()
    return {"ok": True, "title": title, "skipped": False}


# Meeting notes.


def _vault(db: Session) -> Path:
    raw = get_pref(db, "vaultPath")
    if not raw or not Path(raw).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    return Path(raw)


def _clock(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%H:%M")


def _date(ms: int, all_day: bool) -> str:
    moment = dt.datetime.fromtimestamp(ms / 1000, dt.UTC) if all_day else dt.datetime.fromtimestamp(ms / 1000)
    return moment.strftime("%Y-%m-%d")


def note_link(row_id: str, occurrence_at: int | None) -> str:
    tail = f"/{occurrence_at}" if occurrence_at is not None else ""
    return f"http://{config.HOST}:{config.settings.port}/#/calendar/event/{row_id}{tail}"


def meeting_note(db: Session, event_id: str, occurrence_at: int | None = None) -> dict[str, Any]:
    """The meeting note for this event (or occurrence): the one made before
    when it is still there, else a new `Meetings/<date> <title>.md`."""
    from src import vault, vaultservice

    row = event_or_404(db, event_id)
    source = source_or_404(db, row.source_id)
    root = _vault(db)
    item = event_entry(db, row.id, occurrence_at)
    key = _note_key(row, item["occurrenceAt"])
    held = row.notes.get(key)
    if held:
        try:
            if vault.safe_path(root, held).is_file():
                return {"path": held, "created": False}
        except AthenaError:
            pass
    folder = vault.safe_path(root, "Meetings")
    if not folder.is_dir():
        folder.mkdir(parents=True, exist_ok=True)
    date = _date(item["startAt"], item["allDay"])
    rel = vault.create_note(root, "Meetings", f"{date} {item['title']}")
    people = [p.get("name") or p.get("address") for p in item["attendees"] if p.get("name") or p.get("address")]
    meta: dict[str, Any] = {"date": date, "start": "" if item["allDay"] else _clock(item["startAt"]),
                            "end": "" if item["allDay"] else _clock(item["endAt"]), "attendees": people, "calendar": source.name or ""}
    when = f"{date}" if item["allDay"] else f"{date} {_clock(item['startAt'])}"
    lines = [f"# {item['title']}", "", f"Event: [{item['title']}, {when}]({note_link(row.id, item['occurrenceAt'])})", ""]
    if item["location"]:
        lines += [f"Where: {item['location']}", ""]
    lines += ["## Notes", "", ""]
    vault.write(root, rel, vault.dump_frontmatter(meta) + "\n" + "\n".join(lines))
    notes = row.notes
    notes[key] = rel
    row.notes_json = CalendarEvent.dumps(notes)
    db.commit()
    try:
        vaultservice.touch(rel)
    except Exception:  # noqa: BLE001  the index catches up on its own
        pass
    return {"path": rel, "created": True}


# Words for the chat and the OK card.


def when_text(start: int, end: int | None, all_day: bool) -> str:
    """"Fri, Nov 27, 15:00 to 16:00", or "Fri, Nov 27, all day", in this computer's time."""
    if all_day:
        first = dt.datetime.fromtimestamp(start / 1000, dt.UTC)
        text = f"{first:%a}, {first:%b} {first.day}, {first.year}"
        if end and end - start > DAY_MS:
            last = dt.datetime.fromtimestamp((end - DAY_MS) / 1000, dt.UTC)
            text += f" to {last:%a}, {last:%b} {last.day}"
        return text + ", all day"
    first = dt.datetime.fromtimestamp(start / 1000)
    text = f"{first:%a}, {first:%b} {first.day}, {first.year}, {first:%H:%M}"
    if end:
        last = dt.datetime.fromtimestamp(end / 1000)
        text += f" to {last:%H:%M}" if last.date() == first.date() else f" to {last:%a}, {last:%b} {last.day}, {last:%H:%M}"
    return text


def people_text(people: list[dict[str, Any]]) -> str:
    return ", ".join((f"{p['name']} <{p['address']}>" if p.get("name") else p.get("address") or "") for p in people if p.get("address"))


def line(item: dict[str, Any]) -> str:
    """One event for the model: when, what, its id, its calendar."""
    parts = [f"- {when_text(item['startAt'], item['endAt'], item['allDay'])}", item["title"], f"id {item['id']}"]
    if item.get("occurrenceAt") is not None:
        parts.append(f"occurrence_at {item['occurrenceAt']}")
    parts.append(f"calendar {item['calendar']}{' (read only)' if item['readOnly'] else ''}")
    if item.get("repeatText"):
        parts.append(item["repeatText"].lower())
    if item.get("location"):
        parts.append(f"at {item['location'][:80]}")
    if item.get("attendees"):
        parts.append(f"with {people_text(item['attendees'])[:300]}")
    if not item.get("mine", True):
        parts.append("an invite from someone else")
    return " | ".join(parts)


def parse_when(text: str) -> tuple[int, bool]:
    """"2026-11-27" (a whole day) or "2026-11-27 15:00" (this computer's
    time, or with an offset) to (ms, all day)."""
    raw = str(text or "").strip()
    if not raw:
        raise BadRequest("Say when.")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        day = dt.datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=dt.UTC)
        return int(day.timestamp() * 1000), True
    try:
        moment = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BadRequest(f"Could not read the time '{raw}'. Use YYYY-MM-DD HH:MM.") from exc
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return int(moment.timestamp() * 1000), False
