"""The mail API end to end: the app's test client against the fake IMAP and
SMTP servers."""

from __future__ import annotations

import email
import email.policy
import json
from pathlib import Path

import httpx
import pytest

from core.database import MailAccount, MailOutgoing, SessionLocal, set_pref
from src import livehooks, mailservice, mailwork
from tests.fake_mail_server import TEST_ADDRESS, TEST_PASSWORD
from tests.mailfixtures import account, account_payload, mail_app, mail_server, synced  # noqa: F401  pytest fixtures

pytestmark = pytest.mark.usefixtures("mail_server")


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


# Accounts.


def test_an_account_is_saved_without_ever_returning_its_password(mail_app, mail_server) -> None:  # noqa: F811
    saved = mail_app.post("/api/mail/accounts", json=account_payload(mail_server, smtpPassword="smtp-secret-99"))
    assert saved.status_code == 200
    item = saved.json()["account"]
    assert item["passwordSaved"] is True and item["smtpPasswordSaved"] is True and item["canSend"] is True
    listed = mail_app.get("/api/mail/accounts")
    for text in (saved.text, listed.text):
        assert TEST_PASSWORD not in text and "smtp-secret-99" not in text
    body = listed.json()
    assert [a["id"] for a in body["accounts"]] == [item["id"]]
    assert body["settings"]["mailRender"] == "always" and body["settings"]["mailSendMode"] == "undo"
    assert not {"mailTriage", "oauth", "mailAutoRules"} & set(body["settings"])
    again = mail_app.post("/api/mail/accounts", json=account_payload(mail_server))
    assert again.json()["account"]["id"] == item["id"], "the same mailbox saved twice is one account"


def test_editing_keeps_the_saved_password(mail_app, mail_server, account) -> None:  # noqa: F811
    edited = mail_app.post("/api/mail/accounts", json={**account_payload(mail_server, password=""), "id": account["id"], "name": "Bakery"})
    assert edited.json()["account"]["name"] == "Bakery" and edited.json()["account"]["passwordSaved"]
    assert mail_app.post(f"/api/mail/accounts/{account['id']}/test").json()["ok"] is True


def test_a_server_is_needed_and_microsoft_is_explained(mail_app) -> None:  # noqa: F811
    assert mail_app.post("/api/mail/accounts", json={"password": "x"}).status_code == 400
    refused = mail_app.post("/api/mail/accounts", json={"address": "someone" + "@outlook.com", "password": "x"})
    assert refused.status_code == 400 and "Microsoft sign-in" in refused.json()["error"]["message"]


def test_servers_are_filled_in_from_the_address(mail_app) -> None:  # noqa: F811
    saved = mail_app.post("/api/mail/accounts", json={"address": "someone" + "@fastmail.com", "password": "app-pass"}).json()["account"]
    assert (saved["host"], saved["port"], saved["smtpHost"], saved["smtpPort"]) == ("imap.fastmail.com", 993, "smtp.fastmail.com", 465)


def test_guess_route(mail_app) -> None:  # noqa: F811
    guessed = mail_app.get("/api/mail/guess", params={"email": "someone" + "@gmail.com"}).json()
    assert guessed["imapHost"] == "imap.gmail.com" and guessed["smtpPort"] == 465 and "app password" in guessed["note"]
    assert mail_app.get("/api/mail/guess", params={"email": "x"}).json()["imapHost"] == ""


def test_a_failed_test_says_why(mail_app, mail_server, account) -> None:  # noqa: F811
    bad = mail_app.post("/api/mail/accounts", json={**account_payload(mail_server, password="wrong-one"), "id": account["id"]})
    result = mail_app.post(f"/api/mail/accounts/{bad.json()['account']['id']}/test").json()
    assert result["ok"] is False and "refused the login" in result["error"] and "wrong-one" not in result["error"]


def test_the_guard_refuses_blocked_and_unlisted_hosts(mail_app) -> None:  # noqa: F811
    blocked = mail_app.post("/api/mail/accounts", json={"address": TEST_ADDRESS, "host": "169.254.169.254", "password": "x"}).json()["account"]
    result = mail_app.post(f"/api/mail/accounts/{blocked['id']}/test").json()
    assert result["ok"] is False and "169.254" in result["error"]
    _set("networkPolicy", "loopback")
    public = mail_app.post("/api/mail/accounts", json={"address": TEST_ADDRESS, "host": "imap.mail.example", "password": "x"}).json()["account"]
    result = mail_app.post(f"/api/mail/accounts/{public['id']}/test").json()
    assert result["ok"] is False and "this computer only" in result["error"]
    synced_reply = mail_app.post(f"/api/mail/accounts/{public['id']}/sync", json={})
    assert synced_reply.status_code == 403 and synced_reply.json()["error"]["kind"] == "egress-denied"


