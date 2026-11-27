"""Outlook on this PC through the mail API: the app's test client with the
bridge on the stand-in object model. The page sees Outlook mail exactly as
it sees IMAP mail."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from core.database import MailAccount, MailMessage, MailOutgoing, SessionLocal, set_pref
from src import mailservice, mailwork, outlookbridge
from tests import fake_outlook
from tests.mailfixtures import mail_app  # noqa: F401  pytest fixture


@pytest.fixture
def mailbox(env) -> fake_outlook.Mailbox:
    box = fake_outlook.seed()
    bridge = outlookbridge.OutlookBridge(lambda: fake_outlook.Application(box), temp_root=lambda: env["data"] / "outlook-temp")
    outlookbridge.use(bridge)
    yield box
    outlookbridge.use(None)


@pytest.fixture
def store_id(mailbox) -> str:
    return mailbox.store(0).StoreID


@pytest.fixture
def account(mail_app, store_id) -> dict:  # noqa: F811
    response = mail_app.post("/api/mail/accounts", json={"provider": "outlook", "store": store_id})
    assert response.status_code == 200, response.text
    return response.json()["account"]


@pytest.fixture
def synced(mail_app, account) -> dict:  # noqa: F811
    response = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"})
    assert response.status_code == 200, response.text
    return response.json()


def _messages(app, account_id: str, **params) -> list[dict]:
    response = app.get("/api/mail/messages", params={"accountId": account_id, **params})
    assert response.status_code == 200, response.text
    return response.json()["messages"]


def _by_subject(app, account_id: str, subject: str, folder: str = "INBOX") -> dict:
    return next(m for m in _messages(app, account_id, folder=folder) if m["subject"] == subject)


def _set(name: str, value) -> None:
    db = SessionLocal()
    try:
        set_pref(db, name, value)
        db.commit()
    finally:
        db.close()


def _send_now(outgoing_id: str) -> int:
    db = SessionLocal()
    try:
        db.get(MailOutgoing, outgoing_id).send_at = 0
        db.commit()
    finally:
        db.close()
    return mailwork.send_due()


# Status and accounts.


def test_the_status_route_lists_outlooks_mailboxes(mail_app, mailbox) -> None:  # noqa: F811
    status = mail_app.get("/api/mail/outlook/status").json()
    assert status["available"] is True and [s["name"] for s in status["stores"]] == ["morgan.lee@contoso.example", "Personal Folders"]


def test_status_without_outlook_gives_the_plain_reason(mail_app, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("sys.platform", "darwin")
    outlookbridge.use(outlookbridge.OutlookBridge())
    try:
        assert mail_app.get("/api/mail/outlook/status").json() == {
            "available": False, "reason": "Outlook on this PC needs Windows and classic Outlook.", "stores": []}
        refused = mail_app.post("/api/mail/accounts", json={"provider": "outlook", "store": "x"})
        assert refused.status_code == 400 and refused.json()["error"]["message"] == "Outlook on this PC needs Windows and classic Outlook."
    finally:
        outlookbridge.use(None)


def test_an_outlook_account_has_no_servers_and_can_send(mail_app, account, store_id) -> None:  # noqa: F811
    assert account["provider"] == "outlook" and account["canSend"] is True and account["canConnect"] is True
    assert account["host"] == "" and account["smtpHost"] == "" and account["port"] is None and account["passwordSaved"] is False
    assert account["address"] == "morgan.lee@contoso.example" and account["outlookStore"] == store_id
    assert account["special"] == {"archive": "Archive", "trash": "Deleted Items", "drafts": "Drafts", "junk": "Junk Email",
                                  "sent": "Sent Items"}
    again = mail_app.post("/api/mail/accounts", json={"provider": "outlook", "store": store_id}).json()["account"]
    assert again["id"] == account["id"], "the same mailbox added twice is one account"
    wrong = mail_app.post("/api/mail/accounts", json={"provider": "outlook", "store": "not-a-store"})
    assert wrong.status_code == 400 and "Pick one from the list" in wrong.json()["error"]["message"]
    assert mail_app.post(f"/api/mail/accounts/{account['id']}/test").json()["ok"] is True
    renamed = mail_app.post("/api/mail/accounts", json={"id": account["id"], "name": "Work", "host": "imap.contoso.example"}).json()
    assert renamed["account"]["name"] == "Work" and renamed["account"]["host"] == "" and renamed["account"]["provider"] == "outlook"


def test_the_test_route_reports_outlook_gone(mail_app, account, mailbox) -> None:  # noqa: F811
    mailbox.stores.remove(mailbox.store(0))
    result = mail_app.post(f"/api/mail/accounts/{account['id']}/test").json()
    assert result["ok"] is False and "not open in Outlook" in result["error"]


def test_imap_accounts_say_they_are_imap(mail_app) -> None:  # noqa: F811
    db = SessionLocal()
    try:
        db.add(MailAccount(id="imap1", name="x", address="x@x.example", host="imap.x.example", password="p"))
        db.commit()
        assert db.get(MailAccount, "imap1").to_dict()["provider"] == "imap"
    finally:
        db.close()


# Syncing and reading.


def test_the_first_sync_takes_the_newest_and_the_next_the_rest(mail_app, account) -> None:  # noqa: F811
    _set("mailSyncLimit", 3)
    first = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"}).json()
    assert first["new"] == 3 and first["fetched"] == 3 and first["unread"]["INBOX"] == 3
    assert [m["subject"] for m in _messages(mail_app, account["id"])] == ["Travel approval", "IT: password expiry notice", "Lunch on Friday?"]
    _set("mailSyncLimit", 50)
    second = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={}).json()
    assert second["new"] == 5 and second["fetched"] == 8, "the meeting request is not mail"
    third = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={}).json()
    assert third["new"] == 0 and third["updated"] == 0


def test_outlook_mail_lists_and_reads_like_any_mail(mail_app, account, synced) -> None:  # noqa: F811
    listed = mail_app.get("/api/mail/messages", params={"accountId": account["id"]}).json()
    assert listed["total"] == 8 and listed["unread"] == {"INBOX": 3}
    uids = [m["uid"] for m in listed["messages"]]
    assert len(set(uids)) == 8 and all(0 < uid < 2**53 for uid in uids)
    budget = _by_subject(mail_app, account["id"], "Q4 budget review")
    assert budget["from"] == {"name": "Priya Raman", "address": "priya.raman@contoso.example"}
    assert budget["to"] == ["morgan.lee@contoso.example"] and budget["cc"] == ["sam.whitfield@contoso.example"]
    assert budget["hasAttachments"] and budget["seen"] is True
    assert _by_subject(mail_app, account["id"], "Contract renewal for Fabrikam")["flagged"] is True
    read = mail_app.get(f"/api/mail/messages/{budget['id']}").json()
    assert read["message"]["body"].startswith("Hi Morgan") and "travel line" in json.dumps(read["html"])
    reply = _by_subject(mail_app, account["id"], "RE: Launch checklist")
    assert reply["messageId"] == "<launch-3@contoso.example>"
    assert [m["subject"] for m in _messages(mail_app, account["id"], q="Fabrikam terms")] == ["Contract renewal for Fabrikam"]
    pdf = mail_app.get(f"/api/mail/messages/{budget['id']}/attachments/0")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and "q4-budget.pdf" in pdf.headers["content-disposition"]


def test_inline_images_come_from_the_message(mail_app, account, synced) -> None:  # noqa: F811
    weekly = _by_subject(mail_app, account["id"], "Contoso Weekly: new parking rules")
    assert weekly["hasAttachments"] is False
    read = mail_app.get(f"/api/mail/messages/{weekly['id']}").json()
    assert '"data-inline": "0"' in json.dumps(read["html"])
    image = mail_app.get(f"/api/mail/messages/{weekly['id']}/inline/0")
    assert image.status_code == 200 and image.content.startswith(b"\x89PNG")


def test_an_attachment_not_kept_is_fetched_from_outlook(mail_app, account, mailbox) -> None:  # noqa: F811
    _set("mailKeepAttachments", "off")
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={})
    budget = _by_subject(mail_app, account["id"], "Q4 budget review")
    lookups = mailbox.lookups
    pdf = mail_app.get(f"/api/mail/messages/{budget['id']}/attachments/0")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and mailbox.lookups == lookups + 1
    refetched = mail_app.post(f"/api/mail/messages/{budget['id']}/refetch").json()
    assert refetched["ok"] and refetched["message"]["attachments"][0]["name"] == "q4-budget.pdf"


def test_a_later_pass_brings_new_mail_changes_and_deletions(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    mailbox.advance(10)
    mailbox.deliver(subject="Room booked", sender="lena.fischer@contoso.example", to=[mailbox.owner_address],
                    message_id="<room@contoso.example>", body="Room 4B is yours.", unread=True)
    lunch = mailbox.find("Lunch on Friday?")
    lunch.UnRead = False
    lunch.Save()
    gone = mailbox.find("IT: password expiry notice")
    gone.Parent._remove(gone)
    again = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={}).json()
    assert again["new"] == 1 and again["updated"] == 1
    subjects = [m["subject"] for m in _messages(mail_app, account["id"])]
    assert subjects[0] == "Room booked" and "IT: password expiry notice" not in subjects and len(subjects) == 8
    assert _by_subject(mail_app, account["id"], "Lunch on Friday?")["seen"] is True
    assert any(r.startswith("[LastModificationTime] > ") for r in mailbox.restricts), "the change filter was used"


def test_older_mail_changed_in_outlook_arrives_through_the_change_filter(mail_app, account, mailbox) -> None:  # noqa: F811
    _set("mailSyncLimit", 2)
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"})
    held = {m["subject"] for m in _messages(mail_app, account["id"])}
    assert "Q4 budget review" not in held and len(held) == 2
    mailbox.advance(10)
    budget = mailbox.find("Q4 budget review")
    budget.FlagStatus = 2
    budget.Save()
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"})
    stored = _by_subject(mail_app, account["id"], "Q4 budget review")
    assert stored["flagged"] is True
    # Older than the window and still held: never taken for deleted.
    mailbox.advance(10)
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"})
    assert _by_subject(mail_app, account["id"], "Q4 budget review")


def test_other_folders_sync_with_their_own_names(mail_app, account) -> None:  # noqa: F811
    projects = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX/Projects"}).json()
    assert projects["new"] == 1
    assert _messages(mail_app, account["id"], folder="INBOX/Projects")[0]["subject"] == "Project Falcon kickoff notes"
    sent = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Sent Items"}).json()
    assert sent["new"] == 2
    missing = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Nowhere"})
    assert missing.status_code == 502 and "no folder" in missing.json()["error"]["message"]


# The page's actions.


def test_read_and_star_reach_outlook(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    lunch = _by_subject(mail_app, account["id"], "Lunch on Friday?")
    changed = mail_app.patch(f"/api/mail/messages/{lunch['id']}", json={"seen": True, "flagged": True}).json()
    assert changed["message"]["seen"] and changed["message"]["flagged"] and "serverError" not in changed
    item = mailbox.find("Lunch on Friday?")
    assert item.UnRead is False and item.FlagStatus == 2
    mail_app.patch(f"/api/mail/messages/{lunch['id']}", json={"read": False, "starred": False})
    assert item.UnRead is True and item.FlagStatus == 0
    item.Parent._remove(item)
    offline = mail_app.patch(f"/api/mail/messages/{lunch['id']}", json={"seen": True}).json()
    assert offline["message"]["seen"] is True and "no longer has that message" in offline["serverError"]


def test_move_delete_and_delete_for_good(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    travel = _by_subject(mail_app, account["id"], "Travel approval")
    assert mail_app.post(f"/api/mail/messages/{travel['id']}/move", json={"folder": "Archive"}).json() == {"ok": True, "movedTo": "Archive"}
    assert "Travel approval" in mailbox.subjects("Archive")
    assert travel["id"] not in {m["id"] for m in _messages(mail_app, account["id"])}
    archive = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Archive"}).json()
    assert archive["new"] == 2 and _by_subject(mail_app, account["id"], "Travel approval", folder="Archive")
    lunch = _by_subject(mail_app, account["id"], "Lunch on Friday?")
    assert mail_app.delete(f"/api/mail/messages/{lunch['id']}").json()["movedTo"] == "Deleted Items"
    assert "Lunch on Friday?" in mailbox.subjects("Deleted Items")
    it = _by_subject(mail_app, account["id"], "IT: password expiry notice")
    assert mail_app.post(f"/api/mail/messages/{it['id']}/move", json={"permanent": True}).json()["movedTo"] is None
    assert mailbox.purged == ["IT: password expiry notice"]


def test_folders_are_made_and_removed_in_outlook(mail_app, account, mailbox) -> None:  # noqa: F811
    made = mail_app.post("/api/mail/folders", json={"accountId": account["id"], "name": "INBOX/Clients"}).json()
    assert "INBOX/Clients" in [f["name"] for f in made["folders"]] and mailbox.folder("Inbox/Clients")
    removed = mail_app.post("/api/mail/folders/delete", json={"accountId": account["id"], "name": "INBOX/Clients", "confirm": "INBOX/Clients"})
    assert "INBOX/Clients" not in [f["name"] for f in removed.json()["folders"]]
    own = mail_app.post("/api/mail/folders/delete", json={"accountId": account["id"], "name": "Sent Items", "confirm": "Sent Items"})
    assert own.status_code == 502 and "Outlook's own folders" in own.json()["error"]["message"]


# Sending, always through the outbox.


def test_new_mail_goes_through_the_outbox_and_outlook(mail_app, account, mailbox) -> None:  # noqa: F811
    upload = mail_app.post("/api/mail/uploads", data={"accountId": account["id"]},
                           files={"file": ("agenda.csv", b"time,item\n09:00,Welcome\n", "text/csv")}).json()["upload"]
    queued = mail_app.post("/api/mail/send", json={
        "accountId": account["id"], "to": ["Daniel Okafor <daniel.okafor@contoso.example>"], "bcc": ["sam.whitfield@contoso.example"],
        "subject": "Offsite agenda", "html": "<p>The <b>agenda</b> is attached.</p><script>x()</script>", "attachmentIds": [upload["id"]],
    }).json()
    assert queued["outgoing"]["status"] == "queued" and queued["delaySeconds"] == 300
    assert mailwork.send_due() == 0 and mailbox.sent == [], "nothing leaves before the undo window"
    assert _send_now(queued["outgoing"]["id"]) == 1
    sent = mailbox.sent[-1]
    assert [(r.PropertyAccessor.GetProperty(fake_outlook.PR_SMTP_ADDRESS), r.Type) for r in sent.Recipients] == [
        ("daniel.okafor@contoso.example", 1), ("sam.whitfield@contoso.example", 3)]
    assert "<b>agenda</b>" in sent.HTMLBody and "script" not in sent.HTMLBody
    assert [a.FileName for a in sent.Attachments] == ["agenda.csv"]
    assert mail_app.get("/api/mail/outbox").json()["outgoing"][0]["status"] == "sent"
    picked = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Sent Items"}).json()
    assert picked["new"] == 3
    copy = _by_subject(mail_app, account["id"], "Offsite agenda", folder="Sent Items")
    assert copy["from"]["address"] == "morgan.lee@contoso.example" and [a["name"] for a in copy["attachments"]] == ["agenda.csv"]


def test_a_reply_threads_and_marks_the_original_answered(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    original = _by_subject(mail_app, account["id"], "RE: Launch checklist")
    queued = mail_app.post("/api/mail/send", json={
        "accountId": account["id"], "to": ["daniel.okafor@contoso.example"], "subject": "RE: Launch checklist",
        "html": "<p>Monday works.</p>", "replyToId": original["id"], "delaySeconds": 0}).json()
    assert mailwork.send_due() == 1 and queued["outgoing"]["replyToId"] == original["id"]
    sent = mailbox.sent[-1]
    assert sent.HTMLBody.index("Monday works.") < sent.HTMLBody.index("divRplyFwdMsg")
    assert sent.PropertyAccessor.GetProperty(fake_outlook.PR_IN_REPLY_TO_ID) == "<launch-3@contoso.example>"
    db = SessionLocal()
    try:
        assert db.get(MailMessage, original["id"]).answered is True
    finally:
        db.close()
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Sent Items"})
    copies = [m for m in _messages(mail_app, account["id"], folder="Sent Items") if m["subject"] == "RE: Launch checklist"]
    assert len(copies) == 2


def test_a_reply_written_on_the_page_keeps_its_own_quote_only(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    original = _by_subject(mail_app, account["id"], "Contract renewal for Fabrikam")
    html = ("<div>Tuesday at 10.</div><div><br></div><div>On Nov 18, 2026, Anna Berg wrote:</div>"
            "<blockquote><div>Our contract renews on January 1.</div></blockquote>")
    mail_app.post("/api/mail/send", json={"accountId": account["id"], "to": ["anna.berg@fabrikam.example"],
                                          "subject": "RE: Contract renewal for Fabrikam", "html": html, "replyToId": original["id"],
                                          "delaySeconds": 0})
    assert mailwork.send_due() == 1
    sent = mailbox.sent[-1]
    assert "divRplyFwdMsg" not in sent.HTMLBody and sent.HTMLBody.count("<blockquote>") == 1
    assert sent.HTMLBody.index("Tuesday at 10.") < sent.HTMLBody.index("<blockquote>")
    assert sent.PropertyAccessor.GetProperty(fake_outlook.PR_IN_REPLY_TO_ID) == "<renewal-77@fabrikam.example>", "still threaded"
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Sent Items"})
    copy = next(m for m in _messages(mail_app, account["id"], folder="Sent Items")
                if m["subject"] == "RE: Contract renewal for Fabrikam")
    assert copy["snippet"].startswith("Tuesday at 10."), "the list and the chat see what was written"


def test_a_forward_sends_the_chosen_files_once(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    budget = _by_subject(mail_app, account["id"], "Q4 budget review")
    queued = mail_app.post("/api/mail/send", json={
        "accountId": account["id"], "to": ["lena.fischer@contoso.example"], "subject": "FW: Q4 budget review", "body": "For you.",
        "forwardOfId": budget["id"], "forwardAttachments": [0], "delaySeconds": 0}).json()
    assert queued["outgoing"]["replyToId"] is None
    assert mailwork.send_due() == 1
    sent = mailbox.sent[-1]
    assert [a.FileName for a in sent.Attachments] == ["q4-budget.pdf"] and sent.Subject == "FW: Q4 budget review"
    assert sent.PropertyAccessor.GetProperty(fake_outlook.PR_INTERNET_REFERENCES) == "<budget-q4@contoso.example>"
    assert "For you." in sent.HTMLBody


def test_a_send_outlook_refuses_is_recorded(mail_app, account, mailbox) -> None:  # noqa: F811
    queued = mail_app.post("/api/mail/send", json={"accountId": account["id"], "to": ["a@x.example"], "subject": "x", "body": "x",
                                                   "delaySeconds": 0}).json()
    mailbox.stores.remove(mailbox.store(0))
    assert mailwork.send_due() == 1
    row = mail_app.get("/api/mail/outbox").json()["outgoing"][0]
    assert row["id"] == queued["outgoing"]["id"] and row["status"] == "queued" and "not open in Outlook" in row["error"]


def test_the_chat_tools_queue_for_outlook_too(mail_app, account, synced, db) -> None:  # noqa: F811
    assert [m["subject"] for m in mailservice.list_messages(db, query="budget")] == ["Q4 budget review"]
    outgoing = mailservice.queue_send(db, {"to": ["lena.fischer@contoso.example"], "subject": "From chat", "body": "Hello"})
    assert outgoing["status"] == "queued" and outgoing["accountId"] == account["id"]


# The worker.


def test_the_worker_polls_outlook_without_idle(mail_app, account, mailbox) -> None:  # noqa: F811
    arrived = mailwork._fetch_once(account["id"], {"mailSyncLimit": 50, "mailKeepAttachments": "new"})
    assert arrived >= 8 + 1, "INBOX and the first folders in rotation"
    assert mailwork._wait_for_mail(account["id"]) is False, "Outlook accounts have no IDLE"
    assert mailwork._is_outlook(account["id"]) is True and mailwork.OUTLOOK_MIN_POLL == 60


def test_backfill_fetches_older_mail_in_batches(mail_app, account, mailbox) -> None:  # noqa: F811
    for day in range(1, 6):
        item = mailbox.deliver("Archive", subject=f"Old report {day}", sender="priya.raman@contoso.example", to=[mailbox.owner_address],
                               message_id=f"<old-{day}@contoso.example>", body="x")
        item.ReceivedTime = item.LastModificationTime = fake_outlook.dt.datetime(2026, 10, day, 9, 0)
    _set("mailSyncLimit", 2)
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Archive"})
    assert len(_messages(mail_app, account["id"], folder="Archive")) == 2
    mail_app.post(f"/api/mail/accounts/{account['id']}/backfill", json={"folder": "Archive"})
    from src import mailsync

    db = SessionLocal()
    try:
        stored, remaining, _rows = mailsync.backfill_batch(db, db.get(MailAccount, account["id"]), folder="Archive", batch=2)
    finally:
        db.close()
    assert (stored, remaining) == (2, 2)
    assert mailwork._backfill_once(account["id"], {"mailKeepAttachments": "new"}) == 0
    assert len(_messages(mail_app, account["id"], folder="Archive")) == 6


def test_removing_an_outlook_account_takes_only_the_copy(mail_app, account, synced, mailbox) -> None:  # noqa: F811
    assert mail_app.delete(f"/api/mail/accounts/{account['id']}").json() == {"ok": True, "deletedMessages": 8}
    assert len(mailbox.subjects("Inbox")) == 9, "Outlook keeps its mail"


def test_the_new_columns_are_added_to_an_old_database(tmp_path: Path, monkeypatch) -> None:
    from core import config, database

    path = tmp_path / "data"
    path.mkdir()
    old = sqlite3.connect(path / "athena-lite.db")
    old.execute("CREATE TABLE mail_accounts (id VARCHAR(32) PRIMARY KEY, name VARCHAR(120), host VARCHAR(255), created_at INTEGER)")
    old.execute("CREATE TABLE mail_messages (id VARCHAR(32) PRIMARY KEY, account_id VARCHAR(32), folder VARCHAR(255), uid INTEGER, created_at INTEGER)")
    old.execute("CREATE TABLE mail_outgoing (id VARCHAR(32) PRIMARY KEY, account_id VARCHAR(32), status VARCHAR(16), created_at INTEGER)")
    old.commit()
    old.close()
    monkeypatch.setenv("ATHENA_LITE_DATA_DIR", str(path))
    database.dispose()
    config.reload()
    try:
        database.init_db()
        connection = sqlite3.connect(path / "athena-lite.db")
        columns = {table: {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                   for table in ("mail_accounts", "mail_messages", "mail_outgoing")}
        assert {"provider", "outlook_store", "outlook_sync_json"} <= columns["mail_accounts"]
        assert {"remote_id", "remote_folder"} <= columns["mail_messages"] and "forward_of_id" in columns["mail_outgoing"]
    finally:
        database.dispose()
        monkeypatch.undo()
        config.reload()


def test_two_first_syncs_at_once_store_each_mail_once(account, monkeypatch) -> None:
    # Adding a mailbox wakes the worker and the page asks for a sync too.
    import threading
    import time

    from src import mailsync

    bridge = outlookbridge.default()
    slow_read = bridge.read_folder

    def read_folder(*args, **kwargs):
        time.sleep(0.2)
        return slow_read(*args, **kwargs)

    monkeypatch.setattr(bridge, "read_folder", read_folder)
    errors: list[BaseException] = []
    start = threading.Barrier(2)

    def sync() -> None:
        db = SessionLocal()
        try:
            start.wait()
            mailsync.sync_folder(db, db.get(MailAccount, account["id"]), folder="INBOX")
        except BaseException as exc:  # noqa: BLE001  reported below
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=sync) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert errors == []
    db = SessionLocal()
    try:
        rows = db.query(MailMessage).filter_by(account_id=account["id"], folder="INBOX").all()
        # Eight mails; the ninth Inbox item is a meeting invitation.
        assert len(rows) == 8 and len({row.remote_id for row in rows}) == 8
    finally:
        db.close()
