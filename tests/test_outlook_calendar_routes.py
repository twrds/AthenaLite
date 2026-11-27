"""Outlook calendars on the Calendar page, through the API, on the stand-in
Outlook: adding one, its events in the agenda, changes going to Outlook,
and the chat's OK card."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from core.database import SessionLocal, set_pref
from src import chat, outlookbridge, outlookcalsync
from tests import fake_outlook
from tests.fakemodel import FakeModel

DAY = 86_400_000


def ms(*parts: int) -> int:
    return int(dt.datetime(*parts).timestamp() * 1000)


def utc_day(year: int, month: int, day: int) -> int:
    return int(dt.datetime(year, month, day, tzinfo=dt.UTC).timestamp() * 1000)


WEEK = (ms(2026, 11, 23), ms(2026, 11, 30))


@pytest.fixture
def mailbox(env, monkeypatch) -> fake_outlook.Mailbox:
    box = fake_outlook.seed()
    bridge = outlookbridge.OutlookBridge(lambda: fake_outlook.Application(box), temp_root=lambda: env["data"] / "outlook-temp")
    outlookbridge.use(bridge)
    # The seeded calendar is in November 2026: copy around it, whatever today is.
    monkeypatch.setattr(outlookcalsync, "window", lambda now=None: (ms(2026, 10, 1), ms(2027, 1, 31)))
    yield box
    outlookbridge.use(None)
    bridge.close()


@pytest.fixture
def work(client, mailbox) -> dict:
    listed = client.get("/api/calendar/outlook").json()
    main = next(c for c in listed["calendars"] if c["default"])
    answer = client.post("/api/calendar/calendars", json={"kind": "outlook", "storeId": main["storeId"], "folderId": main["id"]})
    assert answer.status_code == 200, answer.text
    return answer.json()["calendars"][0]


def week(client, start: int = WEEK[0], end: int = WEEK[1]) -> list[dict]:
    answer = client.get("/api/calendar/agenda", params={"start": start, "end": end})
    assert answer.status_code == 200, answer.text
    return answer.json()["events"]


def titled(events: list[dict], title: str) -> list[dict]:
    return [e for e in events if e["title"] == title]


def test_outlook_calendars_are_listed_and_added(client, mailbox) -> None:
    listed = client.get("/api/calendar/outlook").json()
    assert listed["available"] is True
    assert [(c["name"], c["default"], c["added"]) for c in listed["calendars"]] == [
        ("Calendar", True, False), ("Team holidays", False, False)]
    main = listed["calendars"][0]
    added = client.post("/api/calendar/calendars", json={"kind": "outlook", "storeId": main["storeId"], "folderId": main["id"]}).json()
    source = added["calendars"][0]
    assert source["kind"] == "outlook" and source["name"] == "morgan.lee@contoso.example" and source["readOnly"] is False
    assert source["url"] == "" and source["lastError"] is None
    assert client.get("/api/calendar/outlook").json()["calendars"][0]["added"] is True
    again = client.post("/api/calendar/calendars", json={"kind": "outlook", "storeId": main["storeId"], "folderId": main["id"]})
    assert again.status_code == 400 and "already added" in again.json()["error"]["message"]


def test_off_windows_the_list_says_why(client) -> None:
    outlookbridge.use(outlookbridge.OutlookBridge())
    try:
        listed = client.get("/api/calendar/outlook").json()
    finally:
        outlookbridge.use(None)
    if listed["available"] is False:
        assert listed["calendars"] == [] and listed["reason"]


def test_the_week_shows_each_occurrence_and_all_day_dates(client, work) -> None:
    events = week(client)
    standups = titled(events, "Team standup")
    assert [dt.datetime.fromtimestamp(e["startAt"] / 1000).day for e in standups] == [23, 24, 25, 27]
    first = standups[0]
    assert first["repeats"] and first["occurrenceAt"] == first["startAt"] and first["kind"] == "outlook"
    assert first["mine"] is False and first["organizer"]["address"] == "priya.raman@contoso.example"
    review = titled(events, "Design review")[0]
    assert review["mine"] is True and not review["repeats"] and review["location"] == "Room 4"
    assert [a["address"] for a in review["attendees"]][:2] == ["priya.raman@contoso.example", "daniel.okafor@contoso.example"]
    berlin = titled(week(client, ms(2026, 12, 7), ms(2026, 12, 10)), "Berlin office")[0]
    assert berlin["allDay"] and berlin["startAt"] == utc_day(2026, 12, 8) and berlin["endAt"] == utc_day(2026, 12, 9)


def test_adding_events_goes_to_outlook(client, mailbox, work) -> None:
    made = client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Lunch with Lena",
                                                     "startAt": ms(2026, 11, 24, 12), "endAt": ms(2026, 11, 24, 13)})
    assert made.status_code == 200, made.text
    assert mailbox.find_appointment("Lunch with Lena").Start == dt.datetime(2026, 11, 24, 12)
    assert titled(week(client), "Lunch with Lena")[0]["id"] == made.json()["event"]["id"]
    assert mailbox.invites == []
    meeting = client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Budget sync",
                                                        "startAt": ms(2026, 11, 25, 14), "endAt": ms(2026, 11, 25, 15),
                                                        "attendees": ["Priya Raman <priya.raman@contoso.example>"]})
    assert meeting.status_code == 200 and mailbox.invites == [("Budget sync", 1, ["priya.raman@contoso.example"])]
    day_off = client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Day off", "allDay": True,
                                                        "startAt": utc_day(2026, 11, 26), "endAt": utc_day(2026, 11, 27)})
    item = mailbox.find_appointment("Day off")
    assert item.AllDayEvent and item.Start == dt.datetime(2026, 11, 26) and item.End == dt.datetime(2026, 11, 27)
    assert day_off.json()["event"]["startAt"] == utc_day(2026, 11, 26)
    repeating = client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Gym", "rrule": "FREQ=WEEKLY",
                                                           "startAt": ms(2026, 11, 24, 7), "endAt": ms(2026, 11, 24, 8)})
    assert repeating.status_code == 400 and "in Outlook" in repeating.json()["error"]["message"]


def test_changing_your_own_events_and_one_occurrence(client, mailbox, work) -> None:
    review = titled(week(client), "Design review")[0]
    moved = client.patch(f"/api/calendar/events/{review['id']}", json={"startAt": ms(2026, 11, 27, 15), "endAt": ms(2026, 11, 27, 16)})
    assert moved.status_code == 200, moved.text
    assert mailbox.find_appointment("Design review").Start == dt.datetime(2026, 11, 27, 15)
    assert mailbox.invites[-1][0] == "Design review", "the attendees get the update"
    assert titled(week(client), "Design review")[0]["startAt"] == ms(2026, 11, 27, 15)
    resized = client.patch(f"/api/calendar/events/{titled(week(client), 'Design review')[0]['id']}", json={"endAt": ms(2026, 11, 27, 17)})
    assert resized.status_code == 200 and mailbox.find_appointment("Design review").End == dt.datetime(2026, 11, 27, 17)

    client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Gym", "startAt": ms(2026, 11, 2, 7), "endAt": ms(2026, 11, 2, 8)})
    mailbox.find_appointment("Gym").repeat(kind=fake_outlook.OL_WEEKLY)
    client.post(f"/api/calendar/calendars/{work['id']}/refresh")
    gym = titled(week(client), "Gym")[0]
    assert gym["repeats"] and gym["occurrenceAt"] == ms(2026, 11, 23, 7)
    one = client.patch(f"/api/calendar/events/{gym['id']}", json={"scope": "occurrence", "startAt": ms(2026, 11, 23, 18),
                                                                 "endAt": ms(2026, 11, 23, 19), "location": "Basement"})
    assert one.status_code == 200, one.text
    after = titled(week(client), "Gym")
    assert [(e["startAt"], e["location"]) for e in after] == [(ms(2026, 11, 23, 18), "Basement")]
    later = titled(week(client, ms(2026, 11, 30), ms(2026, 12, 7)), "Gym")
    assert [e["startAt"] for e in later] == [ms(2026, 11, 30, 7)], "the rest of the series stays"
    series = client.patch(f"/api/calendar/events/{later[0]['id']}", json={"scope": "series", "startAt": ms(2026, 11, 30, 6)})
    assert series.status_code == 400 and "whole series in Outlook" in series.json()["error"]["message"]
    renamed = client.patch(f"/api/calendar/events/{later[0]['id']}", json={"scope": "series", "title": "Gym class"})
    assert renamed.status_code == 200
    assert mailbox.find_appointment("Gym class") is not None


def test_a_meeting_someone_else_sent_is_theirs(client, work) -> None:
    standup = titled(week(client), "Team standup")[0]
    answer = client.patch(f"/api/calendar/events/{standup['id']}", json={"scope": "occurrence", "title": "Mine"})
    assert answer.status_code == 400 and "Priya Raman sent this invite" in answer.json()["error"]["message"]


def test_deleting_cancels_your_meeting_and_skips_one_occurrence(client, mailbox, work) -> None:
    review = titled(week(client), "Design review")[0]
    gone = client.delete(f"/api/calendar/events/{review['id']}").json()
    assert gone["cancelled"] is True and mailbox.invites[-1][:2] == ("Design review", 5)
    standup = titled(week(client), "Team standup")[1]
    skipped = client.delete(f"/api/calendar/events/{standup['id']}", params={"scope": "occurrence"}).json()
    assert skipped == {"ok": True, "title": "Team standup", "skipped": True, "cancelled": False}
    events = week(client)
    assert titled(events, "Design review") == [] and len(titled(events, "Team standup")) == 3


def test_a_meeting_note_stays_when_the_occurrence_moves(client, mailbox, work, env) -> None:
    vault = env["home"] / "Vault"
    (vault / ".obsidian").mkdir(parents=True)
    db = SessionLocal()
    try:
        set_pref(db, "vaultPath", str(vault))
        db.commit()
    finally:
        db.close()
    client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Gym", "startAt": ms(2026, 11, 2, 7), "endAt": ms(2026, 11, 2, 8)})
    mailbox.find_appointment("Gym").repeat(kind=fake_outlook.OL_WEEKLY)
    client.post(f"/api/calendar/calendars/{work['id']}/refresh")
    gym = titled(week(client), "Gym")[0]
    note = client.post(f"/api/calendar/events/{gym['id']}/note", json={"occurrenceAt": gym["occurrenceAt"]}).json()
    assert note["created"] and (vault / note["path"]).exists()
    client.patch(f"/api/calendar/events/{gym['id']}", json={"scope": "occurrence", "startAt": ms(2026, 11, 23, 18), "endAt": ms(2026, 11, 23, 19)})
    moved = titled(week(client), "Gym")[0]
    assert moved["startAt"] == ms(2026, 11, 23, 18) and moved["note"] == note["path"]


def test_outlook_going_away_is_noted_on_the_calendar(client, mailbox, work, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise outlookbridge.OutlookError(outlookbridge.NOT_REACHABLE)

    monkeypatch.setattr(outlookcalsync.outlookcalendar, "events", broken)
    answer = client.post(f"/api/calendar/calendars/{work['id']}/refresh")
    assert answer.status_code >= 400
    source = next(c for c in client.get("/api/calendar/calendars").json()["calendars"] if c["id"] == work["id"])
    assert source["lastError"] == outlookbridge.NOT_REACHABLE
    assert len(titled(week(client), "Team standup")) == 4, "the copy stays until Outlook answers again"


def test_chat_asks_before_telling_attendees(client, mailbox, work) -> None:
    db = SessionLocal()
    try:
        set_pref(db, "model", {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "m"})
        db.commit()
        session_id = chat.create_session(db).id
    finally:
        db.close()
    review = titled(week(client), "Design review")[0]
    fake = FakeModel([[("call", "calendar_edit", {"id": review["id"], "location": "Room 5"})], [("text", "Done.")]])

    async def go() -> list[dict]:
        events = []
        async for event in chat.run_turn(session_id, "Move the review to room 5", transport=fake.transport):
            events.append(event)
            if event["type"] == "confirm":
                chat.answer_confirm(event["id"], True)
        return events

    events = asyncio.run(go())
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Change this event and tell 3 people?"
    assert "Outlook sends them the update." in confirm["detail"]
    assert mailbox.find_appointment("Design review").Location == "Room 5"


def test_the_page_sends_every_field_and_only_real_changes_count(client, mailbox, work) -> None:
    # The page's editor sends the times, an empty repeat and every text field.
    client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Gym", "startAt": ms(2026, 11, 2, 7), "endAt": ms(2026, 11, 2, 8)})
    mailbox.find_appointment("Gym").repeat(kind=fake_outlook.OL_WEEKLY)
    client.post(f"/api/calendar/calendars/{work['id']}/refresh")
    gym = titled(week(client), "Gym")[0]
    page = {"title": "Gym class", "location": "", "description": "", "rrule": "", "allDay": False, "tz": "Europe/Stockholm",
            "startAt": gym["startAt"], "endAt": gym["endAt"], "scope": "series"}
    answer = client.patch(f"/api/calendar/events/{gym['id']}", json=page)
    assert answer.status_code == 200, answer.text
    assert [e["title"] for e in titled(week(client, ms(2026, 11, 30), ms(2026, 12, 7)), "Gym class")] == ["Gym class"]
    assert mailbox.find_appointment("Gym class").Start == dt.datetime(2026, 11, 2, 7), "the series did not move"
