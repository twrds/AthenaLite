"""IMAP: connecting, fetching, decoding, and the handful of writes a mail
client has to make.

Sending lives next door in `src/mailsend.py`, deliberately: reading someone's mail
and sending mail as them are different powers, and keeping them in different
files means the read path can still be audited on its own.

Five decisions worth knowing before changing anything.

**The guard is asked, not assumed.** Every connection goes through
`core.egress.assert_service_allowed` first. `assert_allowed` refuses any
scheme that is not http, so a socket opened here would otherwise have gone
around the whole guard, which would have made "the egress guard is the single
source of truth for what may be contacted" false.

**Both forms of the body are stored.** The text is what Athena searches
and shows by default. The HTML is kept verbatim and never rendered as
markup: `src/mailhtml.py` turns it into a tree of nodes the browser builds
with `createElement`, and remote images become placeholders that only load
when you ask. Storing the HTML is not the risk; parsing it in a browser would
be, and nothing does.

**Attachments are kept in the database, never unpacked to disk.** Names, types
and sizes are listed; the bytes ride along up to `MAX_ATTACHMENT_BYTES`. Inline images
are the one exception and are not really one: a `cid:` part is already inside
the message, is capped in size, and goes to a row rather than the filesystem.

**Writes are the ones a mail client must make.** Flags, moves, deletes,
folder removal. Each is a separate function with an allow-list or an explicit
argument rather than a general "run this IMAP command", because the difference
between marking something read and expunging a mailbox should be visible in
the call site.

**Everything here blocks.** `imaplib` is synchronous, so these are plain
functions and the routes that call them are `def` rather than `async def` -
FastAPI runs those in a worker thread. Wrapping a blocking socket in an async
signature would be a lie about what it does to the event loop.
"""

from __future__ import annotations

import base64
import contextlib
import email
import email.policy
import imaplib
import logging
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any

from core import netlog
from core.egress import Guard, HostScope, assert_service_allowed, classify_host
from core.exceptions import NetworkFailure as UpstreamFailure

log = logging.getLogger("athena.mail")

#: Seconds to wait on the socket. Long enough for a slow IMAP server to think,
#: short enough that a wrong hostname fails while you are still looking at it.
TIMEOUT = 20

#: Messages fetched in one sync. A first sync of a decade-old inbox is not
#: what anyone wants to sit through, and the folder is re-synced on demand.
DEFAULT_LIMIT = 50
MAX_LIMIT = 300

#: Bodies longer than this are truncated with a visible marker. A 4 MB mailing
#: list digest is not worth the row, and the truncation is stated rather than
#: silent.
MAX_BODY_CHARS = 200_000

#: Lines of the body kept for the list view.
SNIPPET_CHARS = 220

#: The HTML part is kept whole up to this. Past it the message is a campaign,
#: not a letter, and the text alternative is what anyone would read anyway.
MAX_HTML_CHARS = 800_000

#: Inline images: one part, and all of them together. A logo is 20 KB. Two
#: megabytes of `cid:` in a single message is someone testing what happens.
MAX_INLINE_BYTES = 1_000_000
MAX_INLINE_TOTAL = 4_000_000
#: An attachment up to this size arrives with its message and is kept with
#: it, as any mail client keeps it; a larger one is listed by name and
#: fetched from the server when opened. 25 MB is where most providers stop.
MAX_ATTACHMENT_BYTES = 25_000_000


@dataclass
class Fetched:
    """One decoded message, ready to store. No ORM here on purpose.

    Parsing is the part worth testing on its own, so it takes bytes and
    returns data rather than reaching for a database session.
    """

    uid: int
    message_id: str = ""
    in_reply_to: str = ""
    subject: str = ""
    from_name: str = ""
    from_address: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    date_at: int | None = None
    body: str = ""
    #: The original HTML part, unrendered. Empty for plain-text mail.
    html: str = ""
    snippet: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    #: Inline images, in the order the sanitiser will index them:
    #: `{"cid", "type", "name", "data": bytes}`.
    inline: list[dict[str, Any]] = field(default_factory=list)
    #: The attachments' bytes, by the index `attachments` lists them at:
    #: `{"index", "name", "type", "data": bytes}`. Only those under
    #: `MAX_ATTACHMENT_BYTES`; the sync decides whether to keep them.
    files: list[dict[str, Any]] = field(default_factory=list)
    #: RFC 822 `References`, kept whole so a reply threads correctly.
    references: str = ""
    size_bytes: int = 0
    seen: bool = False
    flagged: bool = False
    answered: bool = False


# ──────────────────────────────── Decoding ────────────────────────────────


