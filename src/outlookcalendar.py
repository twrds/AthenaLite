"""Outlook calendars through the Outlook bridge.

Classic Outlook on Windows holds the work calendar (Microsoft 365 offers no
CalDAV, and calendar links are often switched off at work). Everything here
runs on the bridge's one COM thread (`src/outlookbridge.py`) and returns plain
data, the same shape for every calendar the Calendar page shows.

Reading: a calendar folder's `Items`, sorted by start with
`IncludeRecurrences`, filtered to a window with `Restrict` (in the date form
this Outlook reads, see `outlookbridge.probe_date_form`). That returns each
occurrence of a recurring series; occurrences share the series' EntryID, so
an event's id is `EntryID` for a single event and `EntryID:start` for an
occurrence. Without a date form Outlook understands, the sorted items are
walked from the start instead, which is slower.

Writing: new events go into the chosen calendar folder (`Items.Add`). A
meeting with attendees is sent by Outlook itself (`Send`), and changing or
deleting a meeting you organize sends the update or cancellation to its
attendees; the app asks first for those. A meeting someone else organizes is
theirs: it can be removed from this calendar, not changed.

Times: Outlook keeps local wall-clock times. They are read through
`outlookbridge.to_local` and written as naive local datetimes.
"""

from __future__ import annotations

import contextlib
import datetime as dt
from collections.abc import Iterator
from typing import Any

from src.outlookbridge import (
    MAX_DEPTH,
    OutlookBridge,
    OutlookError,
    _clean_header,
    _text,
    attr,
    each,
    prop,
    restrict_dates,
    smtp_of_entry,
    to_local,
    to_ms,
)

OL_FOLDER_CALENDAR = 9
#: `Items.Add`, `CreateItem` and a calendar folder's `DefaultItemType`.
OL_APPOINTMENT_ITEM = 1
OL_APPOINTMENT_CLASS = 26

OL_NON_MEETING, OL_MEETING, OL_MEETING_RECEIVED, OL_MEETING_CANCELED, OL_MEETING_RECEIVED_CANCELED = 0, 1, 3, 5, 7
RESPONSES = {0: "none", 1: "organizer", 2: "tentative", 3: "accepted", 4: "declined", 5: "none"}
BUSY = {0: "free", 1: "tentative", 2: "busy", 3: "away", 4: "elsewhere"}
BUSY_CODES = {name: code for code, name in BUSY.items()}
KINDS = {1: "required", 2: "optional", 3: "resource"}
PR_SMTP_ADDRESS = "http://schemas.microsoft.com/mapi/proptag/0x39FE001F"

#: Occurrences read for one window at most.
MAX_EVENTS = 3000
#: Items walked when no date filter works.
MAX_WALK = 20000
MAX_BODY = 20000


# ─────────────────────────────── Reading ───────────────────────────────


def calendars(bridge: OutlookBridge) -> list[dict[str, Any]]:
    """Every calendar folder in every mailbox Outlook has open:
    [{id, storeId, store, name, path, default}]."""
    return bridge.run(_calendars)


