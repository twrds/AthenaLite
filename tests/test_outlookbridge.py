"""The Outlook bridge against the stand-in object model: status, stores,
folders, reading, the COM thread, the writes and sending. No Outlook, no network."""

from __future__ import annotations

import email
import email.policy
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from src import mail, outlookbridge, outlookmail
from src.outlookbridge import OutlookBridge, OutlookError
from tests import fake_outlook


@pytest.fixture
def mailbox() -> fake_outlook.Mailbox:
    return fake_outlook.seed()


@pytest.fixture
def bridge(mailbox, tmp_path):
    made = OutlookBridge(lambda: fake_outlook.Application(mailbox), temp_root=lambda: tmp_path / "outlook-temp")
    yield made
    made.close()


@pytest.fixture
def store(bridge) -> str:
    return bridge.stores()[0]["id"]


def _parsed(entry: dict[str, Any]) -> mail.Fetched:
    return mail.parse_message(entry["raw"], uid=1)


def _by_subject(read: dict[str, Any], subject: str) -> dict[str, Any]:
    for entry in read["messages"].values():
        if _parsed(entry).subject == subject:
            return entry
    raise KeyError(subject)


# Status and stores.


@pytest.mark.skipif(sys.platform == "win32", reason="checks the answer on other systems")
def test_off_windows_the_reason_is_plain() -> None:
    real = OutlookBridge()
    try:
        assert real.status() == {"available": False, "reason": "Outlook on this PC needs Windows and classic Outlook.", "stores": []}
        with pytest.raises(OutlookError, match="needs Windows"):
            real.folders("x")
    finally:
        real.close()