def message_key(row: Any) -> tuple[str, str]:
    """What makes two cached rows the same message.

    Gmail shows every message in `All Mail` as well as its folder, and a
    label is a folder to IMAP, so a sweep of every folder caches the same
    message two or three times under different uids. The Message-ID header
    is the identity; a message without one falls back to sender, subject
    and date, which is as close as anything gets.
    """
    account = str(getattr(row, "account_id", "") or "")
    message_id = str(getattr(row, "message_id", "") or "").strip()
    if message_id:
        return account, message_id
    return account, f"{row.from_address or ''}|{row.subject or ''}|{row.date_at or 0}"


def distinct_messages(rows: list[Any]) -> list[Any]:
    """One row per message, in the order given, the INBOX copy preferred.

    For lists a person or a model reads, such as
    the chat's mail tools. The Email page lists one folder at a
    time and never sees a copy, and the index is per row on purpose, so
    neither goes through here.
    """
    chosen: dict[tuple[str, str], Any] = {}
    order: list[tuple[str, str]] = []
    for row in rows:
        key = message_key(row)
        held = chosen.get(key)
        if held is None:
            chosen[key] = row
            order.append(key)
        elif (held.folder or "").upper() != "INBOX" and (row.folder or "").upper() == "INBOX":
            chosen[key] = row
    return [chosen[key] for key in order]


def decode_field(raw: str | None) -> str:
    """Decode an RFC 2047 header into plain text.

    `=?UTF-8?B?...?=` is how a subject with an accent in it arrives, and a
    mail list showing that raw is a mail list nobody can read. Failure returns
    the original rather than raising: a malformed header from one sender must
    not cost you the message.
    """
    if not raw:
        return ""
    try:
        return " ".join(str(make_header(decode_header(raw))).split())
    except Exception:  # noqa: BLE001  defensive, headers are wild
        return " ".join(str(raw).split())


def _addresses(message: Any, header: str) -> list[str]:
    values = message.get_all(header, [])
    out: list[str] = []
    for value in values:
        for part in str(value).split(","):
            _, address = parseaddr(part)
            if address:
                out.append(address)
    return out


_HTML_BLOCK = re.compile(r"(?i)</?(?:p|div|br|tr|li|h[1-6]|table|blockquote)[^>]*>")
_HTML_DROP = re.compile(r"(?is)<(script|style|head)[^>]*>.*?</\1>")
_HTML_TAG = re.compile(r"(?s)<[^>]+>")
_BLANK_RUN = re.compile(r"\n{3,}")


