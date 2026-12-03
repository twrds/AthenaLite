"""iCalendar (RFC 5545), by hand, for the part a calendar needs.

No `icalendar` package and no `caldav` package: VEVENT in and VEVENT out is
a few hundred lines, and the `caldav` package (AGPL) opens its own HTTP
connections, around the network guard. So this file, and `src/caldav.py`
on top of the guarded `src/reader.request()`.

Read: line unfolding, parameters (quoted values may hold `;` and `:`), the
text escapes, DATE and DATE-TIME, UTC, named zones through `zoneinfo`
(Windows zone names as Outlook and Exchange write them are mapped to their
IANA names), DURATION, RRULE, EXDATE, RECURRENCE-ID, ORGANIZER, ATTENDEE,
URL and SEQUENCE. VTODO, VJOURNAL, VALARM and VTIMEZONE are skipped.

Written: CRLF lines folded at 75 octets. Times go out in UTC, except a
repeating event with a known zone, which keeps `TZID=` so other calendars
expand it on the same wall-clock time across daylight saving changes.

**An all-day event is a date, not an instant.** It is stored as midnight
UTC of that date and shown with UTC getters everywhere.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

_FOLD = re.compile(r"\r?\n[ \t]")
_NAME = re.compile(r"^([A-Za-z0-9-]+)((?:;[^:]*)?):(.*)$", re.DOTALL)
_UTC = dt.UTC

PRODID = "-//Project Athena//Calendar//EN"

#: Windows zone names (as Outlook and Exchange write TZID) to IANA names.
#: The common ones; an unknown name falls back to UTC.
WINDOWS_ZONES = {
    "utc": "UTC", "coordinated universal time": "UTC", "gmt standard time": "Europe/London",
    "greenwich standard time": "Atlantic/Reykjavik", "w. europe standard time": "Europe/Berlin",
    "central europe standard time": "Europe/Budapest", "romance standard time": "Europe/Paris",
    "central european standard time": "Europe/Warsaw", "e. europe standard time": "Europe/Chisinau",
    "fle standard time": "Europe/Kiev", "gtb standard time": "Europe/Bucharest", "russian standard time": "Europe/Moscow",
    "turkey standard time": "Europe/Istanbul", "israel standard time": "Asia/Jerusalem",
    "south africa standard time": "Africa/Johannesburg", "egypt standard time": "Africa/Cairo",
    "arabian standard time": "Asia/Dubai", "arab standard time": "Asia/Riyadh", "iran standard time": "Asia/Tehran",
    "pakistan standard time": "Asia/Karachi", "india standard time": "Asia/Kolkata", "bangladesh standard time": "Asia/Dhaka",
    "se asia standard time": "Asia/Bangkok", "china standard time": "Asia/Shanghai", "singapore standard time": "Asia/Singapore",
    "taipei standard time": "Asia/Taipei", "tokyo standard time": "Asia/Tokyo", "korea standard time": "Asia/Seoul",
    "aus eastern standard time": "Australia/Sydney", "e. australia standard time": "Australia/Brisbane",
    "cen. australia standard time": "Australia/Adelaide", "w. australia standard time": "Australia/Perth",
    "new zealand standard time": "Pacific/Auckland", "hawaiian standard time": "Pacific/Honolulu",
    "alaskan standard time": "America/Anchorage", "pacific standard time": "America/Los_Angeles",
    "mountain standard time": "America/Denver", "us mountain standard time": "America/Phoenix",
    "central standard time": "America/Chicago", "eastern standard time": "America/New_York",
    "atlantic standard time": "America/Halifax", "newfoundland standard time": "America/St_Johns",
    "e. south america standard time": "America/Sao_Paulo", "argentina standard time": "America/Buenos_Aires",
    "sa pacific standard time": "America/Bogota", "central standard time (mexico)": "America/Mexico_City",
    "canada central standard time": "America/Regina",
}


def unfold(text: str) -> list[str]:
    """Physical lines to logical ones."""
    return [line for line in _FOLD.sub("", text.replace("\r\n", "\n")).split("\n") if line.strip()]


def unescape(value: str) -> str:
    """RFC 5545 text escapes. `\\n` is a newline; the rest are literals."""
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            nxt = value[index + 1]
            out.append({"n": "\n", "N": "\n", ",": ",", ";": ";", "\\": "\\"}.get(nxt, nxt))
            index += 2
            continue
        out.append(char)
        index += 1
    return "".join(out)


def escape(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace("\r\n", "\n").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _split_unquoted(text: str, sep: str) -> list[str]:
    out: list[str] = []
    current: list[str] = []
    quoted = False
    for char in text:
        if char == '"':
            quoted = not quoted
        if char == sep and not quoted:
            out.append("".join(current))
            current = []
            continue
        current.append(char)
    out.append("".join(current))
    return [piece for piece in out if piece]


def parse_params(raw: str) -> dict[str, str]:
    """`;TZID=Europe/Stockholm;VALUE=DATE` to a dict. A scan, not a split:
    `;TZID="GMT+01:00"` is legal."""
    params: dict[str, str] = {}
    for part in _split_unquoted(raw.lstrip(";"), ";"):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        params[key.strip().upper()] = value.strip().strip('"')
    return params


@dataclass
class Line:
    name: str
    params: dict[str, str]
    value: str


def parse_line(raw: str) -> Line | None:
    match = _NAME.match(raw)
    if not match:
        return None
    name, params, value = match.groups()
    return Line(name.upper(), parse_params(params or ""), value)


# Times.


def zone_name(name: str) -> str:
    """An IANA name for a TZID as calendars write it, or "" when unknown."""
    cleaned = (name or "").strip().strip('"')
    if not cleaned:
        return ""
    if cleaned.startswith("/"):
        # "/mozilla.org/20050126_1/Europe/Berlin" and similar prefixes.
        parts = cleaned.split("/")
        cleaned = "/".join(parts[-2:]) if len(parts) > 2 else cleaned.lstrip("/")
    mapped = WINDOWS_ZONES.get(cleaned.lower())
    if mapped:
        return mapped
    return cleaned if zone(cleaned) is not None else ""


def zone(name: str) -> dt.tzinfo | None:
    """A named time zone, or None when this computer has no data for it."""
    if not name:
        return None
    if name.upper() == "UTC":
        return _UTC
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # noqa: BLE001  unknown names and missing tzdata
        return None


def parse_datetime(value: str, params: dict[str, str] | None = None) -> tuple[int, bool, str]:
    """One DTSTART/DTEND value to (utc ms, all day, IANA zone or "").

        20260812              a date      -> all day
        20260812T090000Z      UTC         -> an instant
        20260812T090000       TZID/local  -> an instant once given a zone
    """
    params = params or {}
    raw = (value or "").strip()
    if params.get("VALUE", "").upper() == "DATE" or (len(raw) == 8 and "T" not in raw):
        moment = dt.datetime.strptime(raw[:8], "%Y%m%d").replace(tzinfo=_UTC)
        return int(moment.timestamp() * 1000), True, ""
    stamp = raw.rstrip("Zz")
    try:
        naive = dt.datetime.strptime(stamp[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        try:
            naive = dt.datetime.strptime(stamp[:13], "%Y%m%dT%H%M")
        except ValueError as exc:
            raise ValueError(f"Could not read the time '{value}'.") from exc
    if raw[-1:] in ("Z", "z"):
        return int(naive.replace(tzinfo=_UTC).timestamp() * 1000), False, ""
    name = zone_name(params.get("TZID", ""))
    tz = zone(name)
    if tz is not None:
        return int(naive.replace(tzinfo=tz).timestamp() * 1000), False, name
    # Floating time, or a zone this computer cannot read: read as UTC so the
    # value at least comes back unchanged.
    return int(naive.replace(tzinfo=_UTC).timestamp() * 1000), False, ""


def format_datetime(ms: int, *, all_day: bool = False) -> str:
    moment = dt.datetime.fromtimestamp(ms / 1000, _UTC)
    return moment.strftime("%Y%m%d") if all_day else moment.strftime("%Y%m%dT%H%M%SZ")


def format_local(ms: int, tz_name: str) -> str:
    tz = zone(tz_name)
    moment = dt.datetime.fromtimestamp(ms / 1000, tz or _UTC)
    return moment.strftime("%Y%m%dT%H%M%S")


_DURATION = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<w>\d+)W)?(?:(?P<d>\d+)D)?"
    r"(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$"
)


def parse_duration(value: str) -> int:
    """An RFC 5545 DURATION in milliseconds. `PT1H30M` is 5_400_000."""
    match = _DURATION.match((value or "").strip().upper())
    if not match:
        raise ValueError(f"Could not read the duration '{value}'.")
    parts = match.groupdict()
    total = (int(parts["w"] or 0) * 604_800 + int(parts["d"] or 0) * 86_400 + int(parts["h"] or 0) * 3_600
             + int(parts["m"] or 0) * 60 + int(parts["s"] or 0)) * 1000
    return -total if parts["sign"] == "-" else total


# Events.

ROLES = {"REQ-PARTICIPANT": "required", "OPT-PARTICIPANT": "optional", "NON-PARTICIPANT": "optional", "CHAIR": "required"}
RESPONSES = {"ACCEPTED": "accepted", "DECLINED": "declined", "TENTATIVE": "tentative", "NEEDS-ACTION": "none", "DELEGATED": "none"}


@dataclass
class VEvent:
    uid: str = ""
    title: str = ""
    description: str = ""
    location: str = ""
    url: str = ""
    start_at: int = 0
    end_at: int | None = None
    all_day: bool = False
    tzid: str = ""
    rrule: str = ""
    exdates: list[int] = field(default_factory=list)
    recurrence_at: int | None = None
    status: str = "confirmed"
    organizer: dict[str, str] | None = None
    attendees: list[dict[str, str]] = field(default_factory=list)
    sequence: int = 0
    #: DURATION seen before DTSTART; applied once the start is known.
    _duration: int | None = None


def _person(params: dict[str, str], value: str) -> dict[str, str]:
    """`ATTENDEE;CN=Lena Berg;PARTSTAT=ACCEPTED:mailto:lena@x` to a record."""
    address = value.strip()
    if address.lower().startswith("mailto:"):
        address = address[7:]
    address = address.strip()[:255]
    name = unescape(params.get("CN", "") or "").strip().strip('"')[:255]
    kind = "resource" if params.get("CUTYPE", "").upper() in ("RESOURCE", "ROOM") else ROLES.get(params.get("ROLE", "").upper(), "required")
    return {"name": name if name.lower() != address.lower() else "", "address": address if "@" in address else "",
            "kind": kind, "response": RESPONSES.get(params.get("PARTSTAT", "").upper(), "none")}


def parse_events(text: str) -> list[VEvent]:
    """Every VEVENT in a document. An unreadable component is skipped, not fatal."""
    events: list[VEvent] = []
    current: VEvent | None = None
    depth_other = 0
    for raw in unfold(text or ""):
        line = parse_line(raw)
        if line is None:
            continue
        if line.name == "BEGIN":
            component = line.value.strip().upper()
            if component == "VEVENT" and depth_other == 0 and current is None:
                current = VEvent()
            elif current is not None or component != "VCALENDAR":
                # A VALARM inside an event or a VTIMEZONE beside it: its
                # DTSTART must not be taken for the event's own.
                depth_other += 1
            continue
        if line.name == "END":
            component = line.value.strip().upper()
            if component == "VEVENT" and depth_other == 0:
                if current is not None and current.start_at:
                    if current._duration is not None and current.end_at is None:
                        current.end_at = current.start_at + current._duration
                    if not current.uid:
                        # Stable, so reading the same link again updates the event.
                        seed = f"{current.title}|{current.start_at}|{current.location}".encode()
                        current.uid = f"{hashlib.sha1(seed).hexdigest()[:24]}@athena-lite"
                    events.append(current)
                current = None
            elif depth_other > 0:
                depth_other -= 1
            continue
        if current is None or depth_other:
            continue
        try:
            _apply(current, line)
        except ValueError:
            continue
    return events


def calendar_name(text: str) -> str:
    """X-WR-CALNAME, the name a calendar link gives itself."""
    for raw in unfold(text or "")[:200]:
        line = parse_line(raw)
        if line is not None and line.name in ("X-WR-CALNAME", "NAME"):
            return unescape(line.value).strip()[:120]
        if line is not None and line.name == "BEGIN" and line.value.strip().upper() == "VEVENT":
            break
    return ""


def _apply(event: VEvent, line: Line) -> None:
    name, params, value = line.name, line.params, line.value
    if name == "UID":
        event.uid = value.strip()[:255]
    elif name == "SUMMARY":
        event.title = unescape(value)
    elif name == "DESCRIPTION":
        event.description = unescape(value)
    elif name == "LOCATION":
        event.location = unescape(value)
    elif name == "URL":
        link = value.strip()
        if link.lower().startswith(("http://", "https://")):
            event.url = link[:2000]
    elif name == "DTSTART":
        event.start_at, event.all_day, event.tzid = parse_datetime(value, params)
    elif name == "DTEND":
        event.end_at = parse_datetime(value, params)[0]
    elif name == "DURATION":
        length = parse_duration(value)
        if event.start_at:
            event.end_at = event.start_at + length
        else:
            event._duration = length
    elif name == "RRULE":
        event.rrule = value.strip().upper()
    elif name == "EXDATE":
        for piece in value.split(","):
            if piece.strip():
                event.exdates.append(parse_datetime(piece.strip(), params)[0])
    elif name == "RECURRENCE-ID":
        event.recurrence_at = parse_datetime(value, params)[0]
    elif name == "STATUS":
        event.status = value.strip().lower() or "confirmed"
    elif name == "ORGANIZER":
        person = _person(params, value)
        event.organizer = {"name": person["name"], "address": person["address"]}
    elif name == "ATTENDEE":
        person = _person(params, value)
        known = {a["address"].lower() for a in event.attendees if a["address"]}
        if (person["address"] or person["name"]) and person["address"].lower() not in known and len(event.attendees) < 100:
            event.attendees.append(person)
    elif name == "SEQUENCE":
        try:
            event.sequence = max(0, int(value.strip() or 0))
        except ValueError:
            pass


# Writing.


def _fold(line: str) -> str:
    """75 octets per line, measured in bytes so a line with emoji stays legal."""
    if len(line.encode("utf-8")) <= 75:
        return line
    out: list[str] = []
    current = bytearray()
    for char in line:
        piece = char.encode("utf-8")
        limit = 75 if not out else 74
        if len(current) + len(piece) > limit:
            out.append(current.decode("utf-8"))
            current = bytearray()
        current += piece
    if current:
        out.append(current.decode("utf-8"))
    return "\r\n ".join(out)


def _param(value: str) -> str:
    cleaned = (value or "").replace('"', "'").replace("\r", " ").replace("\n", " ")
    return f'"{cleaned}"' if re.search(r"[;:,]", cleaned) else cleaned


_PARTSTAT = {"accepted": "ACCEPTED", "declined": "DECLINED", "tentative": "TENTATIVE"}


def _person_line(prop: str, person: dict[str, str], *, attendee: bool) -> str:
    params = []
    if person.get("name"):
        params.append(f"CN={_param(person['name'])}")
    if attendee:
        kind = person.get("kind") or "required"
        if kind == "resource":
            params.append("CUTYPE=RESOURCE")
        params.append("ROLE=OPT-PARTICIPANT" if kind == "optional" else "ROLE=REQ-PARTICIPANT")
        params.append(f"PARTSTAT={_PARTSTAT.get(person.get('response') or '', 'NEEDS-ACTION')}")
        if not person.get("response") or person.get("response") == "none":
            params.append("RSVP=TRUE")
    head = prop + "".join(f";{p}" for p in params)
    return f"{head}:mailto:{person.get('address', '')}"


def _event_lines(event: VEvent, stamp: str) -> list[str]:
    lines = ["BEGIN:VEVENT", f"UID:{event.uid}", f"DTSTAMP:{stamp}"]
    keep_zone = bool(event.tzid and event.rrule and not event.all_day and zone(event.tzid) is not None)
    if event.all_day:
        lines.append(f"DTSTART;VALUE=DATE:{format_datetime(event.start_at, all_day=True)}")
        if event.end_at:
            lines.append(f"DTEND;VALUE=DATE:{format_datetime(event.end_at, all_day=True)}")
    elif keep_zone:
        lines.append(f"DTSTART;TZID={event.tzid}:{format_local(event.start_at, event.tzid)}")
        if event.end_at:
            lines.append(f"DTEND;TZID={event.tzid}:{format_local(event.end_at, event.tzid)}")
    else:
        lines.append(f"DTSTART:{format_datetime(event.start_at)}")
        if event.end_at:
            lines.append(f"DTEND:{format_datetime(event.end_at)}")
    if event.recurrence_at is not None:
        lines.append(f"RECURRENCE-ID{';VALUE=DATE' if event.all_day else ''}:{format_datetime(event.recurrence_at, all_day=event.all_day)}")
    if event.title:
        lines.append(f"SUMMARY:{escape(event.title)}")
    if event.description:
        lines.append(f"DESCRIPTION:{escape(event.description)}")
    if event.location:
        lines.append(f"LOCATION:{escape(event.location)}")
    if event.url:
        lines.append(f"URL:{event.url}")
    if event.rrule and event.recurrence_at is None:
        lines.append(f"RRULE:{event.rrule}")
    for exdate in event.exdates if event.recurrence_at is None else []:
        lines.append(f"EXDATE{';VALUE=DATE' if event.all_day else ''}:{format_datetime(exdate, all_day=event.all_day)}")
    if event.status and event.status != "confirmed":
        lines.append(f"STATUS:{event.status.upper()}")
    if event.sequence:
        lines.append(f"SEQUENCE:{event.sequence}")
    if event.attendees and event.organizer and event.organizer.get("address"):
        lines.append(_person_line("ORGANIZER", event.organizer, attendee=False))
    for person in event.attendees:
        if person.get("address"):
            lines.append(_person_line("ATTENDEE", person, attendee=True))
    lines.append("END:VEVENT")
    return lines


def write_events(events: list[VEvent], *, name: str = "Project Athena", now: int | None = None) -> str:
    """A complete VCALENDAR, CRLF throughout."""
    stamp = format_datetime(now if now is not None else int(dt.datetime.now(_UTC).timestamp() * 1000))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN", f"X-WR-CALNAME:{escape(name)}"]
    for event in events:
        lines.extend(_event_lines(event, stamp))
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def as_dict(event: VEvent) -> dict[str, Any]:
    return {"uid": event.uid, "title": event.title, "startAt": event.start_at, "endAt": event.end_at, "allDay": event.all_day,
            "rrule": event.rrule, "recurrenceAt": event.recurrence_at}
