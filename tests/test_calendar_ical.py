"""iCalendar reading and writing, and repeating events."""

from __future__ import annotations

import datetime as dt

from src import ical, recurrence

DAY = 86_400_000


def ms(*parts: int, tz: dt.tzinfo = dt.UTC) -> int:
    return int(dt.datetime(*parts, tzinfo=tz).timestamp() * 1000)


FILE = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-WR-CALNAME:Team\r\n"
    "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\nBEGIN:STANDARD\r\nDTSTART:19701025T030000\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n"
    "BEGIN:VEVENT\r\nUID:a@x.example\r\nDTSTART;TZID=Europe/Berlin:20261127T150000\r\nDTEND;TZID=Europe/Berlin:20261127T160000\r\n"
    "SUMMARY:Q3 summary\\, with leadership\r\nLOCATION:Room 3\r\nDESCRIPTION:Agenda:\\nNumbers\r\nURL:https://meet.example/q3\r\n"
    "ORGANIZER;CN=Lena Berg:mailto:lena@nordvik.example\r\n"
    "ATTENDEE;CN=\"Haddad, Omar\";PARTSTAT=ACCEPTED;ROLE=REQ-PARTICIPANT:mailto:omar@nordvik.example\r\n"
    "ATTENDEE;ROLE=OPT-PARTICIPANT;PARTSTAT=TENTATIVE:mailto:priya@nordvik.example\r\n"
    "ATTENDEE;CUTYPE=ROOM;CN=Room 3:mailto:room3@nordvik.example\r\n"
    "BEGIN:VALARM\r\nTRIGGER:-PT15M\r\nDTSTART:20000101T000000Z\r\nEND:VALARM\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:b@x.example\r\nDTSTART;VALUE=DATE:20261224\r\nDTEND;VALUE=DATE:20261227\r\nSUMMARY:Office closed\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nDTSTART:20261201T090000Z\r\nDURATION:PT1H30M\r\nSUMMARY:No uid\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:broken\r\nDTSTART:not-a-date\r\nSUMMARY:Broken\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def test_a_calendar_file_reads_with_people_places_and_links() -> None:
    events = {e.title: e for e in ical.parse_events(FILE)}
    q3 = events["Q3 summary, with leadership"]
    assert q3.start_at == ms(2026, 11, 27, 14) and q3.end_at == ms(2026, 11, 27, 15)
    assert q3.tzid == "Europe/Berlin" and not q3.all_day
    assert q3.location == "Room 3" and q3.description == "Agenda:\nNumbers" and q3.url == "https://meet.example/q3"
    assert q3.organizer == {"name": "Lena Berg", "address": "lena@nordvik.example"}
    assert [(a["name"], a["address"], a["kind"], a["response"]) for a in q3.attendees] == [
        ("Haddad, Omar", "omar@nordvik.example", "required", "accepted"),
        ("", "priya@nordvik.example", "optional", "tentative"),
        ("Room 3", "room3@nordvik.example", "resource", "none"),
    ]
    assert ical.calendar_name(FILE) == "Team"


def test_an_all_day_event_is_a_date_and_a_broken_one_is_skipped() -> None:
    events = {e.title: e for e in ical.parse_events(FILE)}
    closed = events["Office closed"]
    assert closed.all_day and closed.start_at == ms(2026, 12, 24) and closed.end_at == ms(2026, 12, 27)
    assert "Broken" not in events


def test_duration_and_a_stable_uid_for_events_without_one() -> None:
    first = {e.title: e for e in ical.parse_events(FILE)}["No uid"]
    again = {e.title: e for e in ical.parse_events(FILE)}["No uid"]
    assert first.end_at - first.start_at == 90 * 60_000
    assert first.uid and first.uid == again.uid


def test_windows_zone_names_are_understood() -> None:
    text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:w\r\nDTSTART;TZID=W. Europe Standard Time:20260115T090000\r\n"
            "SUMMARY:Outlook\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    event = ical.parse_events(text)[0]
    assert event.tzid == "Europe/Berlin" and event.start_at == ms(2026, 1, 15, 8)


def test_what_is_written_reads_back_the_same() -> None:
    original = [e for e in ical.parse_events(FILE) if e.uid in ("a@x.example", "b@x.example")]
    text = ical.write_events(original, name="Team")
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    back = {e.uid: e for e in ical.parse_events(text)}
    for event in original:
        copy = back[event.uid]
        assert (copy.title, copy.start_at, copy.end_at, copy.all_day, copy.location, copy.description, copy.url) == (
            event.title, event.start_at, event.end_at, event.all_day, event.location, event.description, event.url)
        assert [a["address"] for a in copy.attendees] == [a["address"] for a in event.attendees]
        assert [a["response"] for a in copy.attendees] == [a["response"] for a in event.attendees]
        assert copy.organizer == event.organizer
    assert "PRODID:-//Project Athena//Calendar//EN" in text