def html_to_text(html: str) -> str:
    """Flatten HTML mail into readable text.

    Hand-rolled rather than via BeautifulSoup, which is an optional dependency
    used by Deep Research: mail must work on a bare install, and the job here
    is genuinely small, drop the parts that are not prose, turn block
    elements into line breaks, unescape entities.

    Nothing about this is a sanitiser, because nothing downstream renders the
    result as markup. That is the actual defence; this is only legibility.
    """
    if not html:
        return ""

    import html as html_module

    text = _HTML_DROP.sub(" ", html)
    text = _HTML_BLOCK.sub("\n", text)
    text = _HTML_TAG.sub("", text)
    text = html_module.unescape(text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return _BLANK_RUN.sub("\n\n", text).strip()


@dataclass
class Parsed:
    """What one walk of a message yielded."""

    body: str = ""
    html: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    inline: list[dict[str, Any]] = field(default_factory=list)
    files: list[dict[str, Any]] = field(default_factory=list)


#: The MIME type of an invitation. Google, Outlook and Apple send one as a
#: `text/calendar` part of the `multipart/alternative`, next to the text
#: and the HTML, with no filename and no disposition, so for a while it was
#: neither body nor attachment and was dropped on the floor: a meeting
#: request arrived as an email that said nothing about a meeting.
CALENDAR_TYPE = "text/calendar"
INVITE_NAME = "invite.ics"


def is_attachment_part(part: Any, disposition: str, filename: str) -> bool:
    """The one predicate both walks use, so index 2 in the message's list is
    index 2 when the bytes are fetched later."""
    if disposition == "attachment" or (filename and disposition != "inline"):
        return True
    return part.get_content_type() == CALENDAR_TYPE


def attachment_name(part: Any, filename: str) -> str:
    if filename:
        return filename
    return INVITE_NAME if part.get_content_type() == CALENDAR_TYPE else "attachment"


def _body_and_attachments(message: Any) -> Parsed:
    """Walk the parts once and take everything worth keeping.

    The text alternative is what the sender wrote before their client turned
    it into a table layout, so it stays the body Athena searches.
    The HTML is kept alongside rather than instead: showing a message as sent
    is the whole point of the render mode, and re-fetching it later to get the
    markup would mean a message you can only read properly while online.
    """
    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []
    inline: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    inline_total = 0

    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue

        disposition = (part.get_content_disposition() or "").lower()
        filename = decode_field(part.get_filename())
        content_id = str(part.get("Content-ID", "") or "").strip().strip("<>")

        # An image with a Content-ID is referenced by the HTML as `cid:`, so
        # it is part of the message's layout rather than something attached to
        # it. Kept, capped, and only if the mail actually has HTML to use it.
        if content_id and part.get_content_maintype() == "image":
            payload = part.get_payload(decode=True) or b""
            if payload and len(payload) <= MAX_INLINE_BYTES:
                if inline_total + len(payload) <= MAX_INLINE_TOTAL:
                    inline.append(
                        {
                            "cid": content_id,
                            "type": part.get_content_type(),
                            "name": filename or content_id,
                            "data": payload,
                        }
                    )
                    inline_total += len(payload)
            if disposition != "attachment":
                continue

        if is_attachment_part(part, disposition, filename):
            payload = part.get_payload(decode=True) or b""
            name = attachment_name(part, filename)
            if payload and len(payload) <= MAX_ATTACHMENT_BYTES:
                files.append({"index": len(attachments), "name": name, "type": part.get_content_type(), "data": payload})
            attachments.append(
                {
                    "name": name,
                    "type": part.get_content_type(),
                    "bytes": len(payload),
                }
            )
            continue

        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001  undecodable part
            continue

        if part.get_content_type() == "text/plain":
            text_parts.append(str(content))
        elif part.get_content_type() == "text/html":
            html_parts.append(str(content))

    body = "\n\n".join(t.strip() for t in text_parts if t.strip())
    html = "\n".join(h for h in html_parts if h.strip()).strip()
    if not body:
        body = html_to_text(html).strip()

    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS] + "\n\n[truncated, the rest is on the server]"
    if len(html) > MAX_HTML_CHARS:
        # Truncated markup is exactly what the sanitiser is built to survive:
        # unclosed elements are the normal case in mail, not the exception.
        html = html[:MAX_HTML_CHARS]

    return Parsed(body=body, html=html, attachments=attachments, inline=inline, files=files)


def parse_message(raw: bytes, *, uid: int, flags: str = "") -> Fetched:
    """Turn one RFC 822 message into something storable.

    Takes bytes so it can be tested against real messages without a server,
    which is where the bugs in mail handling actually live.
    """
    message = email.message_from_bytes(raw, policy=email.policy.default)

    name, address = parseaddr(str(message.get("From", "")))
    subject = decode_field(str(message.get("Subject", "")))

    date_at: int | None = None
    if message.get("Date"):
        try:
            date_at = int(parsedate_to_datetime(str(message["Date"])).timestamp() * 1000)
        except (TypeError, ValueError):
            # A date header that will not parse is common and is not worth
            # losing the message over; the list falls back to fetch order.
            date_at = None

    parsed = _body_and_attachments(message)
    snippet = " ".join(parsed.body.split())[:SNIPPET_CHARS]

    lowered = (flags or "").lower()
    return Fetched(
        uid=uid,
        message_id=str(message.get("Message-ID", "") or "")[:512],
        in_reply_to=str(message.get("In-Reply-To", "") or "")[:512],
        references=str(message.get("References", "") or "")[:2000],
        subject=subject,
        from_name=decode_field(name),
        from_address=address,
        to=_addresses(message, "To"),
        cc=_addresses(message, "Cc"),
        date_at=date_at,
        body=parsed.body,
        html=parsed.html,
        snippet=snippet,
        attachments=parsed.attachments,
        inline=parsed.inline,
        files=parsed.files,
        size_bytes=len(raw),
        seen="\\seen" in lowered,
        flagged="\\flagged" in lowered,
        answered="\\answered" in lowered,
    )


# ─────────────────────────────── Connecting ───────────────────────────────