# Sync and reading.


def test_sync_stores_the_inbox_and_its_folders(mail_app, account, synced) -> None:  # noqa: F811
    assert synced["new"] == 8 and synced["unread"]["INBOX"] == 4
    names = {f["name"]: f for f in synced["folders"]}
    assert names["Trash"]["role"] == "trash" and "Kvitton & fakturor ö" in names
    again = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={}).json()
    assert again["new"] == 0 and again["fetched"] == 8
    other = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "Kvitton & fakturor ö"}).json()
    assert other["new"] == 1
    assert _messages(mail_app, account["id"], folder="Kvitton & fakturor ö")[0]["subject"] == "Kvitto 2291"


def test_the_list_filters_searches_and_pages(mail_app, account, synced) -> None:  # noqa: F811
    listed = mail_app.get("/api/mail/messages", params={"accountId": account["id"]}).json()
    assert listed["total"] == 8 and listed["more"] is False and listed["unread"] == {"INBOX": 4}
    assert [m["dateAt"] for m in listed["messages"]] == sorted((m["dateAt"] for m in listed["messages"]), reverse=True)
    unread = _messages(mail_app, account["id"], unread=True)
    assert len(unread) == 4 and all(not m["seen"] for m in unread)
    assert [m["subject"] for m in _messages(mail_app, account["id"], q="flyers invoice")] == ["Invoice 2026-114"]
    assert [m["subject"] for m in _messages(mail_app, account["id"], q="Ove driver")] == ["Re: Delivery window for Thursday"]
    assert _messages(mail_app, account["id"], q="50%") == []
    first = mail_app.get("/api/mail/messages", params={"accountId": account["id"], "limit": 3}).json()
    assert len(first["messages"]) == 3 and first["more"] is True
    rest = _messages(mail_app, account["id"], before=first["messages"][-1]["dateAt"])
    assert len(rest) == 5 and not {m["id"] for m in rest} & {m["id"] for m in first["messages"]}


def test_reading_a_message(mail_app, account, synced) -> None:  # noqa: F811
    news = _by_subject(mail_app, account["id"], "Your November roasts are here")
    read = mail_app.get(f"/api/mail/messages/{news['id']}").json()
    assert read["message"]["body"].startswith("November roasts") and read["render"] == "always"
    html = read["html"]
    assert "remote" not in html and html["blocked"] == 1 and html["pixels"] == 1
    dumped = json.dumps(html)
    assert "fjordcoffee.example/img" not in dumped and "script" not in dumped and "steal" not in dumped
    _set("mailRender", "text")
    assert "html" not in mail_app.get(f"/api/mail/messages/{news['id']}").json()
    assert mail_app.get("/api/mail/messages/nope").status_code == 404


def test_inline_images_are_served_from_the_message(mail_app, account, synced) -> None:  # noqa: F811
    logo = _by_subject(mail_app, account["id"], "New logo proofs")
    read = mail_app.get(f"/api/mail/messages/{logo['id']}").json()
    assert '"data-inline": "0"' in json.dumps(read["html"])
    image = mail_app.get(f"/api/mail/messages/{logo['id']}/inline/0")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png" and image.content.startswith(b"\x89PNG")
    assert mail_app.get(f"/api/mail/messages/{logo['id']}/inline/5").status_code == 404