def test_a_repeating_event_with_a_zone_keeps_it_when_written() -> None:
    event = ical.VEvent(uid="r", title="Standup", start_at=ms(2026, 11, 2, 8), end_at=ms(2026, 11, 2, 8, 15),
                        tzid="Europe/Berlin", rrule="FREQ=WEEKLY", exdates=[ms(2026, 11, 9, 8)])
    text = ical.write_events([event])
    assert "DTSTART;TZID=Europe/Berlin:20261102T090000" in text and "EXDATE:20261109T080000Z" in text
    back = ical.parse_events(text)[0]
    assert back.start_at == event.start_at and back.exdates == event.exdates and back.rrule == "FREQ=WEEKLY"


def test_a_changed_occurrence_is_read_and_written_with_recurrence_id() -> None:
    master = ical.VEvent(uid="s", title="Sync", start_at=ms(2026, 11, 2, 9), end_at=ms(2026, 11, 2, 10), rrule="FREQ=DAILY")
    moved = ical.VEvent(uid="s", title="Sync (late)", start_at=ms(2026, 11, 3, 11), end_at=ms(2026, 11, 3, 12),
                        recurrence_at=ms(2026, 11, 3, 9))
    back = ical.parse_events(ical.write_events([master, moved]))
    assert [e.recurrence_at for e in back] == [None, ms(2026, 11, 3, 9)]
    assert "RRULE" not in ical.write_events([moved])


# Repeats.


def test_no_rule_is_one_occurrence_inside_the_window() -> None:
    assert recurrence.occurrences(100, "", window_start=0, window_end=200) == [100]
    assert recurrence.occurrences(300, "", window_start=0, window_end=200) == []


def test_weekly_on_several_days_in_order_and_skipped_weeks_stay_skipped() -> None:
    start = ms(2026, 11, 2, 9)  # a Monday
    got = recurrence.occurrences(start, "FREQ=WEEKLY;BYDAY=MO,WE", window_start=start, window_end=start + 14 * DAY,
                                 exdates=[start + 7 * DAY])
    assert got == [start, start + 2 * DAY, start + 9 * DAY]


def test_count_is_counted_from_the_start_of_the_series() -> None:
    start = ms(2026, 11, 2, 9)
    got = recurrence.occurrences(start, "FREQ=DAILY;COUNT=5", window_start=start + 3 * DAY, window_end=start + 30 * DAY)
    assert got == [start + 3 * DAY, start + 4 * DAY]


def test_until_and_interval() -> None:
    start = ms(2026, 11, 2, 9)
    got = recurrence.occurrences(start, "FREQ=WEEKLY;INTERVAL=2;UNTIL=20261201T000000Z", window_start=start, window_end=start + 60 * DAY)
    assert got == [start, start + 14 * DAY, start + 28 * DAY]


def test_monthly_rules() -> None:
    start = ms(2026, 1, 31, 9)
    clamped = recurrence.occurrences(start, "FREQ=MONTHLY", window_start=start, window_end=ms(2026, 4, 1))
    assert clamped == [start, ms(2026, 2, 28, 9), ms(2026, 3, 31, 9)]
    second_friday = recurrence.occurrences(ms(2026, 1, 9, 9), "FREQ=MONTHLY;BYDAY=2FR", window_start=0, window_end=ms(2026, 3, 31))
    assert second_friday == [ms(2026, 1, 9, 9), ms(2026, 2, 13, 9), ms(2026, 3, 13, 9)]
    fifteenth = recurrence.occurrences(ms(2026, 1, 1, 9), "FREQ=MONTHLY;BYMONTHDAY=15", window_start=0, window_end=ms(2026, 3, 1))
    assert fifteenth == [ms(2026, 1, 15, 9), ms(2026, 2, 15, 9)]


def test_a_zoned_series_keeps_its_wall_clock_time_across_daylight_saving() -> None:
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    start = ms(2026, 10, 19, 9, tz=berlin)  # a Monday, summer time
    got = recurrence.occurrences(start, "FREQ=WEEKLY", window_start=start, window_end=start + 15 * DAY, tz="Europe/Berlin")
    assert [dt.datetime.fromtimestamp(t / 1000, berlin).hour for t in got] == [9, 9, 9]
    assert got[2] - got[1] == 7 * DAY and got[1] - got[0] == 7 * DAY + 3_600_000


def test_a_nonsense_rule_shows_the_event_once_and_a_wide_window_stays_bounded() -> None:
    assert recurrence.occurrences(100, "FREQ=SOMETIMES", window_start=0, window_end=200) == [100]
    many = recurrence.occurrences(0, "FREQ=DAILY", window_start=0, window_end=100 * 365 * DAY)
    assert len(many) < recurrence.MAX_OCCURRENCES


def test_rules_read_as_words() -> None:
    assert recurrence.describe("FREQ=WEEKLY;BYDAY=MO,WE") == "Every week on Monday, Wednesday"
    assert recurrence.describe("FREQ=WEEKLY;INTERVAL=2") == "Every 2 weeks"
    assert recurrence.describe("FREQ=DAILY;COUNT=3") == "Every day, 3 times"
    assert recurrence.describe("FREQ=MONTHLY;UNTIL=20270115") == "Every month, until Jan 15, 2027"
