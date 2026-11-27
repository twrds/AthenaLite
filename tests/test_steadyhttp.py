"""Model requests ride out a flaky name lookup (a `.local` server on Windows)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from core.exceptions import NetworkFailure
from src import providers, steadyhttp
from src.steadyhttp import SteadyTransport

LOOKUP = "[Errno 11001] getaddrinfo failed"


class _Stream:
    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, name: str):
        return (self.address, 8080) if name == "server_addr" else None


@pytest.fixture(autouse=True)
def forget():
    steadyhttp.KNOWN.clear()
    yield
    steadyhttp.KNOWN.clear()


def _no_wait():
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    return waits, sleep


def _send(transport: httpx.AsyncBaseTransport, url: str = "http://box.local:8080/v1/models", **kwargs) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            return await client.post(url, json={"model": "m"}, **kwargs)

    return asyncio.run(go())


def test_a_failed_lookup_is_tried_again() -> None:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if len(seen) == 1:
            raise httpx.ConnectError(LOOKUP)
        return httpx.Response(200, json={"ok": True}, extensions={"network_stream": _Stream("192.168.1.50")})

    waits, sleep = _no_wait()
    response = _send(SteadyTransport(httpx.MockTransport(handle), sleep=sleep))
    assert response.status_code == 200 and seen == ["box.local", "box.local"] and waits == [0.6]
    assert steadyhttp.KNOWN == {"box.local": "192.168.1.50"}, "the address that worked is remembered"


def test_when_the_name_cannot_be_looked_up_the_last_address_is_used() -> None:
    steadyhttp.KNOWN["box.local"] = "192.168.1.50"
    seen: list[tuple[str, str, bytes]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers["host"], request.read()))
        if request.url.host == "box.local":
            raise httpx.ConnectError(LOOKUP)
        return httpx.Response(200, json={"ok": True})

    waits, sleep = _no_wait()
    response = _send(SteadyTransport(httpx.MockTransport(handle), sleep=sleep))
    assert response.status_code == 200
    assert seen[0][0] == "box.local" and seen[1][:2] == ("192.168.1.50", "box.local:8080"), "same Host header"
    assert json.loads(seen[1][2]) == {"model": "m"}, "the same body"


def test_https_keeps_the_name() -> None:
    steadyhttp.KNOWN["api.example.com"] = "203.0.113.7"
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        raise httpx.ConnectError(LOOKUP)

    waits, sleep = _no_wait()
    with pytest.raises(httpx.ConnectError):
        _send(SteadyTransport(httpx.MockTransport(handle), sleep=sleep), "https://api.example.com/v1/models")
    assert seen == ["api.example.com"] * 3 and waits == [0.6, 1.2]


def test_a_body_that_cannot_be_sent_again_is_not_retried() -> None:
    calls: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError(LOOKUP)

    async def body():
        yield b"{}"

    waits, sleep = _no_wait()

    async def go() -> None:
        async with httpx.AsyncClient(transport=SteadyTransport(httpx.MockTransport(handle), sleep=sleep), trust_env=False) as client:
            await client.post("http://box.local:8080/v1/x", content=body())

    with pytest.raises(httpx.ConnectError):
        asyncio.run(go())
    assert calls == [1]


def test_the_chat_says_the_name_could_not_be_looked_up() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(LOOKUP)

    waits, sleep = _no_wait()
    target = providers.Target(provider="openai-compatible", base_url="http://box.local:8080/v1", model="m", label="Box")

    async def go() -> None:
        transport = SteadyTransport(httpx.MockTransport(handle), sleep=sleep)
        async for _ in providers.stream_chat(target, [{"role": "user", "content": "Hi"}], transport=transport):
            pass

    with pytest.raises(NetworkFailure) as info:
        asyncio.run(go())
    assert info.value.message == ("Could not reach Box: this computer could not look up box.local. "
                                  "Its IP address in Settings, Models avoids that.")
    assert len(waits) == 2, "three tries before giving up"


def test_lookup_failures_are_told_apart() -> None:
    assert steadyhttp.lookup_failed(httpx.ConnectError(LOOKUP))
    assert steadyhttp.lookup_failed(httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known"))
    assert not steadyhttp.lookup_failed(httpx.ConnectError("All connection attempts failed"))


def test_when_no_address_of_the_name_answers_the_last_good_one_is_tried() -> None:
    steadyhttp.KNOWN["box.local"] = "192.168.1.50"
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "box.local":
            raise httpx.ConnectError("All connection attempts failed")
        return httpx.Response(200, json={"ok": True})

    waits, sleep = _no_wait()
    assert _send(SteadyTransport(httpx.MockTransport(handle), sleep=sleep)).status_code == 200
    assert seen == ["box.local", "192.168.1.50"]