def test_without_pywin32_the_reason_says_so(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pythoncom", None)
    real = OutlookBridge()
    try:
        status = real.status()
    finally:
        real.close()
    assert status["available"] is False and "pywin32" in status["reason"]


def test_status_lists_the_stores_with_their_addresses(bridge) -> None:
    status = bridge.status()
    assert status["available"] is True and status["reason"] == ""
    assert [(s["name"], s["address"]) for s in status["stores"]] == [
        ("morgan.lee@contoso.example", "morgan.lee@contoso.example"), ("Personal Folders", "")]
    assert all(len(s["id"]) > 40 for s in status["stores"])


def test_an_outlook_that_will_not_start_is_not_available(tmp_path) -> None:
    def broken() -> Any:
        raise fake_outlook.FakeComError("Server execution failed")

    failing = OutlookBridge(broken, temp_root=lambda: tmp_path)
    try:
        assert failing.status() == {"available": False, "reason": outlookbridge.NOT_REACHABLE, "stores": []}
    finally:
        failing.close()


def test_the_fake_is_used_only_when_asked(monkeypatch) -> None:
    monkeypatch.delenv("ATHENA_LITE_FAKE_OUTLOOK", raising=False)
    assert outlookbridge.fake_requested() is False
    monkeypatch.setenv("ATHENA_LITE_FAKE_OUTLOOK", "1")
    assert outlookbridge.fake_requested() is True
    application = outlookbridge._load_fake()
    assert application.__name__ == "Application"


# Folders.


def test_only_mail_folders_are_listed_with_their_roles(bridge, store) -> None:
    folders = bridge.folders(store)
    names = [f["name"] for f in folders]
    assert names == ["INBOX", "INBOX/Projects", "Archive", "Deleted Items", "Drafts", "Junk Email", "Sent Items"]
    roles = {f["name"]: f["role"] for f in folders}
    assert roles == {"INBOX": "", "INBOX/Projects": "", "Archive": "archive", "Deleted Items": "trash", "Drafts": "drafts",
                     "Junk Email": "junk", "Sent Items": "sent"}
    projects = folders[1]
    assert projects["label"] == "Inbox/Projects" and projects["depth"] == 1
    assert folders[0]["unread"] == 3
    for hidden in ("Calendar", "Contacts", "Tasks", "Notes", "Journal", "RSS Feeds", "Sync Issues", "Conversation History", "Outbox"):
        assert hidden not in names


# Reading.


def test_the_first_read_takes_the_newest_mail_only(bridge, store) -> None:
    read = bridge.read_folder(store, "INBOX", limit=3)
    subjects = [_parsed(read["messages"][w["entryId"]]).subject for w in read["window"]]
    assert subjects == ["Travel approval", "IT: password expiry notice", "Lunch on Friday?"], "the meeting request is skipped"
    assert read["complete"] is False and read["total"] == 9
    everything = bridge.read_folder(store, "INBOX", limit=50)
    assert len(everything["window"]) == 8 and everything["complete"] is True


def test_a_message_is_real_rfc_822(bridge, store) -> None:
    read = bridge.read_folder(store, "INBOX", limit=50)
    budget = _by_subject(read, "Q4 budget review")
    parsed = email.message_from_bytes(budget["raw"], policy=email.policy.default)
    assert parsed["From"] == "Priya Raman <priya.raman@contoso.example>", "an Exchange sender's SMTP address"
    assert parsed["To"] == "Morgan Lee <morgan.lee@contoso.example>" and parsed["Cc"] == "Sam Whitfield <sam.whitfield@contoso.example>"
    assert parsed["Message-ID"] == "<budget-q4@contoso.example>" and parsed["Date"].datetime.day == 17
    fetched = _parsed(budget)
    assert fetched.body.startswith("Hi Morgan") and "<b>travel line</b>" in fetched.html
    assert [a["name"] for a in fetched.attachments] == ["q4-budget.pdf"] and fetched.files[0]["data"].startswith(b"%PDF")
    renewal = _by_subject(read, "Contract renewal for Fabrikam")
    assert _parsed(renewal).from_address == "anna.berg@fabrikam.example" and renewal["flagged"] is True


def test_inline_images_threads_and_read_state(bridge, store) -> None:
    read = bridge.read_folder(store, "INBOX", limit=50)
    weekly = _parsed(_by_subject(read, "Contoso Weekly: new parking rules"))
    assert weekly.attachments == [] and weekly.inline[0]["cid"] == "logo-weekly@contoso.example"
    assert weekly.inline[0]["data"].startswith(b"\x89PNG") and weekly.seen is False
    reply = _parsed(_by_subject(read, "RE: Launch checklist"))
    assert reply.in_reply_to == "<launch-2@contoso.example>"
    assert reply.references == "<launch-1@contoso.example> <launch-2@contoso.example>"


def test_a_file_too_large_is_listed_with_its_size_and_fetched_on_demand(bridge, store, mailbox, monkeypatch) -> None:
    monkeypatch.setattr(outlookbridge, "MAX_ATTACHMENT_BYTES", 100)
    read = bridge.read_folder(store, "INBOX", limit=50)
    budget = _by_subject(read, "Q4 budget review")
    assert _parsed(budget).files == []
    assert budget["sizes"][0] > 100
    entry_id = mailbox.find("Q4 budget review").EntryID
    name, mime, data = bridge.fetch_attachment(store, entry_id, 0)
    assert (name, mime) == ("q4-budget.pdf", "application/pdf") and data.startswith(b"%PDF")
    with pytest.raises(OutlookError, match="no attachment"):
        bridge.fetch_attachment(store, entry_id, 4)


def test_without_files_the_attachments_are_listed_not_saved(bridge, store, tmp_path) -> None:
    read = bridge.read_folder(store, "INBOX", limit=50, with_files=False)
    budget = _parsed(_by_subject(read, "Q4 budget review"))
    assert [a["name"] for a in budget.attachments] == ["q4-budget.pdf"] and budget.files == []
    assert not list((tmp_path / "outlook-temp").iterdir()), "the private temp folder is emptied"


def test_changes_since_a_time_come_from_restrict(bridge, store, mailbox) -> None:
    start = mailbox.advance(10)
    old = mailbox.find("2025 planning recap")
    old.FlagStatus = 2
    old.Save()
    since = int(start.timestamp() * 1000) - 60_000
    read = bridge.read_folder(store, "Archive", limit=1, since_ms=since, known={old.EntryID})
    assert [c["entryId"] for c in read["changed"]] == [old.EntryID] and read["changed"][0]["flagged"] is True
    assert read["messages"] == {}, "a message already held is not read again"
    assert mailbox.restricts and mailbox.restricts[-1].startswith("[LastModificationTime] > ")


# The COM thread.


class Recorder:
    """Wraps an object model and notes the thread of every touch."""

    def __init__(self, target: Any, threads: set[int]) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_threads", threads)

    def _wrap(self, value: Any) -> Any:
        if value is None or isinstance(value, (str, int, float, bool, bytes, list, dict, tuple)) or hasattr(value, "year"):
            return value
        return Recorder(value, self._threads)

    def __getattr__(self, name: str) -> Any:
        self._threads.add(threading.get_ident())
        value = getattr(self._target, name)
        if callable(value):
            def call(*args: Any, **kwargs: Any) -> Any:
                self._threads.add(threading.get_ident())
                plain = [a._target if isinstance(a, Recorder) else a for a in args]
                return self._wrap(value(*plain, **kwargs))
            return call
        return self._wrap(value)

    def __setattr__(self, name: str, value: Any) -> None:
        self._threads.add(threading.get_ident())
        setattr(self._target, name, value)


def test_every_com_call_runs_on_one_thread(mailbox, tmp_path) -> None:
    threads: set[int] = set()
    made: list[int] = []

    def factory() -> Any:
        made.append(threading.get_ident())
        return Recorder(fake_outlook.Application(mailbox), threads)

    recorded = OutlookBridge(factory, temp_root=lambda: tmp_path)
    try:
        store_id = recorded.stores()[0]["id"]
        entry_id = mailbox.find("Lunch on Friday?").EntryID
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(recorded.read_folder, store_id, "INBOX", limit=50) for _ in range(3)]
            jobs.append(pool.submit(recorded.set_flags, store_id, entry_id, seen=True))
            jobs.append(pool.submit(recorded.folders, store_id))
            for job in jobs:
                job.result()
        import asyncio

        asyncio.run(recorded.aread_folder(store_id, "INBOX", limit=5))
    finally:
        recorded.close()
    assert len(threads) == 1 and threads == set(made) and threading.get_ident() not in threads
    assert mailbox.applications == 1, "one Application for the life of the bridge"


