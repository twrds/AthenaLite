"""IMAP against the fake server: folders (with modified UTF-7 names), fetching
and parsing, flags, moving, deleting, appending, IDLE, and the guard."""

from __future__ import annotations

import threading
import time

import pytest

from core import netlog
from core.egress import Guard, NetworkPolicy
from core.exceptions import EgressDenied, InvalidURL, NetworkFailure
from src import mail
from tests.fake_mail_server import TEST_ADDRESS, FakeMailServer
from tests.mailfixtures import imap_account, mail_server  # noqa: F401  pytest fixture


@pytest.fixture
def imap(mail_server):  # noqa: F811
    connection = mail.connect(imap_account(mail_server))
    yield connection
    mail.close(connection)


def test_folders_come_with_their_roles_and_readable_names(imap) -> None:
    folders = {f.name: f for f in mail.list_folders(imap)}
    assert {"INBOX", "Sent", "Drafts", "Trash", "Archive", "Kvitton & fakturor ö"} <= set(folders)
    assert folders["Sent"].role == "sent" and folders["Trash"].role == "trash"
    assert mail.special_folders(list(folders.values()))["archive"] == "Archive"


def test_non_ascii_folders_round_trip(imap, mail_server) -> None:  # noqa: F811
    mail.create_folder(imap, "Arkiv ö/Möten")
    assert "Arkiv &APY-/M&APY-ten" in mail_server.store.folders, "the wire name is modified UTF-7"
    names = [f.name for f in mail.list_folders(imap)]
    assert "Arkiv ö/Möten" in names
    assert mail.encode_folder("Kvitton & fakturor ö") == "Kvitton &- fakturor &APY-"
    assert mail._decode_folder(mail.encode_folder("日本語 & ä")) == "日本語 & ä"
    mail.delete_folder(imap, "Arkiv ö/Möten")
    assert "Arkiv ö/Möten" not in [f.name for f in mail.list_folders(imap)]
    with pytest.raises(NetworkFailure):
        mail.delete_folder(imap, "INBOX")


def test_fetch_parses_the_seeded_inbox(imap) -> None:
    messages = {m.subject: m for m in mail.fetch(imap, "INBOX", limit=50)}
    assert len(messages) == 8
    invoice = messages["Invoice 2026-114"]
    assert [a["name"] for a in invoice.attachments] == ["invoice-2026-114.pdf", "items.csv"]
    assert invoice.files[0]["data"].startswith(b"%PDF")
    logo = messages["New logo proofs"]
    assert logo.inline and logo.inline[0]["cid"] == "logo-proof@birchwood-studio.example" and logo.flagged
    assert "Fika på fredag?" in messages, "an encoded subject is decoded"
    reply = messages["Re: Delivery window for Thursday"]
    assert reply.in_reply_to == "<reply-1@nordvik.example>" and "<delivery-1@harbor-logistics.example>" in reply.references
    assert messages["Your November roasts are here"].html and messages["Your November roasts are here"].seen


def test_fetching_reads_without_marking_read(imap, mail_server) -> None:  # noqa: F811
    mail.fetch(imap, "INBOX", limit=50)
    unseen = [m for m in mail_server.store.folder("INBOX").messages if "\\Seen" not in m.flags]
    assert len(unseen) == 4


def test_flags_reach_the_server(imap, mail_server) -> None:  # noqa: F811
    target = mail_server.store.folder("INBOX").messages[2]
    mail.set_flag(imap, "INBOX", target.uid, "\\Seen", on=True)
    mail.set_flag(imap, "INBOX", target.uid, "\\Flagged", on=True)
    assert {"\\Seen", "\\Flagged"} <= target.flags
    mail.set_flag(imap, "INBOX", target.uid, "\\Flagged", on=False)
    assert "\\Flagged" not in target.flags
    with pytest.raises(NetworkFailure):
        mail.set_flag(imap, "INBOX", target.uid, "\\Deleted", on=True)
    assert mail.unread_counts(imap, ["INBOX"]) == {"INBOX": 3}


def test_move_and_delete(imap, mail_server) -> None:  # noqa: F811
    inbox = mail_server.store.folder("INBOX")
    first, second = inbox.messages[0].uid, inbox.messages[1].uid
    mail.move(imap, "INBOX", first, "Archive")
    assert first not in [m.uid for m in inbox.messages]
    assert len(mail_server.store.folder("Archive").messages) == 3
    mail.delete_message(imap, "INBOX", second)
    assert len(inbox.messages) == 6
    with pytest.raises(NetworkFailure):
        mail.move(imap, "INBOX", inbox.messages[0].uid, "")