def connect(account: Any, *, guard: Guard | None = None) -> Any:
    """Open an authenticated IMAP connection, or raise something readable.

    Asks the egress guard before the socket is opened, and records the
    connection in the egress log. `use_tls` False means STARTTLS: required on
    a public host (the password must not cross the internet in the clear),
    tried on your own network, and skipped on this computer.

    Substituted wholesale in some tests: this function is the seam.
    """
    host = (account.host or "").strip()
    implicit = account.use_tls is not False
    port = int(account.port or (993 if implicit else 143))
    scope = classify_host(host) if host else HostScope.PUBLIC
    needs_starttls = not implicit and scope is HostScope.PUBLIC
    encrypted = implicit or needs_starttls

    # Raises EgressDenied or InvalidURL, both with a sentence the person can act on.
    assert_service_allowed(host, port, service="imap", tls=encrypted, guard=guard)
    netlog.note_service(host, port, "imap", tls=encrypted)

    try:
        if implicit:
            client = imaplib.IMAP4_SSL(host, port, timeout=TIMEOUT)
        else:
            client = imaplib.IMAP4(host, port, timeout=TIMEOUT)
            if needs_starttls:
                try:
                    client.starttls()
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        client.shutdown()
                    raise UpstreamFailure(
                        f"{host} did not start an encrypted connection, so your password was not sent."
                    ) from exc
            elif scope is HostScope.PRIVATE and "STARTTLS" in getattr(client, "capabilities", ()):
                # Your own network: encrypt when the server offers it.
                try:
                    client.starttls()
                except Exception:  # noqa: BLE001
                    log.info("%s offered STARTTLS but it failed", host)
                    with contextlib.suppress(Exception):
                        client.shutdown()
                    client = imaplib.IMAP4(host, port, timeout=TIMEOUT)
    except UpstreamFailure:
        raise
    except OSError as exc:
        raise UpstreamFailure(f"Could not reach {host}:{port}. Check the server address and port.") from exc

    try:
        client.login(account.username or account.address or "", account.password or "")
    except imaplib.IMAP4.error as exc:
        # The server's own words: "wrong password" and "sync did nothing"
        # look the same without them.
        message = str(exc).strip("b'\" ")
        with contextlib.suppress(Exception):
            client.shutdown()
        raise UpstreamFailure(
            f"{host} refused the login: {message}. If the account uses 2-step verification, "
            f"use an app password."
        ) from exc

    return client


@dataclass
class Folder:
    """One mailbox as the server described it.

    Kept as a record rather than a bare name because the LIST response carries
    two things the UI needs and the name alone cannot express: whether the
    mailbox can hold mail at all, and what it is *for*.
    """

    #: What goes on the wire. Never shown to anyone.
    name: str
    #: What a person should read. `[Gmail]/All Mail` to `All Mail`.
    label: str
    #: The LIST attributes, lowercased: `\noselect`, `\haschildren`, `\trash`…
    attributes: list[str] = field(default_factory=list)
    #: The RFC 6154 role, if the server gave one: trash, sent, junk, drafts…
    role: str = ""
    #: Nesting depth, from the delimiter. The rail indents by this.
    depth: int = 0

    @property
    def selectable(self) -> bool:
        """Whether it can be opened.

        `\\Noselect` marks a mailbox that exists only to have children -
        Gmail's bare `[Gmail]` is the canonical one. It holds no mail, cannot
        be selected, and listing it gives you a row that does nothing when
        clicked.
        """
        return "\\noselect" not in self.attributes

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "role": self.role,
            "depth": self.depth,
            "selectable": self.selectable,
        }


#: Namespace prefixes worth hiding from the label.
#:
#: Gmail puts every mailbox except INBOX under `[Gmail]/` (or `[Google Mail]/`
#: in some locales), which is an implementation detail of its IMAP bridge
#: rather than something the user ever named. Other providers do the same with
#: `INBOX.`, the folder is really called Archive; the prefix is the server's.
NAMESPACE_PREFIXES = ("[Gmail]/", "[Google Mail]/", "[Imap]/", "INBOX.", "INBOX/")

#: Roles mapped from RFC 6154 SPECIAL-USE attributes.
SPECIAL_USE = {
    "\\trash": "trash",
    "\\sent": "sent",
    "\\junk": "junk",
    "\\drafts": "drafts",
    "\\archive": "archive",
    "\\all": "all",
    "\\flagged": "flagged",
    "\\important": "important",
}


def folder_label(name: str, *, delimiter: str = "/") -> str:
    """What to show for a mailbox called `name`.

    Only the *provider's own* namespace is stripped, and only from the front.
    A folder someone actually made called `Work/Invoices` keeps both parts,
    because that nesting is theirs and losing it would merge two folders in
    the list.
    """
    label = name
    for prefix in NAMESPACE_PREFIXES:
        if label.startswith(prefix) and len(label) > len(prefix):
            label = label[len(prefix) :]
            break
    if delimiter and delimiter != "/":
        label = label.replace(delimiter, "/")
    return label or name