def test_a_call_from_the_com_thread_itself_does_not_wait_on_itself(bridge) -> None:
    assert bridge.thread.run(lambda: bridge.thread.run(lambda: 42)) == 42


def test_a_lost_outlook_is_reconnected_once(mailbox, tmp_path) -> None:
    class Gone(Exception):
        hresult = -2147417848  # RPC_E_DISCONNECTED

    calls = {"n": 0}

    def flaky() -> Any:
        calls["n"] += 1
        app = fake_outlook.Application(mailbox)
        if calls["n"] == 1:
            class Dead:
                def GetNamespace(self, kind):  # noqa: N802
                    class Ns:
                        @property
                        def Stores(self):  # noqa: N802
                            raise Gone()
                    return Ns()
            return Dead()
        return app

    bridge = OutlookBridge(flaky, temp_root=lambda: tmp_path)
    try:
        assert bridge.stores()[0]["address"] == "morgan.lee@contoso.example" and calls["n"] == 2
    finally:
        bridge.close()


# Writing.


def test_read_star_move_and_delete(bridge, store, mailbox) -> None:
    lunch = mailbox.find("Lunch on Friday?")
    bridge.set_flags(store, lunch.EntryID, seen=True, flagged=True)
    assert lunch.UnRead is False and lunch.FlagStatus == 2
    bridge.set_flags(store, lunch.EntryID, flagged=False)
    assert lunch.FlagStatus == 0 and lunch.UnRead is False
    new_id = bridge.move(store, lunch.EntryID, "Archive")
    assert "Lunch on Friday?" in mailbox.subjects("Archive") and new_id == lunch.EntryID
    bridge.delete(store, new_id)
    assert "Lunch on Friday?" in mailbox.subjects("Deleted Items")
    bridge.delete(store, lunch.EntryID, permanent=True)
    assert "Lunch on Friday?" not in mailbox.subjects("Deleted Items") and mailbox.purged == ["Lunch on Friday?"]
    with pytest.raises(OutlookError, match="no longer has that message"):
        bridge.set_flags(store, lunch.EntryID, seen=False)
    travel = mailbox.find("Travel approval")
    bridge.delete(store, travel.EntryID, permanent=True)
    assert "Travel approval" not in mailbox.subjects("Deleted Items") and mailbox.purged[-1] == "Travel approval"


