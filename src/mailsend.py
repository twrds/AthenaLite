"""SMTP: composing and sending.

Its own file, away from `src/mail.py`, because reading someone's mail and
sending mail as them are different powers and the read path should still be
auditable on its own. Nothing in `mail.py` imports this.

**Sending is always something a person did.** A message becomes an outgoing
row only through `POST /api/mail/send` (or `mailservice.queue_send`, which a
chat tool reaches only after the person said yes), and only the worker in
`src/mailwork.py` turns that row into a socket.

**The undo window is a row, not a timer.** `MailOutgoing.send_at` is a
timestamp the worker respects. Closing the tab during those five minutes does
not send early, does not cancel, and does not lose the message, which a
`setTimeout` in a browser cannot promise.

**TLS is not optional on the public internet.** `assert_service_allowed`
refuses a plaintext connection to a public host under every policy, and this
module additionally requires STARTTLS to actually succeed when it asked for
it. A submission password going out in the clear because a server declined an
upgrade is not a degraded mode; it is the failure the guard exists to
prevent.
"""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Any

from core import netlog
from core.egress import Guard, HostScope, assert_service_allowed, classify_host
from core.exceptions import AthenaError, BadRequest
from core.exceptions import NetworkFailure as UpstreamFailure

log = logging.getLogger("athena.mailsend")

TIMEOUT = 30

#: Recipients in one message. Not a protocol limit, a guard against a
#: mis-parsed address list turning into a mass mailing.
MAX_RECIPIENTS = 100

#: The body, in characters. Long enough for anything anyone writes by hand.
MAX_BODY_CHARS = 500_000

#: A pragmatic address check. Deliberately not RFC 5322, that grammar accepts
#: things no mail server does, and the goal here is to catch "Anna" and
#: "anna@" before they become a bounce an hour later.
ADDRESS = re.compile(r"^[^@\s,;<>]+@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$")


def clean_address(raw: str) -> str:
    """Normalise one recipient, or raise with the address in the message."""
    _, address = parseaddr(str(raw or "").strip())
    address = address.strip()
    if not address or not ADDRESS.match(address):
        # A BadRequest, not an UpstreamFailure: nothing upstream has been
        # contacted, and "Anna is not an email address" is a 400 the compose
        # window can show inline rather than a 502 about a server.
        raise BadRequest(f"'{raw}' is not an email address.")
    return address


def clean_addresses(values: Any) -> list[str]:
    """A recipient list, de-duplicated, order preserved.

    Order is kept because the To line is something the recipient reads, and
    a set would reorder it differently on every send.
    """
    out: list[str] = []
    for value in values or []:
        address = clean_address(value)
        if address.lower() not in {a.lower() for a in out}:
            out.append(address)
    if len(out) > MAX_RECIPIENTS:
        raise BadRequest(f"That is {len(out)} recipients. The limit is {MAX_RECIPIENTS}; send it in batches.")
    return out


def build(
    *,
    sender: str,
    sender_name: str = "",
    to: list[str],
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    subject: str = "",
    body: str = "",
    html: str = "",
    attachments: list[Any] | None = None,
    in_reply_to: str = "",
    references: str = "",
) -> EmailMessage:
    """Compose the message.

    **There is always a plain-text part.** A formatted message goes out as
    `multipart/alternative`, the HTML *and* the text rendering of it, never
    as HTML alone. A message with no text alternative is one that some clients
    show as an attachment, some filters score as spam, and some screen readers
    cannot read at all. An unformatted message is still a single text part,
    with no multipart wrapper at all.

    **Nothing in an outgoing message fetches anything.** Inline images are
    `cid:` parts carried in the message itself, so opening it makes no request
    to anybody and cannot report back that it was opened. `src/mailcompose.py`
    removes remote images before the HTML gets here; this function has no way
    to add one.

    Bcc is passed to the transport as a recipient and **never written as a
    header**, a Bcc header that survives into the sent message is the single
    most consequential bug this file could have.
    """
    if len(body or "") > MAX_BODY_CHARS:
        raise BadRequest("That message is too long to send.")

    message = EmailMessage()
    message["From"] = (
        str(Address(display_name=sender_name, addr_spec=sender)) if sender_name else sender
    )
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject or ""
    message["Date"] = formatdate(localtime=True)
    # The domain is taken from the sender rather than the machine's hostname,
    # which would otherwise leak the name of a laptop into every message.
    message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1] or "athena-lite.invalid")

    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        # Threading wants the whole chain. Appending rather than replacing is
        # what keeps a long conversation in one thread in the recipient's
        # client rather than splitting it at the reply.
        chain = " ".join(part for part in [references, in_reply_to] if part).strip()
        if chain:
            message["References"] = chain
    elif references.strip():
        # A forward: no reply, but it stays with its conversation.
        message["References"] = references.strip()

    message.set_content(body or "")

    # `add_alternative` turns the message into `multipart/alternative` with the
    # text part already in it, which is why the text is set first and
    # unconditionally. Order matters to the recipient's client: the last
    # alternative is the preferred one, so HTML has to come second.
    if html:
        message.add_alternative(html, subtype="html")

    inline = [a for a in (attachments or []) if getattr(a, "inline", False)]
    files = [a for a in (attachments or []) if not getattr(a, "inline", False)]

    # An inline image is `related` to the body, not attached to the message -
    # the distinction is what stops a mail client listing the signature logo
    # as a downloadable file under the text.
    for item in inline:
        maintype, _, subtype = (item.content_type or "image/png").partition("/")
        message.get_payload()[-1].add_related(
            item.data or b"",
            maintype=maintype or "image",
            subtype=subtype or "png",
            cid=f"<{item.content_id}>",
            filename=item.name or "image",
            # Explicit, because passing a filename otherwise makes this
            # `Content-Disposition: attachment`, and an inline image marked
            # as an attachment is one that shows up *twice*: in the body and
            # again in the client's list of files at the bottom.
            disposition="inline",
        )

    for item in files:
        maintype, _, subtype = (
            item.content_type or "application/octet-stream"
        ).partition("/")
        message.add_attachment(
            item.data or b"",
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=item.name or "attachment",
        )

    return message


