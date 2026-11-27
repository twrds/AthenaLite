"""A stand-in CalDAV server and calendar link, in memory.

Tests use `FakeDav` through an httpx MockTransport (no socket). Run it as a
script to try Calendar by hand (on this computer only, no TLS):

    python tests/fake_caldav_server.py --port 5232

Then in Settings, Calendar, add `http://127.0.0.1:5232` with the user name
and password below, or the calendar link `http://127.0.0.1:5232/feeds/holidays.ics`.

What it has: a principal, a calendar home with "Work" (two-way), "Team"
(read only for this account), "Tasks" (reminders, not events) and a
scheduling inbox; ETags that change on every write; `If-Match` and
`If-None-Match` checked like a real server; and a link that answers 304
when it has not changed.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import re
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

USERNAME = "sam@caldav.example"
PASSWORD = "fake-app-pass-0451"
EMAIL = "sam@caldav.example"
HOME = "/dav/calendars/sam/"
PRINCIPAL = "/dav/principals/sam/"
WORK = f"{HOME}work/"
TEAM = f"{HOME}team/"
TASKS = f"{HOME}tasks/"
INBOX = f"{HOME}inbox/"
LINK = "/feeds/holidays.ics"

HOLIDAYS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Example//Feeds//EN\r\nX-WR-CALNAME:Holidays\r\n"
    "BEGIN:VEVENT\r\nUID:new-year@feeds.example\r\nDTSTART;VALUE=DATE:20270101\r\nDTEND;VALUE=DATE:20270102\r\n"
    "SUMMARY:New Year's Day\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:office-party@feeds.example\r\nDTSTART:20261218T160000Z\r\nDTEND:20261218T190000Z\r\n"
    "SUMMARY:Office party\r\nLOCATION:Canteen\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def _vevent(uid: str, title: str, start: str, end: str, extra: str = "") -> str:
    return (f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Example//Dav//EN\r\nBEGIN:VEVENT\r\nUID:{uid}\r\n"
            f"DTSTART:{start}\r\nDTEND:{end}\r\nSUMMARY:{title}\r\n{extra}END:VEVENT\r\nEND:VCALENDAR\r\n")


def _soon(days: int, hour: int) -> str:
    moment = (dt.datetime.now(dt.UTC) + dt.timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return moment.strftime("%Y%m%dT%H%M%SZ")


class FakeDav:
    """Events by href, each `(etag, ics)`. `refuse` makes every request fail
    with that status; `calls` records (method, path, headers)."""

    def __init__(self, *, seed: bool = True) -> None:
        self.items: dict[str, tuple[str, str]] = {}
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.version = 0
        self.refuse: int | None = None
        self.link_etag = '"h1"'
        self.link_text = HOLIDAYS
        if seed:
            self.put_direct(WORK, "standup@dav.example", "Standup", _soon(1, 9), _soon(1, 10), "RRULE:FREQ=WEEKLY\r\n")
            self.put_direct(WORK, "review@dav.example", "Supplier review", _soon(2, 13), _soon(2, 14),
                            "ORGANIZER;CN=Sam Reed:mailto:sam@caldav.example\r\n"
                            "ATTENDEE;CN=Lena Berg;PARTSTAT=ACCEPTED:mailto:lena@nordvik.example\r\n")
            self.put_direct(TEAM, "lunch@dav.example", "Team lunch", _soon(3, 11), _soon(3, 12))

    def put_direct(self, collection: str, uid: str, title: str, start: str, end: str, extra: str = "") -> str:
        """The server side making an event (another device did it)."""
        href = f"{collection}{uid}.ics"
        self.version += 1
        self.items[href] = (f'"v{self.version}"', _vevent(uid, title, start, end, extra))
        return href

    def held(self, collection: str = WORK) -> dict[str, str]:
        return {href: text for href, (_etag, text) in self.items.items() if href.startswith(collection)}

    # The protocol.

    def answer(self, method: str, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, str], bytes]:
        headers = {k.lower(): v for k, v in headers.items()}
        self.calls.append((method, path, headers))
        if self.refuse is not None:
            return self.refuse, {}, b""
        if path == "/.well-known/caldav":
            return 301, {"Location": "/dav/"}, b""
        if method == "GET" and path == LINK:
            if headers.get("if-none-match") == self.link_etag:
                return 304, {"ETag": self.link_etag}, b""
            return 200, {"Content-Type": "text/calendar; charset=utf-8", "ETag": self.link_etag}, self.link_text.encode()
        if not self._authorised(headers):
            return 401, {"WWW-Authenticate": 'Basic realm="dav"'}, b""
        if method == "PROPFIND":
            return self._propfind(path, headers.get("depth", "0"))
        if method == "REPORT":
            return self._report(path)
        if method == "PUT":
            return self._put(path, headers, body.decode("utf-8"))
        if method == "DELETE":
            return self._delete(path, headers)
        if method == "GET" and path in self.items:
            etag, text = self.items[path]
            return 200, {"Content-Type": "text/calendar", "ETag": etag}, text.encode()
        if method == "GET":
            return 200, {"Content-Type": "text/html"}, b"<html><body>CalDAV server</body></html>"
        return 405, {}, b""

    def _authorised(self, headers: dict[str, str]) -> bool:
        raw = headers.get("authorization", "")
        if not raw.lower().startswith("basic "):
            return False
        try:
            user, _, password = base64.b64decode(raw[6:]).decode().partition(":")
        except ValueError:
            return False
        return user == USERNAME and password == PASSWORD

    def _multistatus(self, responses: list[str]) -> tuple[int, dict[str, str], bytes]:
        body = ('<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                + "".join(responses) + "</d:multistatus>")
        return 207, {"Content-Type": "application/xml; charset=utf-8"}, body.encode()

    @staticmethod
    def _response(href: str, props: str) -> str:
        return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")

    def _propfind(self, path: str, depth: str) -> tuple[int, dict[str, str], bytes]:
        principal = (f"<d:current-user-principal><d:href>{PRINCIPAL}</d:href></d:current-user-principal>"
                     f"<c:calendar-home-set><d:href>{HOME}</d:href></c:calendar-home-set>"
                     f"<c:calendar-user-address-set><d:href>mailto:{EMAIL}</d:href><d:href>{PRINCIPAL}</d:href></c:calendar-user-address-set>")
        if path in ("/", "/dav/", PRINCIPAL):
            return self._multistatus([self._response(path, principal)])
        if path == HOME:
            if depth == "0":
                return self._multistatus([self._response(HOME, "<d:resourcetype><d:collection/></d:resourcetype>")])
            write = "<d:current-user-privilege-set><d:privilege><d:read/></d:privilege><d:privilege><d:write/></d:privilege></d:current-user-privilege-set>"
            read = "<d:current-user-privilege-set><d:privilege><d:read/></d:privilege></d:current-user-privilege-set>"
            cal = "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
            events = '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
            todos = '<c:supported-calendar-component-set><c:comp name="VTODO"/></c:supported-calendar-component-set>'
            return self._multistatus([
                self._response(HOME, "<d:resourcetype><d:collection/></d:resourcetype><d:displayname>Home</d:displayname>"),
                self._response(WORK, f"{cal}<d:displayname>Work</d:displayname>{events}{write}"),
                self._response(TEAM, f"{cal}<d:displayname>Team</d:displayname>{events}{read}"),
                self._response(TASKS, f"{cal}<d:displayname>Tasks</d:displayname>{todos}{write}"),
                self._response(INBOX, "<d:resourcetype><d:collection/><c:calendar/><c:schedule-inbox/></d:resourcetype>"),
            ])
        return 404, {}, b""

    def _report(self, path: str) -> tuple[int, dict[str, str], bytes]:
        responses = [self._response(href, f"<d:getetag>{etag}</d:getetag><c:calendar-data>{escape(text)}</c:calendar-data>")
                     for href, (etag, text) in self.items.items() if href.startswith(path)]
        return self._multistatus(responses)

    def _put(self, path: str, headers: dict[str, str], text: str) -> tuple[int, dict[str, str], bytes]:
        if path.startswith(TEAM):
            return 403, {}, b""
        if not path.startswith(WORK):
            return 404, {}, b""
        if "BEGIN:VCALENDAR" not in text:
            return 400, {}, b""
        current = self.items.get(path)
        if headers.get("if-none-match") == "*" and current is not None:
            return 412, {}, b""
        match = headers.get("if-match")
        if match and match != "*" and (current is None or current[0] != match):
            return 412, {}, b""
        self.version += 1
        etag = f'"v{self.version}"'
        self.items[path] = (etag, text)
        return (204 if current else 201), {"ETag": etag}, b""

    def _delete(self, path: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        current = self.items.get(path)
        if current is None:
            return 404, {}, b""
        match = headers.get("if-match")
        if match and match != current[0]:
            return 412, {}, b""
        del self.items[path]
        return 204, {}, b""

    # Seams.

    def transport(self):  # type: ignore[no-untyped-def]
        import httpx

        def handle(request: httpx.Request) -> httpx.Response:
            status, headers, body = self.answer(request.method, request.url.path, dict(request.headers), request.content)
            return httpx.Response(status, headers=headers, content=body)

        return httpx.MockTransport(handle)


def uid_of(text: str) -> str:
    match = re.search(r"^UID:(.+?)\r?$", text, re.M)
    return match.group(1).strip() if match else ""


def serve(port: int, dav: FakeDav | None = None, ready: Callable[[], None] | None = None) -> None:
    dav = dav or FakeDav()

    class Handler(BaseHTTPRequestHandler):
        def _any(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, headers, out = dav.answer(self.command, self.path.split("?", 1)[0], dict(self.headers.items()), body)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_PUT = do_DELETE = do_PROPFIND = do_REPORT = _any  # noqa: N815

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if ready:
        ready()
    print(f"Fake CalDAV on http://127.0.0.1:{port}  user {USERNAME}  password {PASSWORD}")
    print(f"Calendar link: http://127.0.0.1:{port}{LINK}")
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="A stand-in CalDAV server on this computer.")
    parser.add_argument("--port", type=int, default=5232)
    serve(parser.parse_args().port)
