"""Outlook calendars through the bridge, against the stand-in Outlook."""

from __future__ import annotations

import datetime as dt

import pytest

from src import outlookbridge, outlookcalendar
from src.outlookbridge import OutlookBridge, OutlookError
from tests import fake_outlook


def ms(*parts: int) -> int:
    return int(dt.datetime(*parts).timestamp() * 1000)


@pytest.fixture
def mailbox() -> fake_outlook.Mailbox:
    return fake_outlook.seed()


@pytest.fixture
def bridge(mailbox, tmp_path):
    outlookbridge.DATE_FORM.update(checked=False, form=None)
    made = OutlookBridge(lambda: fake_outlook.Application(mailbox), temp_root=lambda: tmp_path / "temp")
    yield made
    made.close()
    outlookbridge.DATE_FORM.update(checked=False, form=None)
    fake_outlook.REGION["dates"] = "us"


@pytest.fixture
def work(bridge) -> dict:
    return next(c for c in outlookcalendar.calendars(bridge) if c["default"])


def week(bridge, calendar: dict) -> list[dict]:
    return outlookcalendar.events(bridge, calendar["storeId"], calendar["id"], ms(2026, 11, 23), ms(2026, 11, 30))


def test_calendars_are_listed_with_the_default_first(bridge) -> None:
    found = outlookcalendar.calendars(bridge)
    assert [(c["name"], c["path"], c["default"]) for c in found] == [
        ("Calendar", "Calendar", True), ("Team holidays", "Calendar/Team holidays", False)]
    assert found[0]["store"] == "morgan.lee@contoso.example"


def test_a_week_has_each_occurrence_and_skips_the_deleted_one(bridge, work) -> None:
    events = week(bridge, work)
    standups = [e for e in events if e["title"] == "Team standup"]
    days = [dt.datetime.fromtimestamp(e["startMs"] / 1000) for e in standups]
    assert [d.day for d in days] == [23, 24, 25, 27], "the 26th was deleted"
    assert days[2].strftime("%H:%M") == "09:30", "the 25th was moved"
    first = standups[0]
    assert first["recurring"] and first["occurrence"] and first["id"] == f"{first['entryId']}:{first['startMs']}"
    assert len({e["id"] for e in standups}) == 4 and len({e["entryId"] for e in standups}) == 1
    assert first["meeting"] and not first["mine"] and first["organizer"] == {"name": "Priya Raman", "address": "priya.raman@contoso.example"}
    assert {a["address"] for a in first["attendees"]} >= {"daniel.okafor@contoso.example", "sam.whitfield@contoso.example"}


def test_single_events_meetings_and_private_ones(bridge, work) -> None:
    review = next(e for e in week(bridge, work) if e["title"] == "Design review")
    assert review["id"] == review["entryId"] and not review["recurring"]
    assert review["mine"] and review["meeting"] and review["location"] == "Room 4"
    assert [(a["address"], a["kind"]) for a in review["attendees"]] == [
        ("priya.raman@contoso.example", "required"), ("daniel.okafor@contoso.example", "required"),
        ("sam.whitfield@contoso.example", "optional")]
    assert review["description"] == "Walk through the new onboarding screens."
    later = outlookcalendar.events(bridge, work["storeId"], work["id"], ms(2026, 11, 30), ms(2026, 12, 10))
    dentist = next(e for e in later if e["title"] == "Dentist")
    assert dentist["private"] and not dentist["meeting"] and dentist["attendees"] == [] and dentist["organizer"] is None
    berlin = next(e for e in later if e["title"] == "Berlin office")
    assert berlin["allDay"] and berlin["busy"] == "away"
    assert berlin["endMs"] - berlin["startMs"] == 24 * 3600 * 1000


def test_reading_asks_outlook_for_the_window_only(bridge, mailbox, work) -> None:
    week(bridge, work)
    asked = [q for q in mailbox.restricts if q.startswith("[Start]")]
    assert asked == ["[Start] < '11/30/2026 12:00 AM' AND [End] > '11/23/2026 12:00 AM'"]


def test_a_swedish_outlook_gets_iso_dates(bridge, mailbox, work) -> None:
    fake_outlook.REGION["dates"] = "sv"
    assert [e["title"] for e in week(bridge, work)].count("Team standup") == 4
    assert mailbox.restricts[-1] == "[Start] < '2026-11-30 00:00' AND [End] > '2026-11-23 00:00'"


def test_without_a_date_filter_the_calendar_is_walked(bridge, work) -> None:
    outlookbridge.DATE_FORM.update(checked=True, form=None)
    events = week(bridge, work)
    assert sorted(e["title"] for e in events) == ["Design review"] + ["Team standup"] * 4


def test_adding_an_event_and_a_meeting(bridge, mailbox, work) -> None:
    lunch = outlookcalendar.add_event(bridge, work["storeId"], work["id"], {
        "title": "Lunch with Lena", "startMs": ms(2026, 11, 24, 12), "endMs": ms(2026, 11, 24, 13), "location": "Pine Street"})
    assert lunch["title"] == "Lunch with Lena" and not lunch["meeting"] and mailbox.invites == []
    sync = outlookcalendar.add_event(bridge, work["storeId"], work["id"], {
        "title": "Budget sync", "startMs": ms(2026, 11, 25, 14), "endMs": ms(2026, 11, 25, 14, 30),
        "attendees": ["priya.raman@contoso.example"]})
    assert sync["meeting"] and sync["mine"]
    assert mailbox.invites == [("Budget sync", 1, ["priya.raman@contoso.example"])]
    titles = [e["title"] for e in week(bridge, work)]
    assert "Lunch with Lena" in titles and "Budget sync" in titles
    holidays = next(c for c in outlookcalendar.calendars(bridge) if not c["default"])
    outlookcalendar.add_event(bridge, holidays["storeId"], holidays["id"], {
        "title": "Team day", "startMs": ms(2026, 11, 26), "endMs": ms(2026, 11, 27), "allDay": True})
    assert [e["title"] for e in week(bridge, holidays)] == ["Team day"]