def test_remote_images_come_through_the_guard_by_index(mail_app, account, synced, monkeypatch) -> None:  # noqa: F811
    from routes import mail_routes

    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.path.endswith("redirect.jpg"):
            return httpx.Response(302, headers={"location": "http://127.0.0.1:7300/api/mail/accounts"})
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8\xffJPEG")

    monkeypatch.setattr(mail_routes, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler), trust_env=False))
    news = _by_subject(mail_app, account["id"], "Your November roasts are here")
    image = mail_app.get(f"/api/mail/messages/{news['id']}/remote/0")
    assert image.status_code == 200 and image.content == b"\xff\xd8\xffJPEG" and image.headers["cache-control"] == "no-store"
    assert asked == ["https://news.fjordcoffee.example/img/november-hero.jpg"]
    assert mail_app.get(f"/api/mail/messages/{news['id']}/remote/1").status_code == 404, "the tracking pixel has no index"

    db = SessionLocal()
    try:
        row = db.get(mailservice.MailMessage, news["id"])
        row.html = '<img src="https://img.example/redirect.jpg" width="50" height="50"><img src="http://192.168.1.9/cam.jpg">'
        db.commit()
    finally:
        db.close()
    redirected = mail_app.get(f"/api/mail/messages/{news['id']}/remote/0")
    assert redirected.status_code == 403, "a redirect to this computer is refused"
    private = mail_app.get(f"/api/mail/messages/{news['id']}/remote/1")
    assert private.status_code == 403 and len(asked) == 2, "an address on your own network is never fetched"


def test_attachments_download_read_and_keep(mail_app, account, synced, env, mail_server) -> None:  # noqa: F811
    invoice = _by_subject(mail_app, account["id"], "Invoice 2026-114")
    assert [a["name"] for a in invoice["attachments"]] == ["invoice-2026-114.pdf", "items.csv"] and invoice["hasAttachments"]
    logins = mail_server.logins
    pdf = mail_app.get(f"/api/mail/messages/{invoice['id']}/attachments/0")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and "invoice-2026-114.pdf" in pdf.headers["content-disposition"]
    assert mail_server.logins == logins, "a kept attachment opens without the server"
    text = mail_app.get(f"/api/mail/messages/{invoice['id']}/attachments/0/text").json()
    assert text["kind"] == "pdf" and "Total due: 1,240.00 EUR" in text["text"]
    csv = mail_app.get(f"/api/mail/messages/{invoice['id']}/attachments/1/text").json()
    assert "| Flyer A5 two sides | 500 | 2.20 |" in csv["text"]
    assert mail_app.post(f"/api/mail/messages/{invoice['id']}/attachments/0/keep").status_code == 400, "no Vault yet"
    vault = env["home"] / "Vault"
    (vault / ".obsidian").mkdir(parents=True)
    _set("vaultPath", str(vault))
    kept = mail_app.post(f"/api/mail/messages/{invoice['id']}/attachments/0/keep").json()
    assert kept["path"] == "Attachments/invoice-2026-114.pdf" and (vault / kept["path"]).read_bytes().startswith(b"%PDF")
    second = mail_app.post(f"/api/mail/messages/{invoice['id']}/attachments/0/keep").json()
    assert second["path"] == "Attachments/invoice-2026-114 2.pdf"
    assert mail_app.get(f"/api/mail/messages/{invoice['id']}/attachments/9").status_code == 400


def test_an_attachment_not_kept_is_fetched_from_the_server(mail_app, account, mail_server) -> None:  # noqa: F811
    _set("mailKeepAttachments", "off")
    mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={})
    invoice = _by_subject(mail_app, account["id"], "Invoice 2026-114")
    logins = mail_server.logins
    csv = mail_app.get(f"/api/mail/messages/{invoice['id']}/attachments/1")
    assert csv.status_code == 200 and b"Flyer A5" in csv.content and mail_server.logins == logins + 1
    refetched = mail_app.post(f"/api/mail/messages/{invoice['id']}/refetch").json()
    assert refetched["ok"] and len(refetched["message"]["attachments"]) == 2


# Writing to the server.


def test_flags_are_set_here_and_on_the_server(mail_app, account, synced, mail_server) -> None:  # noqa: F811
    fika = _by_subject(mail_app, account["id"], "Fika på fredag?")
    changed = mail_app.patch(f"/api/mail/messages/{fika['id']}", json={"seen": True, "flagged": True}).json()
    assert changed["message"]["seen"] and changed["message"]["flagged"] and "serverError" not in changed
    stored = next(m for m in mail_server.store.folder("INBOX").messages if m.uid == fika["uid"])
    assert {"\\Seen", "\\Flagged"} <= stored.flags
    mail_app.patch(f"/api/mail/messages/{fika['id']}", json={"read": False, "starred": False})
    assert not {"\\Seen", "\\Flagged"} & stored.flags
    mail_server.stop()
    offline = mail_app.patch(f"/api/mail/messages/{fika['id']}", json={"seen": True}).json()
    assert offline["message"]["seen"] is True and "serverError" in offline


