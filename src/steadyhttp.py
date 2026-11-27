"""Connections that ride out a flaky name lookup.

A model server on your own network is often reached by a name like
`box.local`. Windows looks such names up over multicast DNS, which fails now
and then (`getaddrinfo failed`), and every round of a chat turn is a new
request with a new lookup, so one miss used to end the turn.

`SteadyTransport` wraps httpx's transport:

- A failed connection is tried again a few times with short pauses. Nothing
  was sent yet, so that is always safe; only requests whose body can be sent
  again (bytes, as every JSON request is) are retried.
- The address a name last connected to is remembered. When connecting by
  name fails (the lookup failed, or none of the addresses it gave answered),
  a plain-http request is tried at that address, with the same Host header.
  https keeps the name, so its certificate still matches.

The network guard and the egress log see the request as it was made, by
name, before it reaches this transport.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

log = logging.getLogger("athena.http")

ATTEMPTS = 3
PAUSE_SECONDS = 0.6

#: Host name to the IPv4 address it last connected to.
KNOWN: dict[str, str] = {}


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def lookup_failed(exc: BaseException) -> bool:
    """Whether a connect error was the name lookup failing."""
    seen: BaseException | None = exc
    while seen is not None:
        text = str(seen).lower()
        if "getaddrinfo" in text or "name or service not known" in text or "nodename nor servname" in text \
                or "name resolution" in text:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _remember(host: str, response: httpx.Response) -> None:
    stream = response.extensions.get("network_stream")
    if stream is None or _is_address(host):
        return
    try:
        address = stream.get_extra_info("server_addr")
    except Exception:  # noqa: BLE001  a stream that cannot say
        return
    if isinstance(address, tuple) and address and isinstance(address[0], str):
        try:
            if ipaddress.ip_address(address[0]).version == 4:
                KNOWN[host] = address[0]
        except ValueError:
            pass


def _to_address(request: httpx.Request, address: str) -> httpx.Request:
    return httpx.Request(request.method, request.url.copy_with(host=address), headers=request.headers,
                         stream=request.stream, extensions=request.extensions)


class SteadyTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport | None = None, *, attempts: int = ATTEMPTS,
                 pause: float = PAUSE_SECONDS, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self._inner = inner or httpx.AsyncHTTPTransport()
        self._attempts = max(1, attempts)
        self._pause = pause
        self._sleep = sleep

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        again = isinstance(request.stream, httpx.ByteStream)
        failure: httpx.ConnectError | None = None
        for attempt in range(1, self._attempts + 1):
            target = request
            if failure is not None and request.url.scheme == "http" and host in KNOWN:
                target = _to_address(request, KNOWN[host])
            try:
                response = await self._inner.handle_async_request(target)
            except httpx.ConnectError as exc:
                failure = exc
                log.warning("connecting to %s failed (attempt %d of %d): %s", host, attempt, self._attempts, exc)
                if not again or attempt == self._attempts:
                    raise
                await self._sleep(self._pause * attempt)
                continue
            if target is request:
                _remember(host, response)
            elif failure is not None:
                log.warning("reached %s at its last known address %s", host, KNOWN.get(host))
            return response
        raise failure or httpx.ConnectError("Could not connect.")  # pragma: no cover, the loop returns or raises

    async def aclose(self) -> None:
        await self._inner.aclose()