def _connect(account: Any, *, guard: Guard | None = None) -> smtplib.SMTP:
    """Open an authenticated submission connection, or raise something readable.

    `smtp_use_tls` False means STARTTLS: required on a public host, tried on
    your own network, skipped on this computer.
    """
    host = (account.smtp_host or "").strip()
    if not host:
        raise UpstreamFailure("This account has no outgoing server. Add one in Settings, Mail.")

    implicit_tls = account.smtp_use_tls is not False
    port = int(account.smtp_port or (465 if implicit_tls else 587))
    scope = classify_host(host)
    needs_starttls = not implicit_tls and scope is HostScope.PUBLIC
    encrypted = implicit_tls or needs_starttls

    assert_service_allowed(host, port, service="smtp", tls=encrypted, guard=guard)
    netlog.note_service(host, port, "smtp", tls=encrypted)

    context = ssl.create_default_context()
    try:
        # EHLO names the sender's domain, never this computer's name.
        local = (account.address or "").rsplit("@", 1)[-1] or "localhost"
        if implicit_tls:
            client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context, local_hostname=local)
        else:
            client = smtplib.SMTP(host, port, timeout=TIMEOUT, local_hostname=local)
            client.ehlo()
            if client.has_extn("starttls") and scope is not HostScope.LOOPBACK:
                client.starttls(context=context)
                client.ehlo()
            elif needs_starttls:
                client.close()
                raise UpstreamFailure(
                    f"{host} does not offer STARTTLS, so your password would be sent in the clear. Nothing was sent."
                )
    except AthenaError:
        raise
    except (OSError, smtplib.SMTPException) as exc:
        raise UpstreamFailure(f"Could not reach {host}:{port}. Check the outgoing server and port.") from exc

    username = (account.smtp_username or account.username or account.address or "").strip()
    password = account.smtp_password or account.password or ""
    if username and password:
        try:
            client.login(username, password)
        except smtplib.SMTPException as exc:
            client.close()
            raise UpstreamFailure(
                f"{host} refused the login. If the account uses 2-step verification, use an app password."
            ) from exc

    return client


def send(account: Any, message: EmailMessage, *, bcc: list[str] | None = None, guard: Guard | None = None) -> None:
    """Hand the message to the server. Raises with the server's own words on
    anything that goes wrong, so the outbox row can show it."""
    sender = (account.address or account.smtp_username or account.username or "").strip()
    if not sender:
        raise UpstreamFailure("This account has no address to send from.")

    recipients = list(message.get_all("To", [])) + list(message.get_all("Cc", []))
    everyone = clean_addresses(
        [part for header in recipients for part in str(header).split(",") if part.strip()] + list(bcc or [])
    )
    if not everyone:
        raise UpstreamFailure("There is nobody to send this to.")

    client = _connect(account, guard=guard)
    try:
        refused = client.send_message(message, from_addr=sender, to_addrs=everyone)
        if refused:
            names = ", ".join(sorted(refused))
            raise UpstreamFailure(f"The server would not accept {names}. The rest of the message was sent.")
    except AthenaError:
        raise
    except smtplib.SMTPException as exc:
        raise UpstreamFailure(f"The server refused the message: {exc}") from exc
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001  defensive
            client.close()