def test_move_and_delete_to_trash(mail_app, account, synced, mail_server) -> None:  # noqa: F811
    parcel = _by_subject(mail_app, account["id"], "Your parcel is on its way")
    moved = mail_app.post(f"/api/mail/messages/{parcel['id']}/move", json={"folder": "Archive"}).json()
    assert moved == {"ok": True, "movedTo": "Archive"}
    assert "Your parcel is on its way" in mail_server.store.subjects("Archive")
    assert parcel["id"] not in {m["id"] for m in _messages(mail_app, account["id"])}
    minutes = _by_subject(mail_app, account["id"], "Minutes from Tuesday's planning meeting")
    assert mail_app.delete(f"/api/mail/messages/{minutes['id']}").json()["movedTo"] == "Trash"
    assert "Minutes from Tuesday's planning meeting" in mail_server.store.subjects("Trash")
    assert len(mail_server.store.folder("INBOX").messages) == 6
    gone = _by_subject(mail_app, account["id"], "Delivery window for Thursday")
    assert mail_app.post(f"/api/mail/messages/{gone['id']}/move", json={"permanent": True}).json()["movedTo"] is None
    assert "Delivery window for Thursday" not in mail_server.store.subjects("INBOX")


def test_folders_are_made_and_removed(mail_app, account, mail_server) -> None:  # noqa: F811
    made = mail_app.post("/api/mail/folders", json={"accountId": account["id"], "name": "Leverantörer"}).json()
    assert "Leverantörer" in [f["name"] for f in made["folders"]]
    assert "Leverant&APY-rer" in mail_server.store.folders
    unconfirmed = mail_app.post("/api/mail/folders/delete", json={"accountId": account["id"], "name": "Leverantörer"})
    assert unconfirmed.status_code == 400
    removed = mail_app.post("/api/mail/folders/delete", json={"accountId": account["id"], "name": "Leverantörer", "confirm": "Leverantörer"})
    assert "Leverantörer" not in [f["name"] for f in removed.json()["folders"]]
    inbox = mail_app.post("/api/mail/folders/delete", json={"accountId": account["id"], "name": "INBOX", "confirm": "INBOX"})
    assert inbox.status_code == 502


# Sending.


def test_send_with_an_upload_threads_the_reply_and_files_it_in_sent(mail_app, account, synced, mail_server) -> None:  # noqa: F811
    reply_to = _by_subject(mail_app, account["id"], "Re: Delivery window for Thursday")
    upload = mail_app.post("/api/mail/uploads", data={"accountId": account["id"]},
                           files={"file": ("route.csv", b"stop,time\nBakery,07:00\n", "text/csv")}).json()["upload"]
    queued = mail_app.post("/api/mail/send", json={
        "accountId": account["id"], "to": ["Lena Brandt <lena@harbor-logistics.example>"], "bcc": ["ida@nordvik.example"],
        "subject": "Re: Delivery window for Thursday", "html": "<p>Thanks, <b>see you at 7</b>.</p><script>x()</script>",
        "attachmentIds": [upload["id"]], "replyToId": reply_to["id"],
    }).json()
    assert queued["outgoing"]["status"] == "queued" and queued["delaySeconds"] == 300, "the undo window is the default"
    assert mail_server.smtp_messages == [], "the route opens no socket"
    outbox = mail_app.get("/api/mail/outbox").json()["outgoing"]
    assert outbox[0]["attachments"][0]["name"] == "route.csv"

    db = SessionLocal()
    try:
        row = db.get(MailOutgoing, queued["outgoing"]["id"])
        row.send_at = 0
        db.commit()
    finally:
        db.close()
    assert mailwork.send_due() == 1
    sent = mail_server.smtp_messages[-1]
    assert "ida@nordvik.example" in sent["to"] and b"ida@nordvik.example" not in sent["data"]
    parsed = email.message_from_bytes(sent["data"], policy=email.policy.default)
    assert parsed["In-Reply-To"] == reply_to["messageId"]
    assert parsed["References"] == f"<delivery-1@harbor-logistics.example> <reply-1@nordvik.example> {reply_to['messageId']}"
    assert parsed["From"] == "Sara Nordvik <sara@nordvik.example>"
    assert [p.get_filename() for p in parsed.iter_attachments()] == ["route.csv"]
    assert "script" not in sent["data"].decode("utf-8", "replace")
    assert mail_server.store.subjects("Sent").count("Re: Delivery window for Thursday") == 2, "one old, one new: not filed twice"
    after = mail_app.get("/api/mail/outbox").json()["outgoing"][0]
    assert after["status"] == "sent" and after["attachments"] == []
    db = SessionLocal()
    try:
        assert db.get(mailservice.MailMessage, reply_to["id"]).answered is True
    finally:
        db.close()


