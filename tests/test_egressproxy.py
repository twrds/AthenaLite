"""The local proxy for helper programs: checked by the guard, logged once, robust."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from core import egress, netlog
from core.database import EgressEvent
from core.egress import Guard, NetworkPolicy
from src.egressproxy import EgressProxy

PURPOSE = "graphify"


@pytest.fixture(autouse=True)
def logged(env):
    netlog.install()
    netlog.configure("all")
    yield


def _rows(db, count: int | None = None) -> list[EgressEvent]:
    """The proxy's lines. Waits briefly for `count` of them."""
    deadline = time.monotonic() + 3
    while True:
        netlog.flush()
        db.expire_all()
        rows = db.query(EgressEvent).filter(EgressEvent.purpose == PURPOSE).order_by(EgressEvent.id).all()
        if count is None or len(rows) >= count or time.monotonic() > deadline:
            return rows
        time.sleep(0.02)


class Upstream:
    """A tiny HTTP server that answers with what it received."""

    def __init__(self) -> None:
        self.heads: list[str] = []
        self.bodies: list[bytes] = []
        self.server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        self.heads.append(head)
        lower = head.lower()
        body = b""
        if "transfer-encoding: chunked" in lower:
            while True:
                size = int((await reader.readuntil(b"\r\n")).strip(), 16)
                if size == 0:
                    await reader.readuntil(b"\r\n")
                    break
                body += await reader.readexactly(size)
                await reader.readexactly(2)
        elif "content-length:" in lower:
            length = int(lower.split("content-length:", 1)[1].split("\r\n", 1)[0])
            body = await reader.readexactly(length)
        self.bodies.append(body)
        answer = b"seen:" + body
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nKeep-Alive: timeout=5\r\n"
                     b"Content-Length: " + str(len(answer)).encode() + b"\r\n\r\n" + answer)
        await writer.drain()
        writer.close()


async def _echo_server() -> tuple[asyncio.base_events.Server, int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(4096):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def _proxy(guard: dict | None = None) -> EgressProxy:
    holder = guard if guard is not None else {"guard": Guard()}
    return EgressProxy(guard_factory=lambda: holder["guard"], purpose=PURPOSE)


async def _raw(proxy: EgressProxy, data: bytes) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]:
    """Send `data` on a raw connection and read the answer's head."""
    port = int(proxy.url.rsplit(":", 1)[1])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
    return reader, writer, head


def test_env_points_every_name_at_the_proxy_and_leaves_no_bypass() -> None:
    async def run() -> None:
        proxy = _proxy()
        with pytest.raises(RuntimeError):
            proxy.env()
        url = await proxy.start()
        assert url == proxy.url and url.startswith("http://127.0.0.1:")
        env = proxy.env()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            assert env[name] == url
        assert env["NO_PROXY"] == "" and env["no_proxy"] == ""
        assert len(env) == 8
        await proxy.stop()
        assert proxy.url is None

    asyncio.run(run())


def test_plain_http_is_forwarded_and_logged_with_sizes(db) -> None:
    async def run() -> None:
        upstream = Upstream()
        await upstream.start()
        proxy = _proxy()
        await proxy.start()
        async with httpx.AsyncClient(proxy=proxy.url, trust_env=False) as client:
            response = await client.post(
                f"http://127.0.0.1:{upstream.port}/v1/build?token=sekret-query",
                content=b"x" * 1000, headers={"X-Note": "sekret-header", "Proxy-Authorization": "Basic abc"},
            )
            assert response.status_code == 200
            assert response.content == b"seen:" + b"x" * 1000
            assert response.headers["connection"] == "close"
            assert "keep-alive" not in response.headers
            async def parts():
                for part in (b"ab", b"cd", b"ef"):
                    yield part

            chunked = await client.post(f"http://127.0.0.1:{upstream.port}/stream", content=parts())
            assert chunked.content == b"seen:abcdef"
        head = upstream.heads[0]
        assert head.startswith("POST /v1/build?token=sekret-query HTTP/1.1\r\n")
        assert "proxy-authorization" not in head.lower()
        assert "Connection: close" in head
        assert upstream.bodies[1] == b"abcdef"
        await proxy.stop()
        await upstream.stop()

    asyncio.run(run())
    rows = _rows(db, 2)
    assert len(rows) == 2
    row = rows[0]
    assert (row.method, row.host, row.path, row.scope, row.result, row.status) == (
        "POST", "127.0.0.1", "/v1/build", "loopback", "sent", 200)
    assert row.bytes_out > 1000 and row.bytes_in > 1005
    stored = " ".join(str(getattr(row, c.name)) for c in EgressEvent.__table__.columns)
    assert "sekret" not in stored
    assert rows[1].path == "/stream" and rows[1].bytes_out >= 6


