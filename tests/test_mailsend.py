"""Composing and sending: threading headers, attachments, Bcc, the guard, and
guessing servers from an address."""

from __future__ import annotations

import email
import email.policy
import smtplib
from types import SimpleNamespace

import pytest

from core import egress
from core.egress import Guard, NetworkPolicy
from core.exceptions import BadRequest, EgressDenied, NetworkFailure
from src import mailsend
from tests.fake_mail_server import TEST_ADDRESS
from tests.mailfixtures import imap_account, mail_server  # noqa: F401  pytest fixture


def _file(name: str, data: bytes, content_type: str, *, inline: bool = False, content_id: str = "") -> SimpleNamespace:
    return SimpleNamespace(name=name, data=data, content_type=content_type, inline=inline, content_id=content_id)


def test_a_reply_carries_the_whole_thread() -> None:
    message = mailsend.build(sender=TEST_ADDRESS, sender_name="Sara Nordvik", to=["lena@harbor-logistics.example"],
                             subject="Re: Delivery", body="Thanks", in_reply_to="<b@x.example>", references="<a@x.example>")
    assert message["In-Reply-To"] == "<b@x.example>"
    assert message["References"] == "<a@x.example> <b@x.example>"
    assert message["From"] == "Sara Nordvik <sara@nordvik.example>"
    assert message["Message-ID"].endswith("@nordvik.example>"), "the id names the sender's domain, not this computer"


def test_bcc_is_never_a_header() -> None:
    message = mailsend.build(sender=TEST_ADDRESS, to=["a@x.example"], bcc=["secret@x.example"], subject="Hi", body="x")
    assert "Bcc" not in message and "secret" not in message.as_string()


def test_html_goes_with_a_text_part_and_files_are_attached() -> None:
    message = mailsend.build(
        sender=TEST_ADDRESS, to=["a@x.example"], subject="Files", body="See attached", html="<p>See <b>attached</b></p>",
        attachments=[_file("notes.csv", b"a,b\n1,2\n", "text/csv"),
                     _file("logo.png", b"\x89PNG....", "image/png", inline=True, content_id="logo@athena-lite.invalid")])
    parsed = email.message_from_bytes(message.as_bytes(), policy=email.policy.default)
    types = [part.get_content_type() for part in parsed.walk()]
    assert "text/plain" in types and "text/html" in types and "multipart/related" in types
    attached = [p for p in parsed.iter_attachments() if p.get_filename() == "notes.csv"]
    assert attached and attached[0].get_content() == "a,b\n1,2\n"
    logo = next(p for p in parsed.walk() if p.get_content_type() == "image/png")
    assert logo["Content-ID"] == "<logo@athena-lite.invalid>" and logo.get_content_disposition() == "inline"


def test_addresses_are_checked_and_deduplicated() -> None:
    assert mailsend.clean_addresses(["Lena <lena@x.example>", "LENA@x.example", "ida@x.example"]) == ["lena@x.example", "ida@x.example"]
    for bad in ("Lena", "lena@", "a@b", "a b@x.example"):
        with pytest.raises(BadRequest):
            mailsend.clean_address(bad)


def test_sending_through_the_fake_server(mail_server) -> None:  # noqa: F811
    account = imap_account(mail_server)
    message = mailsend.build(sender=TEST_ADDRESS, to=["lena@harbor-logistics.example"], cc=["ida@nordvik.example"],
                             subject="Thursday", body="See you at 7.")
    mailsend.send(account, message, bcc=["boss@nordvik.example"])
    sent = mail_server.smtp_messages[-1]
    assert sent["from"] == TEST_ADDRESS
    assert sent["to"] == ["lena@harbor-logistics.example", "ida@nordvik.example", "boss@nordvik.example"]
    assert b"boss@nordvik.example" not in sent["data"]
    assert "Thursday" in mail_server.store.subjects("Sent"), "the server files what it relayed in Sent"


def test_a_refused_recipient_is_reported(mail_server) -> None:  # noqa: F811
    message = mailsend.build(sender=TEST_ADDRESS, to=["lena@harbor-logistics.example", "nobody@refused.example"], subject="x", body="x")
    with pytest.raises(NetworkFailure) as caught:
        mailsend.send(imap_account(mail_server), message)
    assert "nobody@refused.example" in caught.value.message


