"""A local proxy for helper programs.

Helper processes (Graphify, later MCP servers) are started with HTTP_PROXY and
HTTPS_PROXY pointing here, so their traffic meets the same network guard
(core/egress.py) and lands in the same egress log (core/netlog.py) as the
app's own requests.

It speaks two forms:

    CONNECT host:port        an HTTPS tunnel. Checked as https://host:port/,
                             then bytes are piped both ways, unread.
    GET http://host/path     a plain HTTP request in absolute form. Checked,
                             forwarded on a new connection, one request per
                             client connection.

Anything else gets 400. A refused destination gets 403 before any DNS lookup
or connection. After the guard allows a name, the resolved addresses are
checked once more, so a name that points at 169.254.0.0/16 is refused too.

Only metadata is logged: method, host, path (no query), scope, result, bytes
and time. Never a header or a body.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from core import egress, netlog
from core.egress import Guard, HostScope, assert_allowed, classify_host
from core.exceptions import EgressDenied, InvalidURL

log = logging.getLogger("athena.egressproxy")

CONNECT_TIMEOUT = 10.0
IDLE_TIMEOUT = 300.0
HEAD_TIMEOUT = 30.0
MAX_HEAD = 16 * 1024
CHUNK = 64 * 1024

#: Hop-by-hop headers, dropped when a request or an answer is passed on.
HOP_HEADERS = frozenset({
    "connection", "keep-alive", "proxy-connection", "proxy-authorization", "proxy-authenticate",
    "te", "trailer", "upgrade",
})

PROXY_ENV_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


class _BadRequest(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


class _Refused(Exception):
    """The destination may not be contacted. `logged` says whether the guard's
    hook already wrote the blocked line."""

    def __init__(self, text: str, *, logged: bool) -> None:
        super().__init__(text)
        self.text = text
        self.logged = logged


class _Counter:
    def __init__(self) -> None:
        self.out = 0
        self.inn = 0
        self.last = time.monotonic()


class EgressProxy:
    """An HTTP proxy on 127.0.0.1 that checks and logs every request."""

    connect_timeout = CONNECT_TIMEOUT
    idle_timeout = IDLE_TIMEOUT
    head_timeout = HEAD_TIMEOUT

    def __init__(self, *, guard_factory: Callable[[], Guard], purpose: str) -> None:
        self._guard_factory = guard_factory
        self.purpose = purpose
        self._server: asyncio.base_events.Server | None = None
        self._url: str | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def url(self) -> str | None:
        return self._url

    def env(self) -> dict[str, str]:
        """Environment for a helper process. NO_PROXY is empty, so even loopback goes through."""
        if not self._url:
            raise RuntimeError("The proxy is not running.")
        values = dict.fromkeys(PROXY_ENV_NAMES, self._url)
        values["NO_PROXY"] = ""
        values["no_proxy"] = ""
        return values

    async def start(self) -> str:
        if self._url:
            return self._url
        self._server = await asyncio.start_server(self._handle, host="127.0.0.1", port=0, limit=MAX_HEAD)
        port = self._server.sockets[0].getsockname()[1]
        self._url = f"http://127.0.0.1:{port}"
        return self._url

    async def stop(self) -> None:
        server, self._server, self._url = self._server, None, None
        if server is None:
            return
        server.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(server.wait_closed(), timeout=5)

    # One client connection.

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            with netlog.purpose(self.purpose):
                await self._serve(reader, writer)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001  a client must never take the loop down
            log.debug("proxy connection ended: %s", exc.__class__.__name__)
        finally:
            await _close(writer)
            if task is not None:
                self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(_read_head(reader), timeout=self.head_timeout)
            method, target, headers = _parse_head(head)
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            return
        except _BadRequest as bad:
            await _answer(writer, bad.status, bad.text)
            return
        if method == "CONNECT":
            await self._tunnel(target, reader, writer)
        else:
            await self._forward(method, target, headers, reader, writer)

    # Checks.

    def _check(self, url: str) -> None:
        try:
            assert_allowed(url, self._guard_factory())
        except EgressDenied as exc:
            # With netlog installed, the guard's DENIED_HOOKS already wrote the
            # blocked line (under our purpose). Without it, the proxy writes it.
            raise _Refused(str(exc), logged=netlog.note_blocked in egress.DENIED_HOOKS) from exc
        except InvalidURL as exc:
            raise _BadRequest(400, str(exc)) from exc

    async def _resolve(self, host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return list(dict.fromkeys(info[4][0] for info in infos))

    async def _open(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Resolve, refuse a metadata address, and connect. One time limit for all of it."""

        async def connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            addresses = await self._resolve(host, port)
            if any(classify_host(address) is HostScope.BLOCKED for address in addresses):
                raise _Refused(f"Blocked '{host}'. It points at 169.254.0.0/16, which holds cloud metadata services.",
                               logged=False)
            last: Exception = OSError("no address")
            for address in addresses:
                try:
                    return await asyncio.open_connection(address, port, limit=CHUNK)
                except OSError as exc:
                    last = exc
            raise last

        return await asyncio.wait_for(connect(), timeout=self.connect_timeout)

    def _log(self, *, method: str, host: str, path: str, result: str, counter: _Counter, started: float,
             status: int = 0, reason: str = "") -> None:
        netlog._record(
            method=method, host=host, path=path, scope=classify_host(host).value, result=result, status=status,
            bytes_out=counter.out, bytes_in=counter.inn, ms=int((time.monotonic() - started) * 1000), reason=reason,
        )

    # CONNECT host:port

    async def _tunnel(self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        started = time.monotonic()
        counter = _Counter()
        try:
            host, port = _split_authority(target, default_port=None)
            netloc = f"[{host}]" if ":" in host else host
            self._check(f"https://{netloc}:{port}/")
            upstream_reader, upstream_writer = await self._open(host, port)
        except _BadRequest as bad:
            await _answer(writer, bad.status, bad.text)
            return
        except _Refused as refused:
            await self._refuse(writer, "CONNECT", host, "", refused, counter, started)
            return
        except (OSError, TimeoutError) as exc:
            await _answer(writer, 502, "Could not reach the server.")
            self._log(method="CONNECT", host=host, path="", result="failed", counter=counter, started=started,
                      reason=exc.__class__.__name__)
            return
        try:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await self._pipe(reader, writer, upstream_reader, upstream_writer, counter)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._log(method="CONNECT", host=host, path="", result="sent", counter=counter, started=started, status=200)
            await _close(upstream_writer)

    async def _pipe(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter,
                    upstream_reader: asyncio.StreamReader, upstream_writer: asyncio.StreamWriter, counter: _Counter) -> None:
        """Copy both ways until either side closes or nothing moves for `idle_timeout`."""

        async def copy(source: asyncio.StreamReader, sink: asyncio.StreamWriter, outbound: bool) -> None:
            while True:
                try:
                    data = await asyncio.wait_for(source.read(CHUNK), timeout=min(self.idle_timeout, 30.0))
                except TimeoutError:
                    if time.monotonic() - counter.last >= self.idle_timeout:
                        return
                    continue
                except OSError:
                    return
                if not data:
                    return
                counter.last = time.monotonic()
                if outbound:
                    counter.out += len(data)
                else:
                    counter.inn += len(data)
                try:
                    sink.write(data)
                    await sink.drain()
                except OSError:
                    return

        tasks = [
            asyncio.ensure_future(copy(client_reader, upstream_writer, True)),
            asyncio.ensure_future(copy(upstream_reader, client_writer, False)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    # GET http://host/path

    async def _forward(self, method: str, target: str, headers: list[tuple[str, str]],
                       reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        started = time.monotonic()
        counter = _Counter()
        try:
            parts = urlsplit(target)
            if parts.scheme.lower() != "http" or not parts.hostname:
                raise _BadRequest(400, "Send an absolute http:// address, or use CONNECT for https.")
            host = parts.hostname
            port = parts.port or 80
        except ValueError:
            await _answer(writer, 400, "Could not read the address.")
            return
        except _BadRequest as bad:
            await _answer(writer, bad.status, bad.text)
            return
        path = netlog._path_of(target)
        try:
            self._check(target)
            upstream_reader, upstream_writer = await self._open(host, port)
        except _BadRequest as bad:
            await _answer(writer, bad.status, bad.text)
            return
        except _Refused as refused:
            await self._refuse(writer, method, host, path, refused, counter, started)
            return
        except (OSError, TimeoutError) as exc:
            await _answer(writer, 502, "Could not reach the server.")
            self._log(method=method, host=host, path=path, result="failed", counter=counter, started=started,
                      reason=exc.__class__.__name__)
            return

        status = 0
        result, reason = "sent", ""
        try:
            request_path = parts.path or "/"
            if parts.query:
                request_path += "?" + parts.query
            lines = [f"{method} {request_path} HTTP/1.1"]
            if not any(name.lower() == "host" for name, _ in headers):
                lines.append(f"Host: {parts.netloc.rpartition('@')[2]}")
            lines += [f"{name}: {value}" for name, value in _pass_on(headers)]
            lines.append("Connection: close")
            out = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
            upstream_writer.write(out)
            counter.out += len(out)
            counter.out += await _copy_body(reader, upstream_writer, headers, has_body=True)
            await upstream_writer.drain()

            while True:
                response = await asyncio.wait_for(_read_head(upstream_reader), timeout=self.idle_timeout)
                counter.inn += len(response)
                status, response_headers = _parse_response(response)
                lines = [response.split(b"\r\n", 1)[0].decode("latin-1")]
                lines += [f"{name}: {value}" for name, value in _pass_on(response_headers)]
                lines.append("Connection: close")
                writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
                await writer.drain()
                if not (100 <= status < 200 and status != 101):
                    break
            no_body = method == "HEAD" or status in (204, 304) or 100 <= status < 200
            counter.inn += await _copy_body(upstream_reader, writer, response_headers, has_body=not no_body,
                                            until_eof=True, idle=self.idle_timeout)
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, _BadRequest) as exc:
            if not status:
                result, reason = "failed", exc.__class__.__name__
                with contextlib.suppress(Exception):
                    await _answer(writer, 502, "The server did not answer.")
        finally:
            self._log(method=method, host=host, path=path, result=result, counter=counter, started=started,
                      status=status, reason=reason)
            await _close(upstream_writer)

    async def _refuse(self, writer: asyncio.StreamWriter, method: str, host: str, path: str, refused: _Refused,
                      counter: _Counter, started: float) -> None:
        if not refused.logged:
            self._log(method=method, host=host, path=path, result="blocked", counter=counter,
                      started=started, reason=refused.text)
        await _answer(writer, 403, refused.text)


# HTTP plumbing.

_REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 431: "Request Header Fields Too Large",
            502: "Bad Gateway"}


async def _answer(writer: asyncio.StreamWriter, status: int, text: str) -> None:
    body = (text.strip() + "\n").encode("utf-8")
    head = (f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\nContent-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("latin-1")
    with contextlib.suppress(OSError):
        writer.write(head + body)
        await writer.drain()


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), timeout=2)


async def _read_head(reader: asyncio.StreamReader) -> bytes:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise _BadRequest(431, "The request headers are too large.") from exc
    except asyncio.IncompleteReadError as exc:
        if exc.partial.strip():
            raise _BadRequest(400, "The request ended early.") from exc
        raise
    if len(head) > MAX_HEAD:
        raise _BadRequest(431, "The request headers are too large.")
    return head


def _parse_headers(lines: list[str]) -> list[tuple[str, str]]:
    headers = []
    for line in lines:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip():
            raise _BadRequest(400, "A header could not be read.")
        headers.append((name, value.strip()))
    return headers


def _parse_head(head: bytes) -> tuple[str, str, list[tuple[str, str]]]:
    lines = head.decode("latin-1").split("\r\n")
    words = lines[0].split(" ")
    if len(words) != 3 or not words[0].isalpha() or not words[0].isupper() or not words[2].startswith("HTTP/1."):
        raise _BadRequest(400, "The request line could not be read.")
    method, target, _ = words
    if method != "CONNECT" and not target.lower().startswith("http://"):
        raise _BadRequest(400, "Send an absolute http:// address, or use CONNECT for https.")
    return method, target, _parse_headers(lines[1:])


def _parse_response(head: bytes) -> tuple[int, list[tuple[str, str]]]:
    lines = head.decode("latin-1").split("\r\n")
    words = lines[0].split(" ", 2)
    if len(words) < 2 or not words[0].startswith("HTTP/") or not words[1].isdigit():
        raise _BadRequest(502, "The server's answer could not be read.")
    return int(words[1]), _parse_headers(lines[1:])


def _pass_on(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    named = {token.strip().lower() for name, value in headers if name.lower() == "connection" for token in value.split(",")}
    return [(name, value) for name, value in headers if name.lower() not in HOP_HEADERS and name.lower() not in named]


def _header(headers: list[tuple[str, str]], wanted: str) -> str | None:
    for name, value in headers:
        if name.lower() == wanted:
            return value
    return None


async def _copy_body(source: asyncio.StreamReader, sink: asyncio.StreamWriter, headers: list[tuple[str, str]], *,
                     has_body: bool, until_eof: bool = False, idle: float = IDLE_TIMEOUT) -> int:
    """Copy one message body as-is: by Content-Length, chunked framing, or (for an answer) until the server closes."""
    if not has_body:
        return 0
    copied = 0

    async def take(data: bytes) -> None:
        nonlocal copied
        copied += len(data)
        sink.write(data)
        await sink.drain()

    encoding = (_header(headers, "transfer-encoding") or "").lower()
    length = _header(headers, "content-length")
    if "chunked" in encoding:
        while True:
            line = await asyncio.wait_for(source.readuntil(b"\r\n"), timeout=idle)
            await take(line)
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError as exc:
                raise _BadRequest(400, "A chunk could not be read.") from exc
            if size == 0:
                while True:
                    trailer = await asyncio.wait_for(source.readuntil(b"\r\n"), timeout=idle)
                    await take(trailer)
                    if trailer == b"\r\n":
                        return copied
            remaining = size + 2
            while remaining:
                data = await asyncio.wait_for(source.read(min(CHUNK, remaining)), timeout=idle)
                if not data:
                    raise asyncio.IncompleteReadError(b"", remaining)
                remaining -= len(data)
                await take(data)
    if length is not None:
        try:
            remaining = int(length)
        except ValueError as exc:
            raise _BadRequest(400, "Content-Length could not be read.") from exc
        while remaining > 0:
            data = await asyncio.wait_for(source.read(min(CHUNK, remaining)), timeout=idle)
            if not data:
                raise asyncio.IncompleteReadError(b"", remaining)
            remaining -= len(data)
            await take(data)
        return copied
    if until_eof:
        while data := await asyncio.wait_for(source.read(CHUNK), timeout=idle):
            await take(data)
    return copied


def _split_authority(target: str, *, default_port: int | None) -> tuple[str, int]:
    """`host:port` or `[v6]:port`."""
    if target.startswith("["):
        host, sep, rest = target[1:].partition("]")
        port_text = rest.removeprefix(":") if sep else ""
    else:
        host, _, port_text = target.rpartition(":") if ":" in target else (target, "", "")
    host = host.strip().lower()
    if not host or any(c in host for c in "/@ "):
        raise _BadRequest(400, "CONNECT needs host:port.")
    if not port_text:
        if default_port is None:
            raise _BadRequest(400, "CONNECT needs host:port.")
        return host, default_port
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise _BadRequest(400, "The port is not a number between 1 and 65535.")
    return host, int(port_text)