def test_connect_tunnel_round_trip_is_logged(db) -> None:
    async def run() -> None:
        server, port = await _echo_server()
        proxy = _proxy()
        await proxy.start()
        reader, writer, head = await _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        assert head.startswith(b"HTTP/1.1 200 Connection established")
        writer.write(b"hello tunnel")
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(12), timeout=5) == b"hello tunnel"
        writer.close()
        await proxy.stop()
        server.close()

    asyncio.run(run())
    rows = _rows(db, 1)
    assert len(rows) == 1
    row = rows[0]
    assert (row.method, row.host, row.path, row.result, row.bytes_out, row.bytes_in) == (
        "CONNECT", "127.0.0.1", "", "sent", 12, 12)


def test_metadata_address_is_refused_and_logged_once(db) -> None:
    assert netlog.note_blocked in egress.DENIED_HOOKS

    async def run() -> None:
        proxy = _proxy()
        await proxy.start()
        reader, writer, head = await _raw(proxy, b"CONNECT 169.254.169.254:80 HTTP/1.1\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 403")
        assert b"169.254.0.0/16" in await reader.read()
        writer.close()
        await proxy.stop()

    asyncio.run(run())
    rows = _rows(db, 1)
    time.sleep(0.1)
    rows = _rows(db)
    assert [(r.host, r.result) for r in rows] == [("169.254.169.254", "blocked")]


def test_without_the_guard_hook_the_proxy_logs_the_block_itself(db, monkeypatch) -> None:
    monkeypatch.setattr(egress, "DENIED_HOOKS", [])

    async def run() -> None:
        proxy = _proxy()
        await proxy.start()
        async with httpx.AsyncClient(proxy=proxy.url, trust_env=False) as client:
            response = await client.get("http://169.254.169.254/latest/meta-data")
        assert response.status_code == 403
        await proxy.stop()

    asyncio.run(run())
    rows = _rows(db, 1)
    time.sleep(0.1)
    rows = _rows(db)
    assert [(r.method, r.host, r.path, r.result) for r in rows] == [("GET", "169.254.169.254", "/latest/meta-data", "blocked")]


def test_tracker_is_refused_before_any_lookup(db) -> None:
    async def run() -> None:
        proxy = _proxy()

        async def no_lookup(host: str, port: int) -> list[str]:
            raise AssertionError("looked up a refused host")

        proxy._resolve = no_lookup  # type: ignore[method-assign]
        await proxy.start()
        async with httpx.AsyncClient(proxy=proxy.url, trust_env=False) as client:
            response = await client.get("http://www.google-analytics.com/collect")
        assert response.status_code == 403
        assert "tracker" in response.text
        reader, writer, head = await _raw(proxy, b"CONNECT www.google-analytics.com:443 HTTP/1.1\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 403")
        writer.close()
        await proxy.stop()

    asyncio.run(run())
    rows = _rows(db, 2)
    assert [(r.host, r.result) for r in rows] == [("www.google-analytics.com", "blocked")] * 2


def test_a_name_that_points_at_metadata_is_refused(db) -> None:
    async def run() -> None:
        proxy = _proxy()

        async def rebinding(host: str, port: int) -> list[str]:
            return ["169.254.169.254"]

        proxy._resolve = rebinding  # type: ignore[method-assign]
        await proxy.start()
        reader, writer, head = await _raw(proxy, b"CONNECT files.example.com:443 HTTP/1.1\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 403")
        writer.close()
        await proxy.stop()

    asyncio.run(run())
    rows = _rows(db, 1)
    assert [(r.method, r.host, r.result) for r in rows] == [("CONNECT", "files.example.com", "blocked")]


