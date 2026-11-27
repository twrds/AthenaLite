"""CalDAV and calendar links against the stand-in server: adding, reading,
writing back, what waits when the server is away, the network guard, and
the background worker."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from core.database import CalendarEvent, CalendarSource, SessionLocal, set_pref
from core.egress import Guard, NetworkPolicy
from core.exceptions import EgressDenied, InvalidURL
from src import caldav, calendarsync, calendarwork
from tests.fake_caldav_server import LINK, PASSWORD, TEAM, USERNAME, WORK, FakeDav, uid_of

HOST = "https://dav.example"
DAY = 86_400_000
HOUR = 3_600_000


@pytest.fixture
def dav(monkeypatch):
    server = FakeDav()
    monkeypatch.setattr(caldav, "TRANSPORT", server.transport())
    return server


def connect(client, **extra) -> dict:
    answer = client.post("/api/calendar/calendars", json={"address": "dav.example", "username": USERNAME, "password": PASSWORD, **extra})
    assert answer.status_code == 200, answer.text
    return answer.json()


def soon(days: int, hour: int) -> int:
    moment = (dt.datetime.now(dt.UTC) + dt.timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return int(moment.timestamp() * 1000)


def agenda(client) -> list[dict]:
    start = soon(-1, 0)
    return client.get("/api/calendar/agenda", params={"start": start, "end": start + 14 * DAY}).json()["events"]


def test_an_address_without_a_login_asks_for_one(client, dav) -> None:
    answer = client.post("/api/calendar/calendars", json={"address": "dav.example"}).json()
    assert answer["needsLogin"] is True and answer["calendars"] == []


def test_a_caldav_account_adds_its_event_calendars_and_reads_them(client, dav) -> None:
    answer = connect(client)
    names = [(c["name"], c["kind"], c["readOnly"]) for c in answer["calendars"]]
    assert names == [("Work", "caldav", False), ("Team", "caldav", True)]  # not Tasks, not the inbox
    work = answer["calendars"][0]
    assert work["url"] == HOST + WORK and work["username"] == USERNAME and work["passwordSaved"] is True
    assert "password" not in str(answer).lower().replace("passwordsaved", "")
    events = agenda(client)
    titles = {e["title"] for e in events}
    assert {"Standup", "Supplier review", "Team lunch"} <= titles
    review = next(e for e in events if e["title"] == "Supplier review")
    assert review["attendees"][0]["address"] == "lena@nordvik.example" and review["mine"] is True
    lunch = next(e for e in events if e["title"] == "Team lunch")
    assert lunch["readOnly"] is True
    db = SessionLocal()
    try:
        source = db.query(CalendarSource).filter_by(name="Work").one()
        assert source.account_email == "sam@caldav.example" and source.password == PASSWORD
    finally:
        db.close()


def test_a_wrong_password_says_so(client, dav) -> None:
    answer = client.post("/api/calendar/calendars", json={"address": "dav.example", "username": USERNAME, "password": "nope"})
    assert answer.status_code == 401 and "did not accept" in answer.json()["error"]["message"]


def test_the_same_account_twice_is_refused(client, dav) -> None:
    connect(client)
    again = client.post("/api/calendar/calendars", json={"address": "dav.example", "username": USERNAME, "password": PASSWORD})
    assert again.status_code == 400


def test_an_event_made_here_is_written_to_the_server(client, dav) -> None:
    work = connect(client)["calendars"][0]
    made = client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Q3 summary", "startAt": soon(4, 14),
                                                      "endAt": soon(4, 15), "attendees": ["lena@nordvik.example"]}).json()["event"]
    put = [c for c in dav.calls if c[0] == "PUT"][-1]
    assert put[2].get("if-none-match") == "*"
    held = [text for text in dav.held().values() if "Q3 summary" in text]
    assert len(held) == 1 and "ATTENDEE" in held[0] and "ORGANIZER:mailto:sam@caldav.example" in held[0]
    # Changed: written to its own address with the version last seen.
    client.patch(f"/api/calendar/events/{made['id']}", json={"title": "Q3 summary with leadership"})
    put = [c for c in dav.calls if c[0] == "PUT"][-1]
    assert put[2].get("if-match", "").startswith('"v')
    held = [text for text in dav.held().values() if "Q3 summary" in text]
    assert "SUMMARY:Q3 summary with leadership" in held[0] and "SEQUENCE:1" in held[0]
    # Deleted here: deleted there.
    client.delete(f"/api/calendar/events/{made['id']}")
    assert not [text for text in dav.held().values() if "Q3 summary" in text]


def test_a_read_only_calendar_refuses_changes(client, dav) -> None:
    connect(client)
    lunch = next(e for e in agenda(client) if e["title"] == "Team lunch")
    answer = client.patch(f"/api/calendar/events/{lunch['id']}", json={"title": "Long lunch"})
    assert answer.status_code == 400 and "read only" in answer.json()["error"]["message"]
    assert client.delete(f"/api/calendar/events/{lunch['id']}").status_code == 400
    new = client.post("/api/calendar/events", json={"sourceId": lunch["sourceId"], "title": "x", "startAt": soon(2, 9)})
    assert new.status_code == 400


def test_an_invite_from_someone_else_is_theirs_to_change(client, dav) -> None:
    dav.put_direct(WORK, "invite@dav.example", "Vendor call", "20300101T100000Z", "20300101T110000Z",
                   "ORGANIZER;CN=Omar Haddad:mailto:omar@nordvik.example\r\nATTENDEE:mailto:sam@caldav.example\r\n")
    connect(client)
    db = SessionLocal()
    try:
        row = db.query(CalendarEvent).filter_by(title="Vendor call").one()
        event_id = row.id
    finally:
        db.close()
    answer = client.patch(f"/api/calendar/events/{event_id}", json={"startAt": 1})
    assert answer.status_code == 400 and "Omar Haddad sent this invite" in answer.json()["error"]["message"]


def test_a_change_waits_while_the_server_is_away_and_goes_on_the_next_refresh(client, dav) -> None:
    work = connect(client)["calendars"][0]
    dav.refuse = 503
    made = client.post("/api/calendar/events", json={"sourceId": work["id"], "title": "Offline plan", "startAt": soon(5, 10)}).json()["event"]
    assert made["pending"] == "put"
    status = client.get("/api/calendar/calendars").json()["calendars"][0]
    assert "503" in (status["lastError"] or "")
    dav.refuse = None
    report = client.post(f"/api/calendar/calendars/{work['id']}/refresh").json()
    assert report["pushed"] == 1 and report["calendar"]["lastError"] is None
    assert any("Offline plan" in text for text in dav.held().values())
    assert next(e for e in agenda(client) if e["title"] == "Offline plan")["pending"] is None


def test_a_delete_that_could_not_reach_the_server_hides_the_event_until_it_does(client, dav) -> None:
    connect(client)
    review = next(e for e in agenda(client) if e["title"] == "Supplier review")
    dav.refuse = 500
    client.delete(f"/api/calendar/events/{review['id']}")
    assert all(e["title"] != "Supplier review" for e in agenda(client))
    dav.refuse = None
    client.post(f"/api/calendar/calendars/{review['sourceId']}/refresh")
    assert not [t for t in dav.held().values() if "Supplier review" in t]
    assert all(e["title"] != "Supplier review" for e in agenda(client))


def test_a_refresh_brings_changes_from_other_devices_and_keeps_ids(client, dav) -> None:
    work = connect(client)["calendars"][0]
    before = {e["title"]: e["id"] for e in agenda(client)}
    href = next(h for h, (_e, t) in dav.items.items() if "Supplier review" in t)
    dav.version += 1
    dav.items[href] = (f'"v{dav.version}"', dav.items[href][1].replace("Supplier review", "Supplier review (moved)"))
    dav.put_direct(WORK, "new@dav.example", "Fresh from phone", "20300102T100000Z", "20300102T110000Z")
    del dav.items[next(h for h, (_e, t) in dav.items.items() if "Standup" in t)]
    report = client.post(f"/api/calendar/calendars/{work['id']}/refresh").json()
    assert report["updated"] == 1 and report["added"] == 1 and report["removed"] == 1
    after = {e["title"]: e["id"] for e in agenda(client)}
    assert after["Supplier review (moved)"] == before["Supplier review"] and "Standup" not in after


def test_when_both_sides_changed_the_server_wins_and_says_which(client, dav) -> None:
    work = connect(client)["calendars"][0]
    review = next(e for e in agenda(client) if e["title"] == "Supplier review")
    href = next(h for h, (_e, t) in dav.items.items() if "Supplier review" in t)
    dav.version += 1
    dav.items[href] = (f'"v{dav.version}"', dav.items[href][1].replace("Supplier review", "Supplier review (theirs)"))
    client.patch(f"/api/calendar/events/{review['id']}", json={"title": "Supplier review (mine)"})
    status = client.get("/api/calendar/calendars").json()["calendars"][0]
    assert "newer version" in status["lastError"]
    client.post(f"/api/calendar/calendars/{work['id']}/refresh")
    assert any(e["title"] == "Supplier review (theirs)" for e in agenda(client))


def test_one_occurrence_changed_here_is_written_as_part_of_its_series(client, dav) -> None:
    connect(client)
    standup = next(e for e in agenda(client) if e["title"] == "Standup")
    client.patch(f"/api/calendar/events/{standup['id']}", json={"scope": "occurrence", "occurrenceAt": standup["occurrenceAt"],
                                                               "title": "Standup (moved)", "startAt": standup["startAt"] + HOUR})
    text = next(t for t in dav.held().values() if uid_of(t) == "standup@dav.example")
    assert text.count("BEGIN:VEVENT") == 2 and "RECURRENCE-ID" in text and "SUMMARY:Standup (moved)" in text
    client.post(f"/api/calendar/calendars/{standup['sourceId']}/refresh")
    titles = [e["title"] for e in agenda(client) if e["title"].startswith("Standup")]
    assert titles.count("Standup (moved)") == 1


def test_a_calendar_link_is_added_read_only_and_read_again_only_when_changed(client, dav) -> None:
    answer = client.post("/api/calendar/calendars", json={"address": f"webcal://dav.example{LINK}"}).json()
    link = answer["calendars"][0]
    assert (link["name"], link["kind"], link["readOnly"], link["host"], link["url"]) == ("Holidays", "ics", True, "dav.example", "")
    assert {e["title"] for e in client.get("/api/calendar/agenda", params={"start": 1_790_000_000_000, "end": 1_790_000_000_000 + 300 * DAY}).json()["events"]} >= {"Office party"}
    report = client.post(f"/api/calendar/calendars/{link['id']}/refresh").json()
    assert report["unchanged"] is True
    dav.link_etag = '"h2"'
    dav.link_text = dav.link_text.replace("Office party", "Winter party")
    report = client.post(f"/api/calendar/calendars/{link['id']}/refresh").json()
    assert report["updated"] == 1
    gets = [c for c in dav.calls if c[0] == "GET" and c[1] == LINK]
    assert gets[-1][2].get("if-none-match") == '"h1"'


def test_a_link_that_is_not_a_calendar_wants_a_login_or_is_refused(client, dav) -> None:
    answer = client.post("/api/calendar/calendars", json={"address": "https://dav.example/"}).json()
    assert answer["needsLogin"] is True


def test_the_guard_decides_before_anything_is_sent(client, dav) -> None:
    db = SessionLocal()
    try:
        set_pref(db, "networkPolicy", "loopback")
        db.commit()
    finally:
        db.close()
    answer = client.post("/api/calendar/calendars", json={"address": "dav.example", "username": USERNAME, "password": PASSWORD})
    assert answer.status_code == 403 and answer.json()["error"]["kind"] == "egress-denied"
    assert dav.calls == []


def test_a_password_never_crosses_the_internet_unencrypted(dav) -> None:
    with pytest.raises(InvalidURL):
        asyncio.run(caldav.discover("http://dav.example/", caldav.Login(USERNAME, PASSWORD), Guard()))
    assert dav.calls == []
    with pytest.raises(EgressDenied):
        asyncio.run(caldav.discover("https://169.254.169.254/", caldav.Login(USERNAME, PASSWORD), Guard(NetworkPolicy.OPEN)))


def test_a_password_is_dropped_on_a_redirect_to_another_host(monkeypatch) -> None:
    import httpx

    seen: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization", "")))
        if request.url.host == "dav.example":
            return httpx.Response(301, headers={"Location": "https://elsewhere.example/dav/"})
        return httpx.Response(401)

    monkeypatch.setattr(caldav, "TRANSPORT", httpx.MockTransport(handle))
    with pytest.raises(caldav.LoginNeeded):
        asyncio.run(caldav.discover("https://dav.example/dav/", caldav.Login(USERNAME, PASSWORD), Guard()))
    assert seen[0][1].startswith("Basic ") and seen[1] == ("elsewhere.example", "")


def test_calendar_requests_are_logged_as_calendar(client, dav) -> None:
    from core import netlog

    connect(client)
    netlog.flush()
    entries = client.get("/api/egress/log").json()["entries"]
    assert entries and {e["purpose"] for e in entries if e["host"] == "dav.example"} == {"calendar"}


def test_the_worker_refreshes_remote_calendars_and_backs_off_after_failures(client, dav) -> None:
    connect(client)
    client.post("/api/calendar/calendars", json={"kind": "local", "name": "Mine"})
    dav.calls.clear()
    summary = calendarwork.sync_all()
    assert summary == {"calendars": 2, "synced": 2, "failed": 0}
    dav.refuse = 500
    assert calendarwork.sync_all()["failed"] == 2
    assert calendarwork.sync_all()["calendars"] == 0  # waiting before trying again
    assert calendarwork.sync_all(force=True)["calendars"] == 2


def test_the_worker_is_off_in_tests_and_poke_is_safe() -> None:
    assert calendarwork.enabled() is False
    calendarwork.poke()
    assert calendarwork.interval_seconds(1) == 300 and calendarwork.interval_seconds("x") == 900


def test_the_put_for_a_row_is_one_whole_calendar(env) -> None:
    row = CalendarEvent(id="e1", source_id="s1", uid="u1@athena-lite", title="Plan", start_at=1_800_000_000_000,
                        end_at=1_800_000_360_000)
    text = calendarsync.ics_of([row])
    assert text.startswith("BEGIN:VCALENDAR") and text.count("BEGIN:VEVENT") == 1 and "UID:u1@athena-lite" in text


def test_the_fake_server_answers_a_team_put_with_403(dav) -> None:
    with pytest.raises(caldav.LoginNeeded):
        asyncio.run(caldav.put(HOST + TEAM, caldav.Login(USERNAME, PASSWORD), Guard(), uid="x", text="BEGIN:VCALENDAR"))


def test_a_calendar_link_behind_a_login_is_added_when_the_server_is_not_caldav(client, monkeypatch) -> None:
    import base64

    import httpx

    from tests.fake_caldav_server import HOLIDAYS

    expected = "Basic " + base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != expected:
            return httpx.Response(401)
        if request.method == "GET":
            return httpx.Response(200, headers={"Content-Type": "text/calendar"}, content=HOLIDAYS.encode())
        return httpx.Response(405)

    monkeypatch.setattr(caldav, "TRANSPORT", httpx.MockTransport(handle))
    first = client.post("/api/calendar/calendars", json={"address": "https://files.example/team.ics"}).json()
    assert first["needsLogin"] is True
    answer = client.post("/api/calendar/calendars", json={"address": "https://files.example/team.ics", "username": USERNAME,
                                                          "password": PASSWORD}).json()
    added = answer["calendars"][0]
    assert (added["name"], added["kind"], added["readOnly"], added["passwordSaved"]) == ("Holidays", "ics", True, True)