def _calendars(ns: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for store in each(ns.Stores):
        store_id = str(attr(store, "StoreID", "") or "")
        store_name = str(attr(store, "DisplayName", "") or "")
        default_id = ""
        with contextlib.suppress(Exception):
            default_id = str(store.GetDefaultFolder(OL_FOLDER_CALENDAR).EntryID)

        found: list[tuple[Any, str]] = []

        def visit(folder: Any, prefix: str, depth: int, found: list[tuple[Any, str]] = found) -> None:
            for child in each(attr(folder, "Folders")):
                name = str(attr(child, "Name", "") or "")
                path = f"{prefix}/{name}" if prefix else name
                if int(attr(child, "DefaultItemType", 0) or 0) == OL_APPOINTMENT_ITEM:
                    found.append((child, path))
                if depth < MAX_DEPTH:
                    visit(child, path, depth + 1)

        with contextlib.suppress(Exception):
            visit(store.GetRootFolder(), "", 0)
        for folder, path in found:
            entry_id = str(attr(folder, "EntryID", "") or "")
            out.append({"id": entry_id, "storeId": store_id, "store": store_name, "name": str(attr(folder, "Name", "") or ""),
                        "path": path, "default": entry_id == default_id})
    out.sort(key=lambda c: (not c["default"], c["store"].lower(), c["path"].lower()))
    return out


def events(bridge: OutlookBridge, store_id: str, folder_id: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    """The events of one calendar that overlap [start_ms, end_ms), each
    occurrence of a recurring series on its own."""
    return bridge.run(lambda ns: _events(bridge, ns, store_id, folder_id, int(start_ms), int(end_ms)))


def _window(items: Any, start_ms: int, end_ms: int) -> Any | None:
    """`[Start] < end AND [End] > start` in a date form Outlook reads, or None."""
    for before, after in zip(restrict_dates(end_ms), restrict_dates(start_ms), strict=False):
        try:
            return items.Restrict(f"[Start] < '{before}' AND [End] > '{after}'")
        except Exception:  # noqa: BLE001  a date form this Outlook does not read
            continue
    return None


def _walk(items: Any) -> Iterator[Any]:
    item = items.GetFirst()
    while item is not None:
        yield item
        item = items.GetNext()


def _events(bridge: OutlookBridge, ns: Any, store_id: str, folder_id: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    bridge._ensure_date_form(ns)  # noqa: SLF001  the bridge's own probe, once per run
    folder = _calendar(ns, store_id, folder_id)
    items = folder.Items
    items.Sort("[Start]")
    items.IncludeRecurrences = True
    view = _window(items, start_ms, end_ms)
    start, end = dt.datetime.fromtimestamp(start_ms / 1000), dt.datetime.fromtimestamp(end_ms / 1000)
    out: list[dict[str, Any]] = []
    for count, item in enumerate(_walk(view if view is not None else items)):
        if count >= MAX_WALK or len(out) >= MAX_EVENTS:
            break
        if int(attr(item, "Class", 0) or 0) != OL_APPOINTMENT_CLASS:
            continue
        begins, ends = to_local(attr(item, "Start")), to_local(attr(item, "End"))
        if begins is None or ends is None:
            continue
        if view is None:
            # Walking the whole calendar, oldest first: stop past the window.
            if begins >= end:
                break
            if ends <= start:
                continue
        out.append(event_of(item))
    return out


def _calendar(ns: Any, store_id: str, folder_id: str) -> Any:
    try:
        return ns.GetFolderFromID(folder_id, store_id)
    except Exception as exc:  # noqa: BLE001
        raise OutlookError("That calendar is not in Outlook any more.") from exc


def _person(entry: Any, name: str) -> dict[str, str]:
    address = smtp_of_entry(entry, "") if entry is not None else ""
    return {"name": _clean_header(name), "address": address if "@" in address else ""}


def event_of(item: Any) -> dict[str, Any]:
    """One appointment or occurrence as plain data."""
    entry_id = str(attr(item, "EntryID", "") or "")
    state = int(attr(item, "RecurrenceState", 0) or 0)
    start_ms = to_ms(attr(item, "Start"))
    status = int(attr(item, "MeetingStatus", 0) or 0)
    organizer: dict[str, str] = {"name": _clean_header(attr(item, "Organizer", "")), "address": ""}
    with contextlib.suppress(Exception):
        organizer = _person(item.GetOrganizer(), organizer["name"])
    attendees = []
    for recipient in each(attr(item, "Recipients")):
        address = str(prop(recipient, PR_SMTP_ADDRESS) or "") or smtp_of_entry(attr(recipient, "AddressEntry"),
                                                                                  str(attr(recipient, "Address", "") or ""))
        attendees.append({"name": _clean_header(attr(recipient, "Name", "")), "address": address if "@" in address else "",
                          "kind": KINDS.get(int(attr(recipient, "Type", 1) or 1), "required"),
                          "response": RESPONSES.get(int(attr(recipient, "MeetingResponseStatus", 0) or 0), "none")})
    meeting = status != OL_NON_MEETING
    return {
        "id": entry_id if state == 0 else f"{entry_id}:{start_ms}",
        "entryId": entry_id,
        "uid": str(attr(item, "GlobalAppointmentID", "") or ""),
        "title": _clean_header(attr(item, "Subject", "")) or "(no title)",
        "startMs": start_ms,
        "endMs": to_ms(attr(item, "End")),
        "allDay": bool(attr(item, "AllDayEvent", False)),
        "location": _clean_header(attr(item, "Location", "")),
        "description": _text(attr(item, "Body", ""))[:MAX_BODY].replace("\r\n", "\n").strip(),
        "organizer": organizer if meeting else None,
        "attendees": attendees if meeting else [],
        "recurring": state != 0,
        "occurrence": state in (2, 3),
        "meeting": meeting,
        "mine": status in (OL_NON_MEETING, OL_MEETING, OL_MEETING_CANCELED),
        "cancelled": status in (OL_MEETING_CANCELED, OL_MEETING_RECEIVED_CANCELED),
        "response": RESPONSES.get(int(attr(item, "ResponseStatus", 0) or 0), "none"),
        "busy": BUSY.get(int(attr(item, "BusyStatus", 2) or 0), "busy"),
        "private": int(attr(item, "Sensitivity", 0) or 0) == 2,
        "modifiedMs": to_ms(attr(item, "LastModificationTime")),
    }


# ─────────────────────────────── Writing ───────────────────────────────


def _local(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(ms) / 1000).replace(microsecond=0)


def _apply(item: Any, data: dict[str, Any]) -> None:
    """Title, times, place, notes and busy state from `data`; keys left out stay."""
    if "title" in data:
        item.Subject = str(data.get("title") or "").strip()[:255] or "(no title)"
    all_day = bool(data.get("allDay", attr(item, "AllDayEvent", False)))
    if "allDay" in data:
        item.AllDayEvent = all_day
    if "startMs" in data or "endMs" in data:
        old_start, old_end = to_local(attr(item, "Start")), to_local(attr(item, "End"))
        start = _local(data["startMs"]) if "startMs" in data else old_start
        if "endMs" in data:
            end = _local(data["endMs"])
        else:  # moved: keep the length
            end = start + ((old_end - old_start) if old_start and old_end else dt.timedelta(minutes=30))
        if all_day:
            start = start.replace(hour=0, minute=0, second=0)
            end = end.replace(hour=0, minute=0, second=0)
            if end <= start:
                end = start + dt.timedelta(days=1)
        if end <= start:
            raise OutlookError("An event has to end after it starts.")
        # Outlook keeps the length when Start changes, so Start then End is
        # never an end before the start.
        item.Start = start
        item.End = end
    if "location" in data:
        item.Location = str(data.get("location") or "")[:255]
    if "description" in data:
        item.Body = str(data.get("description") or "")
    if "busy" in data and data["busy"] in BUSY_CODES:
        item.BusyStatus = BUSY_CODES[data["busy"]]


def _set_attendees(item: Any, attendees: list[Any]) -> None:
    wanted = [str(a.get("address") if isinstance(a, dict) else a).strip() for a in attendees]
    wanted = [a for a in wanted if "@" in a]
    recipients = item.Recipients
    for index in range(int(recipients.Count), 0, -1):
        recipients.Remove(index)
    for address in wanted:
        recipients.Add(address).Type = 1
    if wanted and not recipients.ResolveAll():
        raise OutlookError("Outlook does not recognize one or more of the attendees.")
    item.MeetingStatus = OL_MEETING if wanted else OL_NON_MEETING


def add_event(bridge: OutlookBridge, store_id: str, folder_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Make an event. With attendees it is a meeting and Outlook sends the invites."""
    return bridge.run(_add, store_id, folder_id, dict(data))


def _add(ns: Any, store_id: str, folder_id: str, data: dict[str, Any]) -> dict[str, Any]:
    if "startMs" not in data or "endMs" not in data:
        raise OutlookError("An event needs a start and an end.")
    item = _calendar(ns, store_id, folder_id).Items.Add(OL_APPOINTMENT_ITEM)
    _apply(item, {"title": "", **data})
    attendees = data.get("attendees") or []
    if attendees:
        _set_attendees(item, attendees)
    item.Save()
    if attendees:
        item.Send()
    return event_of(item)


def _target(ns: Any, store_id: str, entry_id: str, occurrence_ms: int | None) -> Any:
    """The series, a single event, or one occurrence (by its current start)."""
    try:
        item = ns.GetItemFromID(entry_id, store_id)
    except Exception as exc:  # noqa: BLE001
        raise OutlookError("That event is not in Outlook any more.") from exc
    if occurrence_ms is None:
        return item
    when = _local(occurrence_ms)
    pattern = item.GetRecurrencePattern()
    try:
        return pattern.GetOccurrence(when)
    except Exception:  # noqa: BLE001  a moved occurrence is found by its original start
        for exception in each(attr(pattern, "Exceptions")):
            if attr(exception, "Deleted", False):
                continue
            with contextlib.suppress(Exception):
                moved = exception.AppointmentItem
                if to_local(moved.Start) == when:
                    return pattern.GetOccurrence(exception.OriginalDate)
    raise OutlookError("That occurrence is not in Outlook any more.")


def _organized_elsewhere(item: Any) -> bool:
    return int(attr(item, "MeetingStatus", 0) or 0) in (OL_MEETING_RECEIVED, OL_MEETING_RECEIVED_CANCELED)


def edit_event(bridge: OutlookBridge, store_id: str, entry_id: str, changes: dict[str, Any], *,
               occurrence_ms: int | None = None) -> dict[str, Any]:
    """Change an event, one occurrence (`occurrence_ms`, its start) or the whole
    series. A meeting you organize sends its attendees the update."""
    return bridge.run(_edit, store_id, entry_id, dict(changes), occurrence_ms)


def _edit(ns: Any, store_id: str, entry_id: str, changes: dict[str, Any], occurrence_ms: int | None) -> dict[str, Any]:
    item = _target(ns, store_id, entry_id, occurrence_ms)
    if _organized_elsewhere(item):
        who = _clean_header(attr(item, "Organizer", "")) or "its organizer"
        raise OutlookError(f"This meeting belongs to {who}. Only they can change it.")
    if occurrence_ms is None and int(attr(item, "RecurrenceState", 0) or 0) == 1 and ("startMs" in changes or "endMs" in changes):
        raise OutlookError("Change the times of one occurrence, or change the series in Outlook.")
    _apply(item, changes)
    if "attendees" in changes:
        _set_attendees(item, changes.get("attendees") or [])
    item.Save()
    if int(attr(item, "MeetingStatus", 0) or 0) == OL_MEETING and int(attr(item.Recipients, "Count", 0) or 0):
        item.Send()
    return event_of(item)


def delete_event(bridge: OutlookBridge, store_id: str, entry_id: str, *, occurrence_ms: int | None = None) -> dict[str, Any]:
    """Remove an event, one occurrence or the series. A meeting you organize
    is cancelled for its attendees first. Returns {cancelled}."""
    return bridge.run(_delete, store_id, entry_id, occurrence_ms)


def _delete(ns: Any, store_id: str, entry_id: str, occurrence_ms: int | None) -> dict[str, Any]:
    item = _target(ns, store_id, entry_id, occurrence_ms)
    cancelled = False
    if int(attr(item, "MeetingStatus", 0) or 0) == OL_MEETING and int(attr(item.Recipients, "Count", 0) or 0):
        item.MeetingStatus = OL_MEETING_CANCELED
        item.Send()
        cancelled = True
    item.Delete()
    return {"cancelled": cancelled}