def list_folders(client: Any) -> list[Folder]:
    """Every mailbox the server reports, with what it said about each.

    Returns records rather than names. The first version returned names, and
    the rail then showed `[Gmail]/All Mail` beside a bare `[Gmail]` row that
    did nothing when clicked, because the two facts that would have explained
    both (the namespace prefix, and `\\Noselect`) were parsed and thrown away
    on this line.
    """
    try:
        status, data = client.list()
    except Exception as exc:  # pragma: no cover, defensive
        raise UpstreamFailure(f"Could not list folders: {exc}") from exc

    if status != "OK":
        return []

    folders: list[Folder] = []
    for line in data or []:
        raw = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
        parsed = parse_list_line(raw)
        if parsed is not None:
            folders.append(parsed)
    return folders


#: `(\HasNoChildren \Trash) "/" "[Gmail]/Bin"`, attributes, delimiter, name.
_LIST_LINE = re.compile(r'^\s*\(([^)]*)\)\s+(?:"([^"]*)"|NIL)\s+(?:"(.*)"|(\S+))\s*$')


def parse_list_line(raw: str) -> Folder | None:
    """One LIST response line.

    Split out and given its own tests because every mail server writes this
    slightly differently: quoted or unquoted names, `NIL` or a quoted
    delimiter, attributes in any order.
    """
    match = _LIST_LINE.match(raw)
    if match is None:
        # Fall back to the old behaviour rather than dropping the mailbox: a
        # folder you cannot see is worse than one with no attributes.
        tail = re.search(r'"([^"]*)"\s*$', raw)
        name = _decode_folder(tail.group(1) if tail else raw.split()[-1])
        return Folder(name=name, label=folder_label(name)) if name else None

    attributes = [a.strip().lower() for a in match.group(1).split() if a.strip()]
    delimiter = match.group(2) or "/"
    name = _decode_folder(match.group(3) if match.group(3) is not None else match.group(4))
    if not name:
        return None

    role = ""
    for flag, value in SPECIAL_USE.items():
        if flag in attributes:
            role = value
            break

    label = folder_label(name, delimiter=delimiter)
    return Folder(
        name=name,
        label=label,
        attributes=attributes,
        role=role,
        depth=label.count("/"),
    )


def _decode_folder(name: str) -> str:
    """IMAP's modified UTF-7 (RFC 3501 §5.1.3) to text.

    `Arkiv &APY-` is how a folder called "Arkiv ö" arrives. Implemented here
    rather than through a codec because Python does not ship one, the first
    attempt called `.decode("imap4-utf-7")`, which raises `LookupError` and
    fell into a fallback that silently returned the mojibake. A mailbox list
    where the Swedish folders are unreadable is one somebody has to guess at.

    The encoding is UTF-16BE in base64 with `,` for `/`, run between `&` and
    `-`, and `&-` for a literal ampersand.
    """
    if "&" not in name:
        return name

    out: list[str] = []
    index = 0
    while index < len(name):
        char = name[index]
        if char != "&":
            out.append(char)
            index += 1
            continue

        end = name.find("-", index + 1)
        if end == -1:
            # An unterminated run is malformed. Keep it verbatim rather than
            # dropping the rest of the folder name.
            out.append(name[index:])
            break

        chunk = name[index + 1 : end]
        if not chunk:
            out.append("&")
        else:
            padded = chunk.replace(",", "/")
            padded += "=" * (-len(padded) % 4)
            try:
                out.append(base64.b64decode(padded).decode("utf-16-be"))
            except (ValueError, UnicodeDecodeError):
                out.append(name[index : end + 1])
        index = end + 1

    return "".join(out)


def encode_folder(name: str) -> str:
    """The inverse, for naming a folder back to the server."""
    out: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        if not buffer:
            return
        encoded = base64.b64encode("".join(buffer).encode("utf-16-be")).decode("ascii")
        out.append("&" + encoded.rstrip("=").replace("/", ",") + "-")
        buffer.clear()

    for char in name:
        if char == "&":
            flush()
            out.append("&-")
        elif "\x20" <= char <= "\x7e":
            flush()
            out.append(char)
        else:
            buffer.append(char)
    flush()
    return "".join(out)


def all_uids(client: Any, folder: str = "INBOX") -> list[int]:
    """Every UID in the folder, ascending. One round trip.

    Cheap even on a huge mailbox, a UID is a handful of bytes, so a 40,000
    message archive is a couple of hundred kilobytes. The expensive part is
    fetching the messages themselves, which is exactly why this is separate:
    it lets a caller work out what it is *missing* before downloading
    anything.
    """
    status, _ = client.select(f'"{encode_folder(folder)}"', readonly=True)
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")

    status, data = client.uid("SEARCH", None, "ALL")
    if status != "OK":
        raise UpstreamFailure(f"Could not search '{folder}'.")

    raw_ids = (data[0] or b"").split() if data else []
    return sorted(int(u) for u in raw_ids)


