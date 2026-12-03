"""CalDAV and calendar links, over the guarded `src/reader.request()`.

No `caldav` package: it is AGPL and opens its own connections. CalDAV is
HTTP with PROPFIND and REPORT and some XML, and every request here goes
through `reader.request()`, which runs the network guard on the address
and on every redirect, and drops the password when a redirect leaves the
host or leaves https.

Discovery follows the chain the protocol asks for, from whatever address
was typed (a host, a principal, or a calendar itself):

    /.well-known/caldav -> current-user-principal -> calendar-home-set -> the calendars

Writes are one event at a time, by its own address, with the ETag last
seen (`If-Match`), or `If-None-Match: *` for a new one, so a change the
server took in the meantime is refused (412) instead of overwritten.

A password is only sent over https, or to this computer and your own
network. Every function is async; `src/calendarsync.py` runs them.
"""

from __future__ import annotations

import base64
import datetime as dt
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit
from xml.etree import ElementTree

import httpx

from core.egress import Guard, HostScope, scope_of
from core.exceptions import AthenaError, InvalidURL
from src.ical import VEvent, parse_events
from src.reader import USER_AGENT, Fetched, request

TIMEOUT = httpx.Timeout(connect=8.0, read=30.0, write=20.0, pool=5.0)
#: Enough for years of a busy calendar.
MAX_BYTES = 12_000_000
#: A seam for tests: an httpx transport that answers instead of a server.
TRANSPORT: httpx.AsyncBaseTransport | None = None

DAV = "DAV:"
CAL = "urn:ietf:params:xml:ns:caldav"
_NS = {"d": DAV, "c": CAL}

_PRINCIPAL = ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
              "<d:prop><d:current-user-principal/><c:calendar-home-set/><c:calendar-user-address-set/></d:prop></d:propfind>")
_LIST = ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
         "<d:prop><d:resourcetype/><d:displayname/><c:supported-calendar-component-set/><d:current-user-privilege-set/>"
         "</d:prop></d:propfind>")
_WRITE_PRIVILEGES = {"write", "write-content", "all", "bind"}


class CalendarError(AthenaError):
    """The calendar server refused, failed or sent something unreadable."""

    kind = "calendar"
    status_code = 502


class LoginNeeded(CalendarError):
    kind = "login"
    status_code = 401


class Stale(CalendarError):
    """The server has a newer version of the event (412)."""

    kind = "conflict"
    status_code = 409


@dataclass(frozen=True)
class Login:
    username: str = ""
    password: str = ""

    def headers(self) -> dict[str, str]:
        if not self.username:
            return {}
        token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode("ascii")
        return {"Authorization": f"Basic {token}"}


@dataclass(frozen=True)
class Calendar:
    url: str
    name: str
    read_only: bool = False


@dataclass
class Discovery:
    calendars: list[Calendar] = field(default_factory=list)
    #: The account's own address, from calendar-user-address-set.
    email: str = ""


@dataclass
class Item:
    """One resource on the server: its address, its version, and its events
    (a repeating event and the occurrences changed on their own)."""

    href: str
    etag: str
    events: list[VEvent]


@dataclass
class Link:
    """A calendar link as read: 304 means unchanged since the ETag."""

    status: int
    text: str = ""
    etag: str = ""
    modified: str = ""


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(trust_env=False, transport=TRANSPORT, timeout=TIMEOUT, follow_redirects=False,
                             headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})


def normalise(address: str) -> str:
    """A typed address as a URL: `webcal://` becomes https, a bare host gets https."""
    text = (address or "").strip()
    if not text:
        raise InvalidURL("Type the calendar's address.")
    lowered = text.lower()
    if lowered.startswith("webcals://"):
        text = "https://" + text[10:]
    elif lowered.startswith("webcal://"):
        text = "https://" + text[9:]
    elif "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise InvalidURL("That is not a web address.")
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path or "/", parts.query, ""))


def _safe_for_password(url: str, login: Login) -> None:
    if login.username and url.lower().startswith("http:") and scope_of(url) is HostScope.PUBLIC:
        raise InvalidURL("Refusing to send your password unencrypted. Use an https address.")