def test_a_policy_change_applies_to_the_next_request(db) -> None:
    async def run() -> None:
        upstream = Upstream()
        await upstream.start()
        holder = {"guard": Guard()}
        proxy = _proxy(holder)

        async def local(host: str, port: int) -> list[str]:
            return ["127.0.0.1"]

        proxy._resolve = local  # type: ignore[method-assign]
        await proxy.start()
        async with httpx.AsyncClient(proxy=proxy.url, trust_env=False) as client:
            first = await client.get(f"http://files.example.com:{upstream.port}/a")
            assert first.status_code == 200
            assert f"Host: files.example.com:{upstream.port}" in upstream.heads[0]
            holder["guard"] = Guard(NetworkPolicy.ALLOWED, allowed_hosts=frozenset({"other.example"}))
            second = await client.get(f"http://files.example.com:{upstream.port}/b")
            assert second.status_code == 403
            assert "allowed places" in second.text
            third = await client.get(f"http://127.0.0.1:{upstream.port}/c")
            assert third.status_code == 200
        assert len(upstream.heads) == 2
        await proxy.stop()
        await upstream.stop()

    asyncio.run(run())
    rows = _rows(db, 3)
    assert [(r.host, r.path, r.result) for r in rows] == [
        ("files.example.com", "/a", "sent"), ("files.example.com", "", "blocked"), ("127.0.0.1", "/c", "sent")]


@pytest.mark.parametrize("request_bytes", [
    b"HELLO\r\n\r\n",
    b"GET / HTTP/1.1\r\nHost: files.example.com\r\n\r\n",
    b"GET https://files.example.com/ HTTP/1.1\r\n\r\n",
    b"CONNECT files.example.com HTTP/1.1\r\n\r\n",
    b"CONNECT files.example.com:99999 HTTP/1.1\r\n\r\n",
    b"GET http://files.example.com/ HTTP/1.1\r\nno colon here\r\n\r\n",
])
def test_malformed_requests_get_400(db, request_bytes: bytes) -> None:
    async def run() -> None:
        proxy = _proxy()
        await proxy.start()
        reader, writer, head = await _raw(proxy, request_bytes)
        assert head.startswith(b"HTTP/1.1 400")
        writer.close()
        await proxy.stop()

    asyncio.run(run())
    assert _rows(db) == []


def test_oversized_headers_are_refused() -> None:
    async def run() -> None:
        proxy = _proxy()
        await proxy.start()
        big = b"GET http://127.0.0.1/ HTTP/1.1\r\nX-Big: " + b"a" * 20_000 + b"\r\n\r\n"
        reader, writer, head = await _raw(proxy, big)
        assert head.startswith(b"HTTP/1.1 431")
        writer.close()
        await proxy.stop()

    asyncio.run(run())


def test_client_hanging_up_mid_tunnel_does_not_crash(db) -> None:
    errors: list[dict] = []

    async def run() -> None:
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: errors.append(context))
        server, port = await _echo_server()
        proxy = _proxy()
        await proxy.start()
        reader, writer, head = await _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        assert head.startswith(b"HTTP/1.1 200")
        writer.write(b"half")
        writer.transport.abort()
        # A client that drops before finishing its request line.
        port_p = int(proxy.url.rsplit(":", 1)[1])
        _, cut = await asyncio.open_connection("127.0.0.1", port_p)
        cut.write(b"CONNECT 127.0.0.1:")
        await cut.drain()
        cut.transport.abort()
        await asyncio.sleep(0.2)
        # The proxy still serves.
        reader, writer, head = await _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        assert head.startswith(b"HTTP/1.1 200")
        writer.close()
        await proxy.stop()
        server.close()

    asyncio.run(run())
    assert errors == []
    rows = _rows(db, 2)
    assert [r.result for r in rows] == ["sent", "sent"]


def test_idle_tunnel_is_closed() -> None:
    async def run() -> None:
        server, port = await _echo_server()
        proxy = _proxy()
        proxy.idle_timeout = 0.3
        await proxy.start()
        reader, writer, head = await _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        assert head.startswith(b"HTTP/1.1 200")
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        writer.close()
        await proxy.stop()
        server.close()

    asyncio.run(run())


def test_unreachable_server_is_logged_as_failed(db) -> None:
    async def run() -> None:
        server, port = await _echo_server()
        server.close()
        await server.wait_closed()
        proxy = _proxy()
        await proxy.start()
        reader, writer, head = await _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        assert head.startswith(b"HTTP/1.1 502")
        writer.close()
        await proxy.stop()

    asyncio.run(run())
    rows = _rows(db, 1)
    assert [(r.method, r.result) for r in rows] == [("CONNECT", "failed")]


def test_stop_closes_the_port_and_open_tunnels() -> None:
    async def run() -> None:
        server, port = await _echo_server()
        proxy = _proxy()
        url = await proxy.start()
        proxy_port = int(url.rsplit(":", 1)[1])
        reader, writer, head = await _raw(proxy, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        assert head.startswith(b"HTTP/1.1 200")
        await asyncio.wait_for(proxy.stop(), timeout=5)
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        writer.close()
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", proxy_port)
        server.close()

    asyncio.run(run())
