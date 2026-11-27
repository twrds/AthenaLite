"""The chat's calendar tools: offered once a calendar exists; reading and
plain changes run in Auto; an event with people and any delete wait for the
OK card, which names the event, its time and the people."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import pytest

from core.database import CalendarEvent, SessionLocal, set_pref
from src import calendarservice, chat
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "m"}
HOUR = 3_600_000


def local_ms(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).timestamp() * 1000)


@pytest.fixture
def session(env):
    db = SessionLocal()
    try:
        set_pref(db, "model", LOCAL)
        db.commit()
        return chat.create_session(db).id
    finally:
        db.close()


@pytest.fixture
def calendar(session):
    db = SessionLocal()
    try:
        source = calendarservice.add_local(db, "Work")
        calendarservice.create_event(db, {"sourceId": source.id, "title": "Supplier review", "startAt": local_ms("2026-11-30 13:00"),
                                          "endAt": local_ms("2026-11-30 14:00"), "location": "Room 2"})
        calendarservice.create_event(db, {"sourceId": source.id, "title": "Budget 2027", "startAt": local_ms("2026-12-01 14:00"),
                                          "attendees": ["Tom Weller <tom@nordvik.example>"]})
        return source.id
    finally:
        db.close()


def run(session_id: str, fake: FakeModel, answer: bool | None = None, mode: str = "auto") -> list[dict[str, Any]]:
    async def go() -> list[dict[str, Any]]:
        events = []
        async for event in chat.run_turn(session_id, "Do the calendar", transport=fake.transport, mode=mode):
            events.append(event)
            if event["type"] == "confirm" and answer is not None:
                chat.answer_confirm(event["id"], answer)
        return events

    return asyncio.run(go())


def titles() -> list[str]:
    db = SessionLocal()
    try:
        return sorted(r.title for r in db.query(CalendarEvent).all())
    finally:
        db.close()


def event_id(title: str) -> str:
    db = SessionLocal()
    try:
        return db.query(CalendarEvent).filter_by(title=title).one().id
    finally:
        db.close()


def test_the_tools_are_offered_only_once_a_calendar_exists(session) -> None:
    fake = FakeModel([[("text", "Ok")]])
    run(session, fake)
    names = {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}
    assert not any(n.startswith("calendar_") for n in names)
    db = SessionLocal()
    try:
        calendarservice.add_local(db)
    finally:
        db.close()
    fake = FakeModel([[("text", "Ok")]])
    run(session, fake)
    names = {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}
    assert {"calendar_agenda", "calendar_search", "calendar_add", "calendar_edit"} <= names


def test_reading_the_agenda_and_searching(session, calendar) -> None:
    fake = FakeModel([
        [("call", "calendar_agenda", {"start": "2026-11-30", "end": "2026-12-01"})],
        [("call", "calendar_search", {"query": "budget"})],
        [("text", "Done.")],
    ])
    events = run(session, fake)
    assert not [e for e in events if e["type"] == "confirm"]
    agenda = fake.requests[1]["body"]["messages"][-1]["content"]
    assert "2 events from 2026-11-30 to 2026-12-01" in agenda and "Supplier review" in agenda and "at Room 2" in agenda
    assert f"id {event_id('Supplier review')}" in agenda and "Mon, Nov 30, 2026, 13:00 to 14:00" in agenda
    found = fake.requests[2]["body"]["messages"][-1]["content"]
    assert "Budget 2027" in found and "tom@nordvik.example" in found and "Supplier review" not in found


def test_adding_an_event_without_people_runs_in_auto(session, calendar) -> None:
    fake = FakeModel([[("call", "calendar_add", {"title": "Dentist", "start": "2026-12-02 08:30", "duration_minutes": 45})],
                      [("text", "Added.")]])
    events = run(session, fake)
    assert not [e for e in events if e["type"] == "confirm"]
    assert "Dentist" in titles()
    db = SessionLocal()
    try:
        row = db.query(CalendarEvent).filter_by(title="Dentist").one()
        assert row.start_at == local_ms("2026-12-02 08:30") and row.end_at - row.start_at == 45 * 60_000
    finally:
        db.close()
    step = [e for e in events if e["type"] == "step" and e["status"] == "done"][0]
    assert step["label"].startswith('Added "Dentist" to the calendar')


def test_an_event_with_people_waits_for_the_ok_card(session, calendar) -> None:
    call = [("call", "calendar_add", {"title": "Q3 summary", "start": "2026-12-03 15:00", "end": "2026-12-03 16:00",
                                      "attendees": ["lena@nordvik.example", "omar@nordvik.example"]})]
    events = run(session, FakeModel([call, [("text", "Not added.")]]), answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Add this event and invite 2 people?"
    assert "Q3 summary" in confirm["detail"] and "Thu, Dec 3, 2026, 15:00 to 16:00" in confirm["detail"]
    assert "lena@nordvik.example, omar@nordvik.example" in confirm["detail"] and "no invites are sent" in confirm["detail"]
    assert "Q3 summary" not in titles()
    run(session, FakeModel([call, [("text", "Added.")]]), answer=True)
    assert "Q3 summary" in titles()


def test_a_delete_always_asks_and_names_the_event(session, calendar) -> None:
    target = event_id("Supplier review")
    call = [("call", "calendar_edit", {"id": target, "delete": True})]
    events = run(session, FakeModel([call, [("text", "Kept.")]]), answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Delete this event?" and "Supplier review" in confirm["detail"] and "13:00" in confirm["detail"]
    assert "Supplier review" in titles()
    run(session, FakeModel([call, [("text", "Deleted.")]]), answer=True)
    assert "Supplier review" not in titles()


def test_changing_an_event_with_people_asks_and_one_without_runs(session, calendar) -> None:
    budget = event_id("Budget 2027")
    events = run(session, FakeModel([[("call", "calendar_edit", {"id": budget, "start": "2026-12-01 15:00"})], [("text", "Ok")]]), answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Change this event and tell 1 person?" and "tom@nordvik.example" in confirm["detail"]
    assert "New time: Tue, Dec 1, 2026, 15:00" in confirm["detail"]
    review = event_id("Supplier review")
    events = run(session, FakeModel([[("call", "calendar_edit", {"id": review, "title": "Supplier review (short)"})], [("text", "Ok")]]))
    assert not [e for e in events if e["type"] == "confirm"]
    assert "Supplier review (short)" in titles()


def test_ask_first_mode_asks_for_every_change(session, calendar) -> None:
    events = run(session, FakeModel([[("call", "calendar_add", {"title": "Gym", "start": "2026-12-04 07:00"})], [("text", "Ok")]]),
                 answer=False, mode="ask")
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Add this event?" and "Gym" in confirm["detail"]
    assert "Gym" not in titles()


def test_repeats_and_whole_days(session, calendar) -> None:
    run(session, FakeModel([[("call", "calendar_add", {"title": "Offsite", "start": "2026-12-07", "end": "2026-12-08"})],
                            [("call", "calendar_add", {"title": "Standup", "start": "2026-12-07 09:00", "repeat": "weekly"})],
                            [("text", "Ok")]]))
    db = SessionLocal()
    try:
        offsite = db.query(CalendarEvent).filter_by(title="Offsite").one()
        assert offsite.all_day and offsite.end_at - offsite.start_at == 2 * 86_400_000
        assert db.query(CalendarEvent).filter_by(title="Standup").one().rrule == "FREQ=WEEKLY"
    finally:
        db.close()


def test_a_bad_id_comes_back_as_a_short_error(session, calendar) -> None:
    fake = FakeModel([[("call", "calendar_edit", {"id": "nope", "title": "x"})], [("text", "Ok")]])
    events = run(session, fake)
    failed = [e for e in events if e["type"] == "step" and e["status"] == "failed"]
    assert failed and "not in the calendar" in fake.requests[1]["body"]["messages"][-1]["content"]