def test_a_wrong_smtp_password_is_refused_without_echoing_it(mail_server) -> None:  # noqa: F811
    message = mailsend.build(sender=TEST_ADDRESS, to=["a@x.example"], subject="x", body="x")
    with pytest.raises(NetworkFailure) as caught:
        mailsend.send(imap_account(mail_server, password="wrong-secret"), message)
    assert "wrong-secret" not in caught.value.message and "refused the login" in caught.value.message


def test_the_guard_decides_before_any_smtp_socket(monkeypatch) -> None:
    def never(*_a, **_k):
        raise AssertionError("no socket may be opened")

    monkeypatch.setattr(smtplib, "SMTP", never)
    monkeypatch.setattr(smtplib, "SMTP_SSL", never)
    message = mailsend.build(sender=TEST_ADDRESS, to=["a@x.example"], subject="x", body="x")
    blocked = SimpleNamespace(address=TEST_ADDRESS, smtp_host="169.254.169.254", smtp_port=465, smtp_use_tls=True,
                              smtp_username="", username="", smtp_password="", password="pw")
    with pytest.raises(EgressDenied):
        mailsend.send(blocked, message)
    public = SimpleNamespace(**{**vars(blocked), "smtp_host": "smtp.mail.example", "smtp_port": 587, "smtp_use_tls": False})
    with pytest.raises(EgressDenied):
        mailsend.send(public, message, guard=Guard(NetworkPolicy.LOOPBACK_ONLY))
    with pytest.raises(egress.InvalidURL):
        egress.assert_service_allowed("smtp.mail.example", 25, service="smtp", tls=False)


def test_public_smtp_without_starttls_sends_nothing(monkeypatch) -> None:
    class NoTls:
        def __init__(self, *_a, **_k) -> None:
            self.closed = False

        def ehlo(self):
            return 250, b"ok"

        def has_extn(self, _name):
            return False

        def close(self):
            self.closed = True

        def login(self, *_a):
            raise AssertionError("the password must not be sent")

    monkeypatch.setattr(smtplib, "SMTP", NoTls)
    account = SimpleNamespace(address=TEST_ADDRESS, smtp_host="smtp.mail.example", smtp_port=587, smtp_use_tls=False,
                              smtp_username="", username=TEST_ADDRESS, smtp_password="", password="pw")
    with pytest.raises(NetworkFailure) as caught:
        mailsend.send(account, mailsend.build(sender=TEST_ADDRESS, to=["a@x.example"], subject="x", body="x"))
    assert "STARTTLS" in caught.value.message


@pytest.mark.parametrize(("domain", "imap", "smtp", "smtp_port", "supported"), [
    ("gmail.com", "imap.gmail.com", "smtp.gmail.com", 465, True),
    ("icloud.com", "imap.mail.me.com", "smtp.mail.me.com", 587, True),
    ("fastmail.com", "imap.fastmail.com", "smtp.fastmail.com", 465, True),
    ("outlook.com", "outlook.office365.com", "smtp.office365.com", 587, False),
    ("hotmail.co.uk", "outlook.office365.com", "smtp.office365.com", 587, False),
    ("live.com", "outlook.office365.com", "smtp.office365.com", 587, False),
    ("yahoo.com", "imap.mail.yahoo.com", "smtp.mail.yahoo.com", 465, True),
    ("gmx.de", "imap.gmx.net", "mail.gmx.net", 587, True),
    ("proton.me", "127.0.0.1", "127.0.0.1", 1025, True),
    ("nordvik.example", "imap.nordvik.example", "smtp.nordvik.example", 465, True),
])
def test_servers_are_guessed_from_the_address(domain, imap, smtp, smtp_port, supported) -> None:
    guessed = mailsend.guess_servers("someone" + "@" + domain)
    assert (guessed["imapHost"], guessed["smtpHost"], guessed["smtpPort"], guessed["supported"]) == (imap, smtp, smtp_port, supported)
    assert set(guessed) >= {"imapHost", "imapPort", "imapTls", "smtpHost", "smtpPort", "smtpTls", "note"}
    if not supported:
        assert "Microsoft sign-in" in guessed["note"]
    if domain == "proton.me":
        assert guessed["imapPort"] == 1143 and guessed["imapTls"] is False


def test_a_guess_needs_an_address() -> None:
    assert mailsend.guess_servers("not an address")["imapHost"] == ""
    assert mailsend.guess_smtp("imap.fastmail.com") == ("smtp.fastmail.com", 465, True)