def guess_smtp(imap_host: str) -> tuple[str, int, bool]:
    """A sensible outgoing server from the incoming one.

    Only a prefill for the settings form, it is shown in an editable field
    and never used without the user seeing it. `imap.fastmail.com` to
    `smtp.fastmail.com` covers most providers, and the ones it does not are
    exactly the ones people already know the answer for.
    """
    host = (imap_host or "").strip().lower()
    if not host:
        return "", 465, True
    for prefix in ("imap.", "mail.", "imap-mail.", "in."):
        if host.startswith(prefix):
            return "smtp." + host[len(prefix) :], 465, True
    return host, 465, True


#: Known providers: (domains, domain prefixes, settings). `smtpTls` False means
#: STARTTLS on 587. Only a prefill for fields the person can see and change.
_MICROSOFT_NOTE = "Microsoft accounts need a Microsoft sign-in, which Project Athena does not have. This account cannot be added."
_PROVIDERS: list[tuple[set[str], tuple[str, ...], dict[str, Any]]] = [
    ({"gmail.com", "googlemail.com"}, (), {
        "provider": "gmail", "imapHost": "imap.gmail.com", "imapPort": 993, "imapTls": True,
        "smtpHost": "smtp.gmail.com", "smtpPort": 465, "smtpTls": True,
        "note": "Gmail needs an app password. Turn on 2-step verification first."}),
    ({"icloud.com", "me.com", "mac.com"}, (), {
        "provider": "icloud", "imapHost": "imap.mail.me.com", "imapPort": 993, "imapTls": True,
        "smtpHost": "smtp.mail.me.com", "smtpPort": 587, "smtpTls": False,
        "note": "iCloud needs an app-specific password from your Apple account."}),
    ({"fastmail.com", "fastmail.fm"}, (), {
        "provider": "fastmail", "imapHost": "imap.fastmail.com", "imapPort": 993, "imapTls": True,
        "smtpHost": "smtp.fastmail.com", "smtpPort": 465, "smtpTls": True,
        "note": "Fastmail needs an app password."}),
    ({"msn.com", "passport.com"}, ("outlook.", "hotmail.", "live."), {
        "provider": "microsoft", "imapHost": "outlook.office365.com", "imapPort": 993, "imapTls": True,
        "smtpHost": "smtp.office365.com", "smtpPort": 587, "smtpTls": False,
        "note": _MICROSOFT_NOTE, "supported": False}),
    ({"ymail.com", "rocketmail.com"}, ("yahoo.",), {
        "provider": "yahoo", "imapHost": "imap.mail.yahoo.com", "imapPort": 993, "imapTls": True,
        "smtpHost": "smtp.mail.yahoo.com", "smtpPort": 465, "smtpTls": True,
        "note": "Yahoo needs an app password."}),
    ({"gmx.net", "gmx.de", "gmx.at", "gmx.ch"}, (), {
        "provider": "gmx", "imapHost": "imap.gmx.net", "imapPort": 993, "imapTls": True,
        "smtpHost": "mail.gmx.net", "smtpPort": 587, "smtpTls": False,
        "note": "Turn on IMAP in GMX settings first."}),
    ({"gmx.com", "gmx.us", "gmx.co.uk"}, (), {
        "provider": "gmx", "imapHost": "imap.gmx.com", "imapPort": 993, "imapTls": True,
        "smtpHost": "mail.gmx.com", "smtpPort": 587, "smtpTls": False,
        "note": "Turn on IMAP in GMX settings first."}),
    ({"proton.me", "protonmail.com", "protonmail.ch", "pm.me"}, (), {
        "provider": "proton", "imapHost": "127.0.0.1", "imapPort": 1143, "imapTls": False,
        "smtpHost": "127.0.0.1", "smtpPort": 1025, "smtpTls": False,
        "note": "Proton Mail works through Proton Mail Bridge on this computer. Use the password the Bridge shows."}),
]


def guess_servers(address: str) -> dict[str, Any]:
    """Server settings for an address: a known provider, or imap. and smtp.
    in front of the domain."""
    raw = str(address or "").strip()
    text = parseaddr(raw)[1] or raw
    domain = text.rsplit("@", 1)[1].strip().lower().rstrip(".") if "@" in text else ""
    base: dict[str, Any] = {"provider": "", "imapHost": "", "imapPort": 993, "imapTls": True,
                            "smtpHost": "", "smtpPort": 465, "smtpTls": True, "note": "", "supported": True}
    if not domain or not re.match(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", domain):
        return {**base, "note": "Type the whole email address."}
    for names, prefixes, settings in _PROVIDERS:
        if domain in names or any(domain.startswith(prefix) for prefix in prefixes):
            return {**base, **settings}
    return {**base, "imapHost": f"imap.{domain}", "smtpHost": f"smtp.{domain}",
            "note": "These are a guess. Check them with your mail provider."}