def _root(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def _absolute(base: str, href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    if href.lower().startswith(("http://", "https://")):
        return href
    return _root(base) + (href if href.startswith("/") else "/" + href)


def _same(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


async def _send(http: httpx.AsyncClient, method: str, url: str, guard: Guard, login: Login, *, body: str = "",
                depth: str | None = None, extra: dict[str, str] | None = None, content_type: str = 'application/xml; charset="utf-8"',
                accept: frozenset[str] | None = None) -> Fetched:
    _safe_for_password(url, login)
    headers = {**login.headers(), **(extra or {})}
    if body:
        headers["Content-Type"] = content_type
    if depth is not None:
        headers["Depth"] = depth
    fetched = await request(http, method, url, guard, content=body.encode("utf-8") if body else None, headers=headers,
                            max_bytes=MAX_BYTES, label="the calendar server", accept=accept)
    if fetched.status in (401, 403):
        if login.username:
            raise LoginNeeded("The calendar server did not accept that user name and password.")
        raise LoginNeeded("The calendar server wants a user name and password.")
    if fetched.cut:
        raise CalendarError("That calendar is larger than Project Athena reads in one go.")
    return fetched


def _xml(fetched: Fetched) -> ElementTree.Element:
    if fetched.status >= 400:
        raise CalendarError(f"The calendar server answered {fetched.status}.")
    if b"<!DOCTYPE" in fetched.body[:2000].upper() or b"<!ENTITY" in fetched.body.upper():
        raise CalendarError("The calendar server sent something that is not CalDAV.")
    try:
        return ElementTree.fromstring(fetched.body)
    except ElementTree.ParseError as exc:
        raise CalendarError("The calendar server sent something that is not CalDAV.") from exc


def _text(node: ElementTree.Element | None, path: str) -> str:
    if node is None:
        return ""
    found = node.find(path, _NS)
    return (found.text or "").strip() if found is not None and found.text else ""


async def _propfind(http: httpx.AsyncClient, url: str, guard: Guard, login: Login, body: str, depth: str) -> ElementTree.Element:
    return _xml(await _send(http, "PROPFIND", url, guard, login, body=body, depth=depth))


async def discover(address: str, login: Login, guard: Guard) -> Discovery:
    """Every calendar for events reachable from `address`.

    Each step may fail without stopping the rest: plenty of servers answer
    the principal query with nothing useful and list calendars at the
    address you were given."""
    start = normalise(address)
    found = Discovery()
    async with client() as http:
        home = start
        principal = ""
        tried: list[str] = [start]
        if urlsplit(start).path in ("", "/"):
            tried.append(_root(start) + "/.well-known/caldav")
        for candidate in tried:
            try:
                root = await _propfind(http, candidate, guard, login, _PRINCIPAL, "0")
            except LoginNeeded:
                raise
            except AthenaError:
                continue
            principal = _text(root, ".//d:current-user-principal/d:href")
            home_href = _text(root, ".//c:calendar-home-set/d:href")
            if home_href:
                home = _absolute(candidate, home_href)
            if principal or home_href:
                break
        if principal:
            try:
                root = await _propfind(http, _absolute(start, principal), guard, login, _PRINCIPAL, "0")
                home_href = _text(root, ".//c:calendar-home-set/d:href")
                if home_href:
                    home = _absolute(start, home_href)
                for node in root.findall(".//c:calendar-user-address-set/d:href", _NS):
                    value = (node.text or "").strip()
                    if value.lower().startswith("mailto:") and "@" in value:
                        found.email = value[7:][:255]
                        break
            except LoginNeeded:
                raise
            except AthenaError:
                pass
        root = await _propfind(http, home, guard, login, _LIST, "1")
        found.calendars = _calendars_in(root, home)
        if not found.calendars and not _same(home, start):
            root = await _propfind(http, start, guard, login, _LIST, "1")
            found.calendars = _calendars_in(root, start)
    return found


def _calendars_in(root: ElementTree.Element, base: str) -> list[Calendar]:
    out: list[Calendar] = []
    for response in root.findall("d:response", _NS):
        kind = response.find(".//d:resourcetype", _NS)
        if kind is None or kind.find("c:calendar", _NS) is None:
            continue
        # iCloud marks its scheduling inbox and outbox as calendars; they never hold events.
        if kind.find("c:schedule-inbox", _NS) is not None or kind.find("c:schedule-outbox", _NS) is not None:
            continue
        comps = response.find(".//c:supported-calendar-component-set", _NS)
        if comps is not None and len(comps):
            names = {(c.get("name") or "").upper() for c in comps}
            if "VEVENT" not in names:
                continue  # a list of reminders, not a calendar
        href = _text(response, "d:href")
        if not href:
            continue
        name = _text(response, ".//d:displayname") or href.rstrip("/").rsplit("/", 1)[-1] or "Calendar"
        privileges = response.find(".//d:current-user-privilege-set", _NS)
        read_only = False
        if privileges is not None and len(privileges):
            held = {child.tag.split("}")[-1] for priv in privileges.findall("d:privilege", _NS) for child in priv}
            read_only = not (held & _WRITE_PRIVILEGES)
        url = _absolute(base, href)
        if not url.endswith("/"):
            url += "/"
        if all(not _same(c.url, url) for c in out):
            out.append(Calendar(url=url, name=name[:120], read_only=read_only))
    return out


def _stamp(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC).strftime("%Y%m%dT%H%M%SZ")


async def fetch_items(collection: str, login: Login, guard: Guard, *, window_start: int, window_end: int) -> list[Item]:
    """The events in one calendar for a window: a bounded calendar-query.
    Repeating events come as their master with the rule, and are expanded here."""
    body = ('<?xml version="1.0" encoding="utf-8"?>'
            '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            "<d:prop><d:getetag/><c:calendar-data/></d:prop>"
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{_stamp(window_start)}" end="{_stamp(window_end)}"/>'
            "</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>")
    async with client() as http:
        root = _xml(await _send(http, "REPORT", collection, guard, login, body=body, depth="1"))
    items: list[Item] = []
    for response in root.findall(".//d:response", _NS):
        href = _absolute(collection, _text(response, "d:href"))
        etag = _text(response, ".//d:getetag")
        data = response.findtext(".//c:calendar-data", default="", namespaces=_NS) or ""
        if not href or not data.strip():
            continue
        events = parse_events(data)
        if events:
            items.append(Item(href=href, etag=etag, events=events))
    return items


def _safe_name(uid: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9._-]", "_", uid or "")[:200] or "event"


async def put(collection: str, login: Login, guard: Guard, *, uid: str, text: str, href: str = "", etag: str = "") -> tuple[str, str]:
    """One resource onto the server. Returns (href, etag); the etag is empty
    when the server does not send one (the next sync fills it in)."""
    target = href or f"{collection.rstrip('/')}/{_safe_name(uid)}.ics"
    extra = {"If-Match": etag} if href and etag else ({} if href else {"If-None-Match": "*"})
    async with client() as http:
        fetched = await _send(http, "PUT", target, guard, login, body=text, extra=extra, content_type="text/calendar; charset=utf-8")
    if fetched.status == 412:
        raise Stale("The calendar server has a newer version of this event.")
    if fetched.status >= 400:
        raise CalendarError(f"The calendar server answered {fetched.status} when the event was saved.")
    return target, (fetched.headers.get("etag") or "").strip()


async def remove(href: str, login: Login, guard: Guard, *, etag: str = "") -> None:
    """One resource off the server. Already gone (404) counts as done."""
    async with client() as http:
        fetched = await _send(http, "DELETE", href, guard, login, extra={"If-Match": etag} if etag else {})
    if fetched.status == 412:
        raise Stale("The calendar server has a newer version of this event.")
    if fetched.status >= 400 and fetched.status != 404:
        raise CalendarError(f"The calendar server answered {fetched.status} when the event was deleted.")


async def fetch_link(url: str, guard: Guard, *, login: Login | None = None, etag: str = "", modified: str = "") -> Link:
    """A calendar link (.ics), read only if it changed since `etag`/`modified`."""
    login = login or Login()
    extra = {"Accept": "text/calendar, text/plain;q=0.5, */*;q=0.1"}
    if etag:
        extra["If-None-Match"] = etag
    if modified:
        extra["If-Modified-Since"] = modified
    async with client() as http:
        fetched = await _send(http, "GET", url, guard, login, extra=extra)
    if fetched.status == 304:
        return Link(status=304, etag=etag, modified=modified)
    if fetched.status == 404:
        raise CalendarError("There is no calendar at that link any more.")
    if fetched.status >= 400:
        raise CalendarError(f"The calendar link answered {fetched.status}.")
    from src.reader import decode

    text = decode(fetched.body, fetched.content_type)
    if "BEGIN:VCALENDAR" not in text[:4000].upper():
        raise CalendarError("That link is not a calendar (.ics) file.")
    return Link(status=200, text=text, etag=fetched.headers.get("etag", "").strip(), modified=fetched.headers.get("last-modified", "").strip())


async def probe_link(url: str, guard: Guard) -> Link | None:
    """Whether `url` answers with a calendar file without a login. None when
    it wants a login or is something else (a CalDAV server, a web page)."""
    try:
        return await fetch_link(url, guard)
    except (LoginNeeded, CalendarError):
        return None