def test_undo_cancel_and_clearing_the_outbox(mail_app, account, mail_server) -> None:  # noqa: F811
    queued = mail_app.post("/api/mail/send", json={"accountId": account["id"], "to": ["a@x.example"], "subject": "Oops", "body": "x"}).json()
    outgoing_id = queued["outgoing"]["id"]
    assert mail_app.delete(f"/api/mail/outbox/{outgoing_id}").status_code == 400, "a live one is cancelled first"
    assert mail_app.post(f"/api/mail/outbox/{outgoing_id}/cancel").json()["outgoing"]["status"] == "cancelled"
    assert mail_app.post(f"/api/mail/outbox/{outgoing_id}/cancel").status_code == 400
    assert mailwork.send_due() == 0 and mail_server.smtp_messages == []
    assert mail_app.delete(f"/api/mail/outbox/{outgoing_id}").json() == {"ok": True}
    assert mail_app.get("/api/mail/outbox").json()["outgoing"] == []


def test_sending_now_and_bad_addresses(mail_app, account, mail_server) -> None:  # noqa: F811
    bad = mail_app.post("/api/mail/send", json={"accountId": account["id"], "to": ["Lena"], "body": "x"})
    assert bad.status_code == 400 and "not an email address" in bad.json()["error"]["message"]
    assert mail_app.post("/api/mail/send", json={"accountId": account["id"], "body": "x"}).status_code == 400
    now = mail_app.post("/api/mail/send", json={"accountId": account["id"], "to": ["a@x.example"], "subject": "Now", "body": "x",
                                                "delaySeconds": 0}).json()
    assert now["delaySeconds"] == 0 and mailwork.send_due() == 1
    assert mail_server.smtp_messages[-1]["to"] == ["a@x.example"]


# Drafts.


def test_reply_drafts_and_new_drafts(mail_app, account, synced) -> None:  # noqa: F811
    fika = _by_subject(mail_app, account["id"], "Fika på fredag?")
    saved = mail_app.put(f"/api/mail/messages/{fika['id']}/draft", json={"body": "Ja, gärna!", "to": ["maja@lindqvist-co.example"]}).json()
    assert saved["draft"]["body"] == "Ja, gärna!" and saved["draft"]["to"] == ["maja@lindqvist-co.example"]
    assert mail_app.get(f"/api/mail/messages/{fika['id']}").json()["draft"]["body"] == "Ja, gärna!"
    made = mail_app.post("/api/mail/new-drafts", json={"accountId": account["id"], "to": ["erik@sandgrain-bakery.example"],
                                                       "subject": "Rye", "body": "Draft"}).json()["draft"]
    updated = mail_app.put(f"/api/mail/new-drafts/{made['id']}", json={"accountId": account["id"], "subject": "Rye loaves", "body": "v2"}).json()
    assert updated["draft"]["subject"] == "Rye loaves" and updated["draft"]["to"] == []
    drafts = mail_app.get("/api/mail/drafts", params={"accountId": account["id"]}).json()["drafts"]
    assert {d["kind"] for d in drafts} == {"reply", "new"}
    sent = mail_app.post("/api/mail/send", json={"accountId": account["id"], "to": ["erik@sandgrain-bakery.example"], "body": "v2",
                                                 "newDraftId": made["id"]})
    assert sent.status_code == 200
    assert [d["kind"] for d in mail_app.get("/api/mail/drafts").json()["drafts"]] == ["reply"]
    mail_app.delete(f"/api/mail/messages/{fika['id']}/draft")
    assert mail_app.get("/api/mail/drafts").json()["drafts"] == []
    assert mail_app.put("/api/mail/new-drafts/gone", json={"accountId": account["id"]}).status_code == 404