def test_folders_are_made_and_removed_but_not_outlooks_own(bridge, store, mailbox) -> None:
    names = [f["name"] for f in bridge.create_folder(store, "INBOX/Clients")]
    assert "INBOX/Clients" in names and mailbox.folder("Inbox/Clients").Name == "Clients"
    assert "Receipts" in [f["name"] for f in bridge.create_folder(store, "Receipts")]
    assert "INBOX/Clients" not in [f["name"] for f in bridge.delete_folder(store, "INBOX/Clients")]
    for own in ("Sent Items", "INBOX", "Deleted Items"):
        with pytest.raises(OutlookError, match="own folders"):
            bridge.delete_folder(store, own)
    with pytest.raises(OutlookError, match="no folder"):
        bridge.delete_folder(store, "Nowhere")


def test_sending_new_mail_with_files_and_an_inline_image(bridge, store, mailbox) -> None:
    result = bridge.send(store, {
        "to": ["daniel.okafor@contoso.example"], "cc": ["anna.berg@fabrikam.example"], "bcc": ["sam.whitfield@contoso.example"],
        "subject": "Notes", "html": '<html><body><p>See <b>notes</b>.</p><img src="cid:pic@athena-lite.invalid"></body></html>',
        "text": "See notes.", "attachments": [
            {"name": "notes.txt", "type": "text/plain", "data": b"hello", "inline": False, "cid": ""},
            {"name": "pic.png", "type": "image/png", "data": fake_outlook.PNG, "inline": True, "cid": "pic@athena-lite.invalid"}],
    })
    assert result == {"ok": True, "mode": "new"}
    sent = mailbox.sent[-1]
    assert [(r.Name, r.Type) for r in sent.Recipients] == [("Daniel Okafor", 1), ("Anna Berg", 2), ("Sam Whitfield", 3)]
    assert sent.Subject == "Notes" and "<b>notes</b>" in sent.HTMLBody and sent.Parent.Name == "Sent Items"
    assert [a.FileName for a in sent.Attachments] == ["notes.txt", "pic.png"]
    assert sent.Attachments.Item(2).PropertyAccessor.GetProperty(fake_outlook.PR_ATTACH_CONTENT_ID) == "pic@athena-lite.invalid"
    picked = bridge.read_folder(store, "Sent Items", limit=50)
    notes = _parsed(_by_subject(picked, "Notes"))
    assert [a["name"] for a in notes.attachments] == ["notes.txt"] and notes.inline[0]["cid"] == "pic@athena-lite.invalid"
    assert "sam.whitfield@contoso.example" not in notes.to + notes.cc, "Bcc never becomes a header"


