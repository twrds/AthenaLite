"""Calendar routes on a calendar on this computer: events, repeats, all-day,
moving, meeting notes, and what the page hears."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from core.database import CalendarEvent, SessionLocal, set_pref
from src import live

DAY = 86_400_000
HOUR = 3_600_000


def ms(*parts: int) -> int:
    return int(dt.datetime(*parts, tzinfo=dt.UTC).timestamp() * 1000)


MONDAY = ms(2026, 11, 23, 9)


@pytest.fixture
def cal(client):
    made = client.post("/api/calendar/calendars", json={"kind": "local", "name": "Work"}).json()
    return {"client": client, "id": made["calendars"][0]["id"]}


def agenda(client, start: int = MONDAY - 9 * HOUR, days: int = 7) -> list[dict]:
    return client.get("/api/calendar/agenda", params={"start": start, "end": start + days * DAY}).json()["events"]


def add(client, **body) -> dict:
    answer = client.post("/api/calendar/events", json={"title": "Budget 2027", "startAt": MONDAY + 5 * HOUR, "endAt": MONDAY + 6 * HOUR, **body})
    assert answer.status_code == 200, answer.text
    return answer.json()["event"]


def test_there_are_no_calendars_until_one_is_added(client) -> None:
    assert client.get("/api/calendar/calendars").json() == {"calendars": []}
    assert agenda(client) == []


def test_a_local_calendar_is_added_and_edited(cal) -> None:
    client = cal["client"]
    calendars = client.get("/api/calendar/calendars").json()["calendars"]
    assert [(c["name"], c["kind"], c["readOnly"], c["passwordSaved"]) for c in calendars] == [("Work", "local", False, False)]
    renamed = client.patch(f"/api/calendar/calendars/{cal['id']}", json={"name": "Home", "enabled": False}).json()["calendar"]
    assert renamed["name"] == "Home" and renamed["enabled"] is False
    assert client.patch(f"/api/calendar/calendars/{cal['id']}", json={"name": " "}).status_code == 400


def test_an_event_is_made_shown_changed_and_deleted(cal) -> None:
    client = cal["client"]
    made = add(client, location="Room 3", description="Bring numbers", attendees=["Tom Weller <tom@nordvik.example>"])
    assert made["title"] == "Budget 2027" and made["calendar"] == "Work" and not made["readOnly"]
    shown = agenda(client)
    assert [e["title"] for e in shown] == ["Budget 2027"]
    assert shown[0]["attendees"] == [{"name": "Tom Weller", "address": "tom@nordvik.example", "kind": "required", "response": "none"}]
    moved = client.patch(f"/api/calendar/events/{made['id']}", json={"startAt": MONDAY + DAY, "endAt": MONDAY + DAY + 2 * HOUR}).json()["event"]
    assert moved["startAt"] == MONDAY + DAY and moved["endAt"] - moved["startAt"] == 2 * HOUR
    assert client.delete(f"/api/calendar/events/{made['id']}").json()["ok"] is True
    assert agenda(client) == []


def test_bad_events_are_refused_with_a_reason(cal) -> None:
    client = cal["client"]
    late = client.post("/api/calendar/events", json={"title": "x", "startAt": MONDAY, "endAt": MONDAY - HOUR})
    assert late.status_code == 400 and "ends before" in late.json()["error"]["message"]
    who = client.post("/api/calendar/events", json={"title": "x", "startAt": MONDAY, "attendees": ["not an address"]})
    assert who.status_code == 400 and "not an email address" in who.json()["error"]["message"]
    rule = client.post("/api/calendar/events", json={"title": "x", "startAt": MONDAY, "rrule": "FREQ=SOMETIMES"})
    assert rule.status_code == 400
    wide = client.get("/api/calendar/agenda", params={"start": MONDAY, "end": MONDAY + 500 * DAY})
    assert wide.status_code == 400


def test_an_all_day_event_is_a_date(cal) -> None:
    client = cal["client"]
    made = add(client, title="Offsite", startAt=ms(2026, 11, 25, 15), endAt=ms(2026, 11, 26, 15), allDay=True)
    assert made["startAt"] == ms(2026, 11, 25) and made["endAt"] == ms(2026, 11, 26) and made["allDay"]
    one_day = add(client, title="Holiday", startAt=ms(2026, 11, 27), endAt=None, allDay=True)
    assert one_day["endAt"] - one_day["startAt"] == DAY


def test_a_repeating_event_is_stored_once_and_expanded(cal) -> None:
    client = cal["client"]
    made = add(client, title="Standup", startAt=MONDAY, endAt=MONDAY + HOUR // 4, rrule="FREQ=DAILY;COUNT=5", tz="Europe/Berlin")
    shown = agenda(client)
    assert [e["startAt"] for e in shown] == [MONDAY + i * DAY for i in range(5)]
    assert shown[0]["repeats"] and shown[0]["repeatText"] == "Every day, 5 times" and shown[0]["tz"] == "Europe/Berlin"
    db = SessionLocal()
    try:
        assert db.query(CalendarEvent).count() == 1
    finally:
        db.close()
    assert made["occurrenceAt"] == MONDAY


def test_this_event_or_all_events(cal) -> None:
    client = cal["client"]
    made = add(client, title="Standup", startAt=MONDAY, endAt=MONDAY + HOUR, rrule="FREQ=DAILY;COUNT=5")
    third = MONDAY + 2 * DAY
    one = client.patch(f"/api/calendar/events/{made['id']}", json={
        "scope": "occurrence", "occurrenceAt": third, "title": "Standup (late)", "startAt": third + 2 * HOUR, "endAt": third + 3 * HOUR}).json()["event"]
    assert one["title"] == "Standup (late)" and one["occurrenceAt"] == third and one["id"] != made["id"]
    shown = agenda(client)
    assert [(e["title"], e["startAt"]) for e in shown][2] == ("Standup (late)", third + 2 * HOUR)
    assert len(shown) == 5
    # Skip the fourth day.
    assert client.delete(f"/api/calendar/events/{made['id']}", params={"occurrenceAt": MONDAY + 3 * DAY, "scope": "occurrence"}).json()["skipped"]
    assert len(agenda(client)) == 4
    # Moving one occurrence for all events moves the series by as much.
    client.patch(f"/api/calendar/events/{made['id']}", json={"scope": "series", "occurrenceAt": MONDAY + DAY,
                                                             "startAt": MONDAY + DAY + HOUR, "endAt": MONDAY + DAY + 2 * HOUR})
    starts = [e["startAt"] for e in agenda(client) if e["title"] == "Standup"]
    assert starts == [MONDAY + HOUR, MONDAY + DAY + HOUR, MONDAY + 4 * DAY + HOUR]
    # The changed occurrence goes with a delete of everything.
    client.delete(f"/api/calendar/events/{one['id']}", params={"scope": "series"})
    assert agenda(client) == []


def test_an_event_moves_to_another_calendar(cal) -> None:
    client = cal["client"]
    other = client.post("/api/calendar/calendars", json={"kind": "local", "name": "Home"}).json()["calendars"][0]
    made = add(client)
    moved = client.patch(f"/api/calendar/events/{made['id']}", json={"sourceId": other["id"]}).json()["event"]
    assert moved["calendar"] == "Home" and moved["startAt"] == made["startAt"]


def test_a_hidden_calendar_leaves_the_agenda(cal) -> None:
    client = cal["client"]
    add(client)
    client.patch(f"/api/calendar/calendars/{cal['id']}", json={"enabled": False})
    assert agenda(client) == []
    removed = client.delete(f"/api/calendar/calendars/{cal['id']}").json()
    assert removed == {"ok": True, "events": 1}


def test_one_event_can_be_read_for_a_link(cal) -> None:
    client = cal["client"]
    made = add(client, rrule="FREQ=WEEKLY")
    got = client.get(f"/api/calendar/events/{made['id']}", params={"occurrenceAt": MONDAY + 5 * HOUR + 7 * DAY}).json()["event"]
    assert got["startAt"] == MONDAY + 5 * HOUR + 7 * DAY
    assert client.get("/api/calendar/events/nope").status_code == 404


def _vault(env) -> Path:
    vault = env["home"] / "Vault"
    (vault / ".obsidian").mkdir(parents=True)
    db = SessionLocal()
    try:
        set_pref(db, "vaultPath", str(vault))
        db.commit()
    finally:
        db.close()
    return vault


def test_a_meeting_note_is_made_once_and_opened_after(cal, env) -> None:
    client = cal["client"]
    vault = _vault(env)
    made = add(client, title="Q3 summary: leadership", location="Room 3",
               attendees=["Lena Berg <lena@nordvik.example>", "omar@nordvik.example"])
    first = client.post(f"/api/calendar/events/{made['id']}/note", json={}).json()
    day = dt.datetime.fromtimestamp(made["startAt"] / 1000).strftime("%Y-%m-%d")
    assert first["created"] is True and first["path"] == f"Meetings/{day} Q3 summary leadership.md"
    text = (vault / first["path"]).read_text(encoding="utf-8")
    assert text.startswith("---\n") and f"date: {day}" in text and "calendar: Work" in text
    assert 'attendees:\n  - Lena Berg\n  - "omar@nordvik.example"' in text
    start = dt.datetime.fromtimestamp(made["startAt"] / 1000).strftime("%H:%M")
    assert f'start: "{start}"' in text
    assert f"#/calendar/event/{made['id']}" in text and "Where: Room 3" in text
    again = client.post(f"/api/calendar/events/{made['id']}/note", json={}).json()
    assert again == {"path": first["path"], "created": False}
    assert agenda(client)[0]["note"] == first["path"]
    # Deleted in the vault: the next click makes it again.
    (vault / first["path"]).unlink()
    assert client.post(f"/api/calendar/events/{made['id']}/note", json={}).json()["created"] is True


def test_each_occurrence_of_a_series_has_its_own_note(cal, env) -> None:
    client = cal["client"]
    _vault(env)
    made = add(client, title="Standup", startAt=MONDAY, endAt=MONDAY + HOUR, rrule="FREQ=DAILY")
    a = client.post(f"/api/calendar/events/{made['id']}/note", json={"occurrenceAt": MONDAY}).json()
    b = client.post(f"/api/calendar/events/{made['id']}/note", json={"occurrenceAt": MONDAY + DAY}).json()
    assert a["path"] != b["path"] and a["created"] and b["created"]
    notes = {e["startAt"]: e["note"] for e in agenda(client, days=3)}
    assert notes[MONDAY] == a["path"] and notes[MONDAY + DAY] == b["path"] and notes[MONDAY + 2 * DAY] is None


def test_a_meeting_note_needs_a_vault(cal) -> None:
    made = add(cal["client"])
    answer = cal["client"].post(f"/api/calendar/events/{made['id']}/note", json={})
    assert answer.status_code == 400 and "Vault" in answer.json()["error"]["message"]


def test_changes_are_told_to_the_page(cal) -> None:
    live.reset()
    add(cal["client"])
    frames = [frame for _seq, frame in live._ring]
    assert any("event: calendar" in frame for frame in frames)


def test_the_refresh_interval_is_a_preference(client) -> None:
    assert client.get("/api/prefs").json()["calendarRefreshMinutes"] == 15
    assert client.patch("/api/prefs", json={"calendarRefreshMinutes": 30}).json()["calendarRefreshMinutes"] == 30
    assert client.patch("/api/prefs", json={"calendarRefreshMinutes": 1}).status_code == 400


def test_only_weekdays_is_a_preference(client) -> None:
    assert client.get("/api/prefs").json()["calendarWeekdays"] is False
    assert client.patch("/api/prefs", json={"calendarWeekdays": True}).json()["calendarWeekdays"] is True
    assert client.get("/api/prefs").json()["calendarWeekdays"] is True
    assert client.patch("/api/prefs", json={"calendarWeekdays": "yes"}).status_code == 400


def test_a_local_calendar_has_nothing_to_refresh(cal) -> None:
    answer = cal["client"].post(f"/api/calendar/calendars/{cal['id']}/refresh")
    assert answer.status_code == 400