# Backfill, storage, removal.


def test_backfill_runs_in_batches_and_stops(mail_app, account, mail_server) -> None:  # noqa: F811
    for number in range(5):
        mail_server.deliver(f"Subject: Old {number}\r\nDate: Mon, 1 Jan 2024 10:00:00 +0000\r\n\r\nx\r\n".encode(), "Archive", ["\\Seen"])
    started = mail_app.post(f"/api/mail/accounts/{account['id']}/backfill", json={"folder": "Archive"}).json()
    assert started["account"]["backfill"]["running"] is True
    prefs = {"mailKeepAttachments": "new"}
    remaining = mailwork._backfill_once(account["id"], prefs)
    assert remaining == 0
    state = mail_app.get("/api/mail/accounts").json()["accounts"][0]["backfill"]
    assert state["done"] == 7 and state["running"] is False
    assert len(_messages(mail_app, account["id"], folder="Archive")) == 7
    stopped = mail_app.post(f"/api/mail/accounts/{account['id']}/backfill/stop").json()
    assert stopped["account"]["backfill"]["running"] is False


def test_the_worker_fetches_inbox_and_sweeps_other_folders(mail_app, account) -> None:  # noqa: F811
    mail_app.post(f"/api/mail/accounts/{account['id']}/test")
    arrived = mailwork._fetch_once(account["id"], {"mailSyncLimit": 50, "mailKeepAttachments": "new"})
    assert arrived >= 8 + 2  # INBOX plus at least Sent's two
    assert _messages(mail_app, account["id"], folder="Sent")


def test_storage_and_compact(mail_app, account, synced) -> None:  # noqa: F811
    storage = mail_app.get("/api/mail/storage").json()["storage"]
    assert storage["messages"] == 8 and storage["htmlBytes"] > 0 and storage["databaseBytes"] > 0
    compacted = mail_app.post("/api/mail/storage/compact", json={"days": 1}).json()
    assert compacted["messages"] >= 1 and compacted["storage"]["htmlBytes"] < storage["htmlBytes"]


def test_removing_an_account_takes_its_mail(mail_app, account, synced) -> None:  # noqa: F811
    removed = mail_app.delete(f"/api/mail/accounts/{account['id']}").json()
    assert removed == {"ok": True, "deletedMessages": 8}
    assert mail_app.get("/api/mail/accounts").json()["accounts"] == []
    assert mail_app.get("/api/mail/messages").json()["messages"] == []


# The service the chat tools call.


def test_mailservice_lists_reads_drafts_and_queues(mail_app, account, synced, db) -> None:  # noqa: F811
    listed = mailservice.list_messages(db, query="invoice")
    assert [m["subject"] for m in listed] == ["Invoice 2026-114"]
    assert set(listed[0]) == {"id", "accountId", "folder", "from", "to", "subject", "date", "snippet", "unread", "starred", "hasAttachments"}
    assert listed[0]["from"] == "Nordlicht Print <accounts@nordlicht-print.example>" and listed[0]["hasAttachments"]
    assert len(mailservice.list_messages(db, unread=True)) == 4
    assert len(mailservice.list_messages(db, folder=None, limit=3)) == 3
    message = mailservice.get_message(db, listed[0]["id"])
    assert "invoice 2026-114" in message["body"].lower() and [a["name"] for a in message["attachments"]] == ["invoice-2026-114.pdf", "items.csv"]
    draft = mailservice.save_new_draft(db, {"to": ["lena@harbor-logistics.example"], "subject": "Next week", "body": "Hi", "source": "chat"})
    assert draft["accountId"] == account["id"] and draft["source"] == "chat"
    assert mailservice.save_new_draft(db, {"id": draft["id"], "subject": "Next week, again"})["subject"] == "Next week, again"
    outgoing = mailservice.queue_send(db, {"to": ["lena@harbor-logistics.example"], "subject": "From chat", "body": "Hello"})
    assert outgoing["status"] == "queued" and outgoing["accountId"] == account["id"]


# Safety.