def test_a_reply_threads_through_outlook_and_puts_the_text_on_top(bridge, store, mailbox) -> None:
    original = mailbox.find("Contract renewal for Fabrikam")
    bridge.send(store, {"to": ["anna.berg@fabrikam.example"], "subject": "RE: Contract renewal for Fabrikam",
                        "html": "<html><body><p>Tuesday at 10 works.</p></body></html>", "text": "Tuesday at 10 works.",
                        "replyTo": original.EntryID})
    sent = mailbox.sent[-1]
    assert sent.HTMLBody.index("Tuesday at 10 works.") < sent.HTMLBody.index("divRplyFwdMsg"), "written text above the quote"
    props = sent.PropertyAccessor._props
    assert props[fake_outlook.PR_IN_REPLY_TO_ID] == "<renewal-77@fabrikam.example>"
    assert original.PropertyAccessor.GetProperty(fake_outlook.PR_LAST_VERB_EXECUTED) == 102
    picked = _parsed(_by_subject(bridge.read_folder(store, "Sent Items", limit=50), "RE: Contract renewal for Fabrikam"))
    assert picked.in_reply_to == "<renewal-77@fabrikam.example>" and picked.references == "<renewal-77@fabrikam.example>"


def test_a_forward_carries_only_the_files_chosen(bridge, store, mailbox) -> None:
    original = mailbox.find("Q4 budget review")
    bridge.send(store, {"to": ["lena.fischer@contoso.example"], "subject": "FW: Q4 budget review", "text": "FYI",
                        "forwardOf": original.EntryID, "attachments": []})
    assert [a.FileName for a in mailbox.sent[-1].Attachments] == [], "nothing chosen, nothing carried"
    bridge.send(store, {"to": ["lena.fischer@contoso.example"], "subject": "FW: Q4 budget review", "text": "FYI",
                        "forwardOf": original.EntryID,
                        "attachments": [{"name": "q4-budget.pdf", "type": "application/pdf", "data": fake_outlook.PDF}]})
    sent = mailbox.sent[-1]
    assert [a.FileName for a in sent.Attachments] == ["q4-budget.pdf"] and sent.Subject == "FW: Q4 budget review"
    assert fake_outlook.PR_IN_REPLY_TO_ID not in sent.PropertyAccessor._props
    assert sent.PropertyAccessor._props[fake_outlook.PR_INTERNET_REFERENCES] == "<budget-q4@contoso.example>"


def test_the_pages_own_quote_is_recognised() -> None:
    assert outlookbridge.has_own_quote("<div>Hi</div><div>On Nov 18, 2026, Anna Berg wrote:</div><blockquote>x</blockquote>")
    assert outlookbridge.has_own_quote("<div>---------- Forwarded message ----------</div><div>From: a</div>")
    assert not outlookbridge.has_own_quote("<p>Monday works.</p>")


def test_a_reply_whose_original_is_gone_still_carries_the_thread(bridge, store, mailbox) -> None:
    bridge.send(store, {"to": ["anna.berg@fabrikam.example"], "subject": "RE: Old", "text": "Hi", "replyTo": "missing",
                        "inReplyTo": "<old@fabrikam.example>", "references": "<old@fabrikam.example>"})
    props = mailbox.sent[-1].PropertyAccessor._props
    assert props[fake_outlook.PR_IN_REPLY_TO_ID] == "<old@fabrikam.example>" and mailbox.sent[-1].Body == "Hi"


def test_a_refused_send_is_a_sentence(bridge, store) -> None:
    with pytest.raises(OutlookError, match="Outlook refused that: Outlook does not recognize"):
        bridge.send(store, {"to": [], "subject": "x", "text": "x"})


# The check command.