def test_editing_one_occurrence_and_a_whole_event(bridge, mailbox, work) -> None:
    review = next(e for e in week(bridge, work) if e["title"] == "Design review")
    moved = outlookcalendar.edit_event(bridge, work["storeId"], review["entryId"], {"startMs": ms(2026, 11, 27, 15)})
    assert moved["startMs"] == ms(2026, 11, 27, 15) and moved["endMs"] == ms(2026, 11, 27, 16), "the length is kept"
    assert mailbox.invites[-1][0] == "Design review", "attendees get the update"
    holidays = next(c for c in outlookcalendar.calendars(bridge) if not c["default"])
    gym = outlookcalendar.add_event(bridge, holidays["storeId"], holidays["id"], {
        "title": "Gym", "startMs": ms(2026, 11, 2, 7), "endMs": ms(2026, 11, 2, 8)})
    series = mailbox.find_appointment("Gym")
    series.repeat(kind=fake_outlook.OL_WEEKLY)
    one = next(e for e in week(bridge, holidays) if e["title"] == "Gym")
    changed = outlookcalendar.edit_event(bridge, holidays["storeId"], gym["entryId"], {"title": "Gym, short",
                                         "endMs": ms(2026, 11, 23, 7, 30)}, occurrence_ms=one["startMs"])
    assert changed["title"] == "Gym, short" and changed["occurrence"]
    after = [e for e in week(bridge, holidays) if e["title"].startswith("Gym")]
    assert [(e["title"], e["endMs"]) for e in after] == [("Gym, short", ms(2026, 11, 23, 7, 30))]
    again = outlookcalendar.edit_event(bridge, holidays["storeId"], gym["entryId"], {"location": "Basement"},
                                       occurrence_ms=after[0]["startMs"])
    assert again["location"] == "Basement", "an occurrence changed once is found again"
    with pytest.raises(OutlookError, match="one occurrence"):
        outlookcalendar.edit_event(bridge, holidays["storeId"], gym["entryId"], {"startMs": ms(2026, 11, 2, 6)})


def test_a_moved_occurrence_is_found_by_its_new_start(bridge, mailbox, work) -> None:
    gym = outlookcalendar.add_event(bridge, work["storeId"], work["id"], {
        "title": "Gym", "startMs": ms(2026, 11, 2, 7), "endMs": ms(2026, 11, 2, 8)})
    mailbox.find_appointment("Gym").repeat(kind=fake_outlook.OL_WEEKLY)
    monday = next(e for e in week(bridge, work) if e["title"] == "Gym")
    moved = outlookcalendar.edit_event(bridge, work["storeId"], gym["entryId"], {"startMs": ms(2026, 11, 23, 18)},
                                       occurrence_ms=monday["startMs"])
    assert moved["startMs"] == ms(2026, 11, 23, 18) and moved["endMs"] == ms(2026, 11, 23, 19)
    changed = outlookcalendar.edit_event(bridge, work["storeId"], gym["entryId"], {"location": "Room 2"},
                                         occurrence_ms=moved["startMs"])
    assert changed["location"] == "Room 2" and changed["startMs"] == ms(2026, 11, 23, 18)
    assert [e["startMs"] for e in week(bridge, work) if e["title"] == "Gym"] == [ms(2026, 11, 23, 18)]


def test_a_meeting_someone_else_organizes_cannot_be_changed(bridge, work) -> None:
    standup = next(e for e in week(bridge, work) if e["title"] == "Team standup")
    with pytest.raises(OutlookError, match="This meeting belongs to Priya Raman"):
        outlookcalendar.edit_event(bridge, work["storeId"], standup["entryId"], {"title": "Mine now"},
                                   occurrence_ms=standup["startMs"])


def test_deleting_cancels_your_own_meeting_and_removes_one_occurrence(bridge, mailbox, work) -> None:
    review = next(e for e in week(bridge, work) if e["title"] == "Design review")
    assert outlookcalendar.delete_event(bridge, work["storeId"], review["entryId"]) == {"cancelled": True}
    assert mailbox.invites[-1] == ("Design review", 5, ["priya.raman@contoso.example", "daniel.okafor@contoso.example",
                                                        "sam.whitfield@contoso.example"])
    standup = next(e for e in week(bridge, work) if e["title"] == "Team standup")
    assert outlookcalendar.delete_event(bridge, work["storeId"], standup["entryId"], occurrence_ms=standup["startMs"]) == {"cancelled": False}
    titles = [e["title"] for e in week(bridge, work)]
    assert "Design review" not in titles and titles.count("Team standup") == 3


def test_odd_input_is_a_sentence(bridge, work) -> None:
    with pytest.raises(OutlookError, match="end after it starts"):
        outlookcalendar.add_event(bridge, work["storeId"], work["id"], {"title": "x", "startMs": ms(2026, 11, 24, 12),
                                                                        "endMs": ms(2026, 11, 24, 11)})
    with pytest.raises(OutlookError, match="not in Outlook any more"):
        outlookcalendar.events(bridge, work["storeId"], "nope", ms(2026, 11, 23), ms(2026, 11, 30))