def test_no_response_ever_carries_a_password(mail_app, mail_server, account, synced) -> None:  # noqa: F811
    seen: list[str] = []
    for path in ("/api/mail/accounts", "/api/mail/outbox", "/api/mail/drafts", "/api/mail/storage", f"/api/mail/messages?accountId={account['id']}"):
        seen.append(mail_app.get(path).text)
    seen.append(mail_app.post(f"/api/mail/accounts/{account['id']}/test").text)
    seen.append(mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={}).text)
    seen.append(mail_app.post(f"/api/mail/accounts/{account['id']}/backfill", json={}).text)
    assert all(TEST_PASSWORD not in text for text in seen)
    db = SessionLocal()
    try:
        raw = db.execute(db.query(MailAccount.id).statement).all()
        stored = db.connection().exec_driver_sql("SELECT password FROM mail_accounts").scalar()
    finally:
        db.close()
    assert raw and TEST_PASSWORD not in str(stored), "the password is sealed on disk"


def test_mail_tables_publish_on_the_live_topic() -> None:
    for table in ("mail_accounts", "mail_messages", "mail_outgoing", "mail_new_drafts", "mail_drafts"):
        assert livehooks.TOPICS[table] == "mail"


def test_saving_an_account_publishes_mail(mail_app, mail_server) -> None:  # noqa: F811
    from src import live

    mail_app.post("/api/mail/accounts", json=account_payload(mail_server))
    frames = live._replay(0)
    assert any("event: mail" in frame for frame in frames)


def test_the_mail_tables_are_added_to_an_old_database(tmp_path: Path, monkeypatch) -> None:
    import sqlite3

    from core import config, database

    path = tmp_path / "data"
    path.mkdir()
    old = sqlite3.connect(path / "athena-lite.db")
    old.execute("CREATE TABLE mail_accounts (id VARCHAR(32) PRIMARY KEY, name VARCHAR(120), address VARCHAR(255), host VARCHAR(255), created_at INTEGER)")
    old.commit()
    old.close()
    monkeypatch.setenv("ATHENA_LITE_DATA_DIR", str(path))
    database.dispose()
    config.reload()
    try:
        database.init_db()
        columns = {row[1] for row in sqlite3.connect(path / "athena-lite.db").execute("PRAGMA table_info(mail_accounts)")}
        assert {"password", "smtp_host", "backfill_json", "signature"} <= columns
    finally:
        database.dispose()
        monkeypatch.undo()
        config.reload()


def test_a_forward_carries_the_thread_and_the_files(mail_app, account, synced, mail_server) -> None:  # noqa: F811
    invoice = _by_subject(mail_app, account["id"], "Invoice 2026-114")
    queued = mail_app.post("/api/mail/send", json={
        "accountId": account["id"], "to": ["ida@nordvik.example"], "subject": "Fwd: Invoice 2026-114", "body": "For the books.",
        "forwardOfId": invoice["id"], "forwardAttachments": [0, 1], "delaySeconds": 0,
    }).json()
    assert queued["outgoing"]["replyToId"] is None
    assert mailwork.send_due() == 1
    parsed = email.message_from_bytes(mail_server.smtp_messages[-1]["data"], policy=email.policy.default)
    assert parsed["References"] == invoice["messageId"] and parsed["In-Reply-To"] is None
    assert [p.get_filename() for p in parsed.iter_attachments()] == ["invoice-2026-114.pdf", "items.csv"]


def test_the_worker_starts_waits_for_mail_and_stops(mail_app, account, mail_server, monkeypatch) -> None:  # noqa: F811
    import asyncio
    import threading

    timer = threading.Timer(0.3, lambda: mail_server.deliver(b"Subject: Pushed\r\n\r\nHi\r\n"))
    timer.start()
    assert mailwork._wait_for_mail(account["id"]) is True

    monkeypatch.setenv("ATHENA_LITE_MAIL_WORKER", "1")
    monkeypatch.setattr(mailwork, "IDLE_SECONDS", 1.0)

    async def run() -> int:
        worker = await mailwork.start_worker()
        assert worker is not None and len(worker.tasks) == 3
        mailwork.notify_accounts_changed()
        for _ in range(100):
            await asyncio.sleep(0.05)
            if _messages(mail_app, account["id"]):
                break
        await mailwork.stop_worker()
        return len(_messages(mail_app, account["id"]))

    assert asyncio.run(run()) >= 9
    assert mailwork.worker is None
    monkeypatch.setenv("ATHENA_LITE_MAIL_WORKER", "0")
    assert asyncio.run(mailwork.start_worker()) is None