def test_the_check_prints_what_outlook_has_and_changes_nothing(bridge, mailbox) -> None:
    lines: list[str] = []
    saves = mailbox.saves
    assert outlookbridge.check(bridge, out=lines.append) == 0
    assert lines[-1].startswith("Next 7 days in Calendar: ")
    assert lines[:-1] == [
        "Classic Outlook is reachable (version 16.0.0.0 (stand-in)).", "Mailboxes:",
        "  morgan.lee@contoso.example  morgan.lee@contoso.example", "  Personal Folders  (no address)",
        "Inbox: 9 items", "Newest in the Inbox:", "  Travel approval", "  IT: password expiry notice", "  Lunch on Friday?",
        "Date filter: works (11/27/2026 02:05 PM style).",
        "Calendars: Calendar, Calendar/Team holidays",
    ]
    assert mailbox.saves == saves and mailbox.sent == []


@pytest.mark.skipif(sys.platform == "win32", reason="checks the answer on other systems")
def test_the_check_off_windows_says_why() -> None:
    lines: list[str] = []
    real = OutlookBridge()
    try:
        assert outlookbridge.check(real, out=lines.append) == 1
    finally:
        real.close()
    assert lines == ["Outlook on this PC needs Windows and classic Outlook."]


# Uids.


def test_uids_are_stable_small_and_never_collide() -> None:
    taken: set[int] = set()
    first = outlookmail.uid_for("ENTRY-1", taken)
    assert first == outlookmail.uid_for("ENTRY-1", set()) and 0 < first < 2**53
    again = outlookmail.uid_for("ENTRY-1", taken)
    assert again != first and again in taken, "a clash moves to the next number"


def test_dates_lose_the_wrong_zone_pywin32_gives_them() -> None:
    import datetime as dt

    marked = dt.datetime(2026, 11, 20, 9, 30, tzinfo=dt.UTC)
    assert outlookbridge.to_ms(marked) == int(dt.datetime(2026, 11, 20, 9, 30).timestamp() * 1000)
    assert outlookbridge.to_ms(dt.datetime(1601, 1, 1)) is None and outlookbridge.to_ms(None) is None


# Which date form this Outlook reads.

class _Mail:
    Class = 43

    def __init__(self, when):
        self.ReceivedTime = when


class _Items:
    """Items whose Restrict reads dates like a PC with the given patterns."""

    def __init__(self, mails, patterns):
        self.mails = sorted(mails, key=lambda m: m.ReceivedTime, reverse=True)
        self.patterns = patterns
        self._at = 0

    def Sort(self, *_):  # noqa: N802
        pass

    def GetFirst(self):  # noqa: N802
        self._at = 0
        return self.GetNext()

    def GetNext(self):  # noqa: N802
        if self._at >= len(self.mails):
            return None
        self._at += 1
        return self.mails[self._at - 1]

    def Restrict(self, query):  # noqa: N802
        import datetime as dt
        import re

        raw = re.search(r"'([^']+)'", query).group(1)
        for pattern in self.patterns:
            try:
                when = dt.datetime.strptime(raw, pattern)
                break
            except ValueError:
                continue
        else:
            raise ValueError("Outlook cannot read that date")
        return _Items([m for m in self.mails if m.ReceivedTime >= when], self.patterns)


def _mails(now):
    import datetime as dt

    return [_Mail(now - dt.timedelta(hours=h)) for h in (1, 5, 30, 60, 200, 400, 900)]


def test_the_date_form_is_found_for_a_us_pc() -> None:
    import datetime as dt

    from src import outlookbridge as ob

    now = dt.datetime(2026, 11, 27, 15, 0)
    items = lambda: _Items(_mails(now), ("%m/%d/%Y %I:%M %p",))  # noqa: E731
    assert ob.probe_date_form(items, now=now) == "%m/%d/%Y %I:%M %p"


def test_a_swedish_pc_gets_iso_not_a_misread_us_date() -> None:
    import datetime as dt

    from src import outlookbridge as ob

    now = dt.datetime(2026, 11, 27, 15, 0)
    # A Swedish Windows reads day/month, so a US date either fails or means
    # another day; the probe must not accept it.
    items = lambda: _Items(_mails(now), ("%Y-%m-%d %H:%M", "%d/%m/%Y %I:%M %p"))  # noqa: E731
    assert ob.probe_date_form(items, now=now) == "%Y-%m-%d %H:%M"