def attachment_payloads(raw: bytes) -> list[tuple[str, str, bytes]]:
    """(name, content type, bytes) for every attachment, in the order
    `_body_and_attachments` lists them, the same predicate, so index 2 in
    the message's attachment list is index 2 here."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    out: list[tuple[str, str, bytes]] = []
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disposition = (part.get_content_disposition() or "").lower()
        filename = decode_field(part.get_filename())
        content_id = str(part.get("Content-ID", "") or "").strip().strip("<>")
        if content_id and part.get_content_maintype() == "image":
            if disposition != "attachment":
                continue
        if is_attachment_part(part, disposition, filename):
            out.append(
                (
                    attachment_name(part, filename),
                    part.get_content_type(),
                    part.get_payload(decode=True) or b"",
                )
            )
    return out


def fetch_attachment(client: Any, folder: str, uid: int, index: int) -> tuple[str, str, bytes]:
    """One attachment of one message, fetched from the server now.

    The sync keeps attachments with their messages (`mailsync.store_files`);
    this is the way back to the server for one that was not kept: too large,
    from before the setting, or with keeping switched off.
    """
    status, _ = client.select(f'"{encode_folder(folder)}"', readonly=True)
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")
    status, payload = client.uid("FETCH", str(uid), "(BODY.PEEK[])")
    if status != "OK" or not payload:
        raise UpstreamFailure("The server no longer has that message.")
    raw, _flags = _unpack(payload)
    if raw is None:
        raise UpstreamFailure("The server no longer has that message.")
    found = attachment_payloads(raw)
    if index < 0 or index >= len(found):
        raise UpstreamFailure("That message has no attachment at that position any more.")
    return found[index]


def fetch_uids(client: Any, folder: str, uids: list[int]) -> list[Fetched]:
    """Fetch exactly these UIDs, newest first.

    The batching primitive behind "fetch everything". A full mailbox is done a
    few hundred messages at a time so that progress is visible, the run is
    interruptible, and a failure halfway through has still stored the half
    that arrived.
    """
    if not uids:
        return []

    status, _ = client.select(f'"{encode_folder(folder)}"', readonly=True)
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")

    messages: list[Fetched] = []
    for uid in sorted(uids, reverse=True):
        try:
            status, payload = client.uid("FETCH", str(uid), "(FLAGS BODY.PEEK[])")
        except Exception as exc:  # noqa: BLE001  defensive
            log.info("could not fetch uid %s: %s", uid, exc)
            continue
        if status != "OK" or not payload:
            continue

        raw, flags = _unpack(payload)
        if raw is None:
            continue
        try:
            messages.append(parse_message(raw, uid=uid, flags=flags))
        except Exception as exc:  # noqa: BLE001  defensive
            log.info("could not parse uid %s: %s", uid, exc)

    return messages


def fetch(client: Any, folder: str = "INBOX", *, limit: int = DEFAULT_LIMIT) -> list[Fetched]:
    """The newest `limit` messages in `folder`, decoded.

    Newest first because that is what an inbox is. UIDs are used rather than
    sequence numbers: a sequence number changes the moment anything is deleted
    from the folder, which turns a re-sync into a set of quietly wrong rows.

    `limit=0` means everything. That path exists for the backfill and is
    deliberately still one call, the *batching* lives in `mailsync`, which is
    the layer that can commit between batches.
    """
    limit = 0 if int(limit) == 0 else max(1, min(MAX_LIMIT, int(limit)))

    uids = all_uids(client, folder)
    if limit:
        uids = uids[-limit:]
    if not uids:
        return []

    messages: list[Fetched] = []
    for uid in reversed(uids):
        try:
            status, payload = client.uid("FETCH", str(uid), "(FLAGS BODY.PEEK[])")
        except Exception as exc:  # noqa: BLE001  defensive
            log.info("could not fetch uid %s: %s", uid, exc)
            continue
        if status != "OK" or not payload:
            continue

        raw, flags = _unpack(payload)
        if raw is None:
            continue
        try:
            messages.append(parse_message(raw, uid=uid, flags=flags))
        except Exception as exc:  # noqa: BLE001  defensive
            # One unparseable message must not cost you the other forty-nine.
            log.info("could not parse uid %s: %s", uid, exc)

    return messages


def _unpack(payload: Any) -> tuple[bytes | None, str]:
    """Pull the message bytes and flags out of imaplib's nested tuples.

    The shape is `[(b'1 (FLAGS (\\Seen) RFC822 {123}', b'raw...'), b')']`, and
    servers vary in how much of that they bother with.
    """
    raw: bytes | None = None
    flags = ""
    for item in payload:
        if isinstance(item, tuple) and len(item) >= 2:
            head = item[0]
            header = head.decode("utf-8", "replace") if isinstance(head, bytes) else str(head)
            match = re.search(r"FLAGS \(([^)]*)\)", header)
            if match:
                flags = match.group(1)
            raw = item[1] if isinstance(item[1], bytes) else None
        elif isinstance(item, bytes) and b"FLAGS" in item:
            match = re.search(r"FLAGS \(([^)]*)\)", item.decode("utf-8", "replace"))
            if match:
                flags = match.group(1)
    return raw, flags


def set_flag(client: Any, folder: str, uid: int, flag: str, *, on: bool) -> None:
    """Add or remove one IMAP flag. Writes to the server, not just locally.

    Marking something read on the server is what a mail client does, and a
    read state that only exists in Athena would be worse than none, you would
    clear your inbox twice.

    `\\Deleted` is **not** on the allow-list even though the delete path needs
    it. That path calls `_store_deleted` directly, so the one flag that
    destroys mail cannot be reached by a route that thought it was toggling a
    star.
    """
    if flag not in {"\\Seen", "\\Flagged", "\\Answered"}:
        raise UpstreamFailure(f"Refusing to set the flag '{flag}'.")

    status, _ = client.select(f'"{encode_folder(folder)}"')
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")
    client.uid("STORE", str(uid), "+FLAGS" if on else "-FLAGS", f"({flag})")


# ──────────────────────────── Counting unread ────────────────────────────


def unread_counts(client: Any, folders: list[str]) -> dict[str, int]:
    """Unread per folder, via STATUS.

    STATUS rather than opening each mailbox and searching: it is one round
    trip per folder, it does not change the selected mailbox, and it is the
    command the protocol provides for precisely this question. A folder the
    server refuses to report on is skipped rather than counted as zero, the
    badge disappearing is a better failure than the badge lying.
    """
    counts: dict[str, int] = {}
    for folder in folders:
        try:
            status, data = client.status(f'"{encode_folder(folder)}"', "(UNSEEN)")
        except Exception:  # noqa: BLE001  servers vary wildly here
            continue
        if status != "OK" or not data:
            continue
        raw = data[0]
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        match = re.search(r"UNSEEN\s+(\d+)", text)
        if match:
            counts[folder] = int(match.group(1))
    return counts


def special_folders(folders: list[Folder]) -> dict[str, str]:
    """Map RFC 6154 roles to folder names.

    `{"trash": "[Gmail]/Bin", "sent": "Sent Items"}`. Derived from the LIST
    response the caller already has rather than asking again, it used to do
    its own round trip, which meant every sync listed the mailboxes twice.

    Worth having at all because the alternative, guessing from the name -
    gets it wrong for every non-English account, and guessing wrong about
    which folder is Trash is how "delete" becomes "file in a folder you will
    never look in".
    """
    out: dict[str, str] = {}
    for folder in folders:
        if folder.role and folder.role not in out:
            out[folder.role] = folder.name
    return out


def guess_trash(folders: list[str]) -> str | None:
    """A last resort when the server advertises no SPECIAL-USE.

    Deliberately conservative and English-plus-the-obvious. If nothing here
    matches, the caller asks the user rather than picking a folder for them.
    """
    candidates = ("trash", "bin", "deleted items", "deleted messages", "papperskorg", "papierkorb", "corbeille")
    lowered = {folder.lower(): folder for folder in folders}
    for name, original in lowered.items():
        tail = name.rsplit("/", 1)[-1].rsplit(".", 1)[-1]
        if tail in candidates or name in candidates:
            return original
    return None


# ───────────────────────────── Moving, deleting ─────────────────────────────


def _store_deleted(client: Any, uid: int) -> None:
    """Set `\\Deleted` on the selected mailbox's UID.

    The only place this flag is set. `set_flag` refuses it on purpose.
    """
    client.uid("STORE", str(uid), "+FLAGS", "(\\Deleted)")


def move(client: Any, folder: str, uid: int, destination: str) -> None:
    """Move one message between folders.

    Prefers RFC 6851 MOVE, which is atomic. Falls back to COPY + `\\Deleted` +
    EXPUNGE, which is what every client did before 2013 and what a lot of
    servers still only support. The fallback is ordered so that a failure
    leaves the message in *both* folders rather than in neither: copy first,
    and only mark the original deleted once the copy is confirmed.
    """
    if not (destination or "").strip():
        raise UpstreamFailure("No destination folder was given.")

    status, _ = client.select(f'"{encode_folder(folder)}"')
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")

    target = f'"{encode_folder(destination)}"'

    with contextlib.suppress(Exception):
        status, _ = client.uid("MOVE", str(uid), target)
        if status == "OK":
            return

    status, _ = client.uid("COPY", str(uid), target)
    if status != "OK":
        raise UpstreamFailure(
            f"Could not copy the message to '{destination}'. It has not been moved."
        )
    _store_deleted(client, uid)
    with contextlib.suppress(Exception):
        client.expunge()


def delete_message(client: Any, folder: str, uid: int) -> None:
    """Expunge one message. There is no undo for this anywhere.

    Separate from `move` rather than "move to nowhere", because the call site
    should read as the thing it does.
    """
    status, _ = client.select(f'"{encode_folder(folder)}"')
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")
    _store_deleted(client, uid)
    status, _ = client.expunge()
    if status != "OK":  # pragma: no cover, server-dependent
        raise UpstreamFailure("The server would not expunge the message.")


def create_folder(client: Any, name: str) -> None:
    status, data = client.create(f'"{encode_folder(name)}"')
    if status != "OK":
        raise UpstreamFailure(f"Could not create '{name}': {_first(data)}")


def delete_folder(client: Any, name: str) -> None:
    """Remove a mailbox and everything in it.

    Athena refuses INBOX outright. The protocol allows it and some servers
    honour it, and there is no version of that which is what somebody meant.
    """
    if (name or "").strip().upper() == "INBOX":
        raise UpstreamFailure("INBOX cannot be deleted.")
    status, data = client.delete(f'"{encode_folder(name)}"')
    if status != "OK":
        raise UpstreamFailure(f"Could not delete '{name}': {_first(data)}")


def append(client: Any, folder: str, raw: bytes, *, flags: str = "(\\Seen)") -> None:
    """Store a message in a folder: a copy of sent mail in Sent."""
    status, data = client.append(f'"{encode_folder(folder)}"', flags, None, raw)
    if status != "OK":
        raise UpstreamFailure(f"Could not save the message in '{folder}': {_first(data)}")


def _first(data: Any) -> str:
    """The server's own words out of imaplib's response list."""
    try:
        raw = (data or [b""])[0]
        return (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).strip()
    except Exception:  # noqa: BLE001  defensive
        return "no reason given"


# ──────────────────────────────── Waiting ────────────────────────────────


def supports_idle(client: Any) -> bool:
    """Whether the server advertised IDLE in its capabilities."""
    try:
        capabilities = getattr(client, "capabilities", ()) or ()
        return any(str(c).upper() == "IDLE" for c in capabilities)
    except Exception:  # noqa: BLE001  defensive
        return False


def idle(client: Any, folder: str = "INBOX", *, timeout: float = 600.0) -> bool:
    """Block until the server says something changed, or `timeout` passes.

    RFC 2177, hand-rolled because `imaplib` grew an `idle()` only in 3.14 and
    Athena supports older Pythons. The sequence is: select the mailbox, send
    IDLE, wait for the `+` continuation, then read untagged responses until
    one of them is interesting or the socket times out. DONE is sent in a
    `finally`, because a connection left in IDLE is a connection that ignores
    every command you send it afterwards.

    Returns True when something arrived, False on a clean timeout. The caller
    treats both the same way, it syncs, so this is a latency optimisation,
    not a correctness one, and a server that lies about IDLE costs nothing.
    """
    status, _ = client.select(f'"{encode_folder(folder)}"', readonly=True)
    if status != "OK":
        raise UpstreamFailure(f"Could not open the folder '{folder}'.")

    tag = client._new_tag()  # noqa: SLF001, imaplib exposes no public equivalent
    client.send(tag + b" IDLE\r\n")

    original = client.sock.gettimeout()
    try:
        client.sock.settimeout(timeout)
        line = client.readline()
        if not line.startswith(b"+"):
            raise UpstreamFailure("The server refused IDLE.")

        while True:
            line = client.readline()
            if not line:
                return False
            upper = line.upper()
            # EXISTS is new mail; EXPUNGE and FETCH mean something moved or was
            # read elsewhere, which is equally worth re-syncing for.
            if b"EXISTS" in upper or b"EXPUNGE" in upper or b"FETCH" in upper:
                return True
    except TimeoutError:
        return False
    except OSError:
        # A dropped connection during a ten-minute wait is normal, not an
        # error worth surfacing. The worker reconnects.
        return False
    finally:
        with contextlib.suppress(Exception):
            client.sock.settimeout(original)
            client.send(b"DONE\r\n")
            client.readline()


def close(client: Any) -> None:
    """Best effort. A connection that will not close cleanly is not an error
    worth showing someone who just wanted to read their mail."""
    with contextlib.suppress(Exception):  # pragma: no cover, defensive
        client.logout()