def test_move_falls_back_to_copy_when_move_is_refused(imap, mail_server, monkeypatch) -> None:  # noqa: F811
    real = imap.uid

    def no_move(command, *args):
        if command == "MOVE":
            return "NO", [b"MOVE not supported"]
        return real(command, *args)

    monkeypatch.setattr(imap, "uid", no_move)
    uid = mail_server.store.folder("INBOX").messages[0].uid
    mail.move(imap, "INBOX", uid, "Trash")
    assert uid not in [m.uid for m in mail_server.store.folder("INBOX").messages]
    assert len(mail_server.store.folder("Trash").messages) == 2


def test_append_to_sent(imap, mail_server) -> None:  # noqa: F811
    raw = b"From: sara@nordvik.example\r\nSubject: Copy for Sent\r\nMessage-ID: <copy-1@nordvik.example>\r\n\r\nHello\r\n"
    mail.append(imap, "Sent", raw)
    mail.append(imap, "Sent", raw)
    assert mail_server.store.subjects("Sent").count("Copy for Sent") == 1, "the same Message-ID is stored once"
    stored = mail_server.store.find("Sent", "<copy-1@nordvik.example>")
    assert stored is not None and "\\Seen" in stored.flags


def test_attachment_fetched_by_position(imap) -> None:
    uid = next(m.uid for m in mail.fetch(imap, "INBOX", limit=50) if m.subject == "Invoice 2026-114")
    name, mime, data = mail.fetch_attachment(imap, "INBOX", uid, 1)
    assert (name, mime) == ("items.csv", "text/csv") and b"Flyer A5" in data


def test_idle_wakes_on_new_mail(mail_server) -> None:  # noqa: F811
    connection = mail.connect(imap_account(mail_server))
    try:
        assert mail.supports_idle(connection)
        timer = threading.Timer(0.3, lambda: mail_server.deliver(b"Subject: New\r\n\r\nHi\r\n"))
        timer.start()
        started = time.monotonic()
        assert mail.idle(connection, "INBOX", timeout=5) is True
        assert time.monotonic() - started < 4
        assert mail.unread_counts(connection, ["INBOX"]) == {"INBOX": 5}, "the connection still works after DONE"
    finally:
        mail.close(connection)


def test_idle_is_not_assumed() -> None:
    with FakeMailServer(idle=False) as server:
        connection = mail.connect(imap_account(server))
        try:
            assert not mail.supports_idle(connection)
        finally:
            mail.close(connection)


def test_a_wrong_password_says_so(mail_server) -> None:  # noqa: F811
    with pytest.raises(NetworkFailure) as caught:
        mail.connect(imap_account(mail_server, password="not-it"))
    assert "refused the login" in caught.value.message and "not-it" not in caught.value.message


def test_a_public_host_without_tls_is_refused_before_connecting(mail_server, monkeypatch) -> None:  # noqa: F811
    import imaplib

    def never(*_a, **_k):
        raise AssertionError("no socket may be opened")

    monkeypatch.setattr(imaplib, "IMAP4", never)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", never)
    account = imap_account(mail_server, host="203.0.113.7", port=143, use_tls=False)
    # Plain IMAP to a public host means STARTTLS is required; this server is
    # never reached, so the guard decides first.
    from core import egress

    with pytest.raises(InvalidURL):
        egress.assert_service_allowed("203.0.113.7", 143, service="imap", tls=False)
    with pytest.raises(EgressDenied):
        mail.connect(imap_account(mail_server, host="169.254.169.254", port=993, use_tls=True))
    with pytest.raises(EgressDenied):
        mail.connect(account, guard=Guard(NetworkPolicy.LOOPBACK_ONLY))


def test_the_connection_is_in_the_egress_log(mail_server, env) -> None:  # noqa: F811
    from core.database import EgressEvent, SessionLocal

    netlog.configure("all")
    mail.close(mail.connect(imap_account(mail_server)))
    netlog.flush()
    db = SessionLocal()
    try:
        rows = db.query(EgressEvent).filter(EgressEvent.method == "IMAP").all()
    finally:
        db.close()
    assert rows and rows[0].host == "127.0.0.1" and rows[0].path == f":{mail_server.imap_port}"


def test_loopback_plain_imap_is_allowed_but_not_under_this_computer_only(mail_server) -> None:  # noqa: F811
    mail.close(mail.connect(imap_account(mail_server), guard=Guard(NetworkPolicy.LOOPBACK_ONLY)))
    assert mail_server.logins == 1
    assert TEST_ADDRESS


def test_parsing_survives_bad_dates_and_huge_bodies() -> None:
    raw = b"From: a@b.example\r\nDate: not a date\r\nSubject: x\r\n\r\n" + b"y" * (mail.MAX_BODY_CHARS + 10)
    parsed = mail.parse_message(raw, uid=1)
    assert parsed.date_at is None and parsed.body.endswith("[truncated, the rest is on the server]")