def test_the_cutoff_avoids_days_that_hide_a_mix_up() -> None:
    import datetime as dt

    from src import outlookbridge as ob

    # Early in the month the cutoff steps back to a day after the 12th.
    now = dt.datetime(2026, 12, 5, 9, 0)
    seen = []

    class Watch(_Items):
        def Restrict(self, query):  # noqa: N802
            seen.append(query)
            return super().Restrict(query)

    items = lambda: Watch(_mails(now), ("%m/%d/%Y %I:%M %p",))  # noqa: E731
    ob.probe_date_form(items, now=now)
    assert "11/28/2026" in seen[0]


def test_no_readable_form_means_reading_the_newest_mail() -> None:
    import datetime as dt

    from src import outlookbridge as ob

    now = dt.datetime(2026, 11, 27, 15, 0)
    assert ob.probe_date_form(lambda: _Items(_mails(now), ("%Y%m%d",)), now=now) is None
    ob.DATE_FORM.update(checked=True, form=None)
    assert ob.restrict_dates(int(now.timestamp() * 1000)) == []
    ob.DATE_FORM.update(checked=True, form="%Y-%m-%d %H:%M")
    assert ob.restrict_dates(int(now.timestamp() * 1000)) == ["2026-11-27 15:00"]


def test_the_check_reports_the_date_filter() -> None:
    from src import outlookbridge as ob
    from tests import fake_outlook

    lines = []
    bridge = ob.OutlookBridge(application_factory=fake_outlook.Application)
    try:
        code = ob.check(bridge, out=lines.append)
    finally:
        bridge.close()
    assert code == 0
    assert lines[0].startswith("Classic Outlook is reachable")
    assert any(line.startswith("Date filter: works") for line in lines), lines


def test_the_bridge_picks_iso_dates_on_a_swedish_outlook(monkeypatch) -> None:
    from src import outlookbridge as ob
    from tests import fake_outlook

    monkeypatch.setitem(fake_outlook.REGION, "dates", "sv")
    bridge = ob.OutlookBridge(application_factory=fake_outlook.Application)
    try:
        assert bridge.check()["dateForm"] == "%Y-%m-%d %H:%M"
    finally:
        bridge.close()


def test_odd_text_and_non_english_addresses_still_arrive(bridge, store, mailbox) -> None:
    # Python's address formatter takes only plain letters, and Outlook can hold
    # half of an emoji; either used to skip the whole message.
    import datetime as dt

    mailbox.people["åsa.lind@företag.example"] = "Lind, Åsa"
    item = fake_outlook.MailItem(
        mailbox, subject="Fika \ud83d fredag \U0001F600", body="Hej Morgan \ud83d\nVi ses.",
        html="<p>Hej Morgan \ud83d</p>", sender="åsa.lind@företag.example",
        to=["morgan.lee@contoso.example", "jörg.ünal@företag.example"], received=dt.datetime(2026, 11, 26, 9, 0))
    mailbox.folder("Inbox")._add(item)
    read = bridge.read_folder(store, "INBOX", limit=50)
    fetched = _parsed(_by_subject_start(read, "Fika"))
    assert fetched.subject == "Fika � fredag \U0001F600", "a lone half becomes the unknown mark, a whole emoji stays"
    assert fetched.from_name == "Lind, Åsa" and fetched.from_address == "åsa.lind@företag.example"
    assert "jörg.ünal@företag.example" in fetched.to
    assert fetched.body.startswith("Hej Morgan �") and "Hej Morgan �" in fetched.html


def _by_subject_start(read, start: str) -> dict:
    for entry in read["messages"].values():
        if _parsed(entry).subject.startswith(start):
            return entry
    raise AssertionError(f"no message starting {start!r}: it was skipped")
