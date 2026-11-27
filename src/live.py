"""What just changed, told to the page as it happens.

Code that changes state calls `publish(topic, payload)`. The page holds one
`GET /api/live` stream open and hears about it at once. Topics are nouns for
what changed (`prefs`, `egress`); the payload says enough to decide whether to
refresh, never the data itself.

Local only: the stream is one more route on the loopback server. A page that
cannot hold the stream open loses only immediacy, because every view fetches
when it opens. Publishers may call from any thread; subscribers live on the
server's loop, which `attach()` records at start.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

#: Events kept for a page that reconnects with `Last-Event-ID`.
KEPT = 200
KEEPALIVE_SECONDS = 20.0
QUEUE_SIZE = 500

_loop: asyncio.AbstractEventLoop | None = None
_lock = threading.Lock()
_seq = 0
_ring: deque[tuple[int, str]] = deque(maxlen=KEPT)
_subscribers: set[asyncio.Queue] = set()


def attach(loop: asyncio.AbstractEventLoop | None) -> None:
    global _loop
    _loop = loop


def subscribers() -> int:
    return len(_subscribers)


def publish(topic: str, payload: dict[str, Any] | None = None) -> int:
    """Tell every open stream. Returns the event's sequence number."""
    global _seq
    body = {"topic": topic, "at": int(time.time() * 1000), **(payload or {})}
    with _lock:
        _seq += 1
        seq = _seq
        frame = f"id: {seq}\nevent: {topic}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"
        _ring.append((seq, frame))
        targets = list(_subscribers)
    loop = _loop
    if not targets or loop is None or loop.is_closed():
        return seq

    def deliver() -> None:
        for target in targets:
            with contextlib.suppress(asyncio.QueueFull):
                target.put_nowait(frame)

    # Always through the loop, from any thread, so events keep their order.
    loop.call_soon_threadsafe(deliver)
    return seq


def close_all() -> None:
    """End every open stream, so the server can stop without waiting on them.
    The page reconnects to whatever server answers next."""
    with _lock:
        targets = list(_subscribers)
    loop = _loop
    if not targets or loop is None or loop.is_closed():
        return

    def end() -> None:
        for target in targets:
            with contextlib.suppress(asyncio.QueueFull):
                target.put_nowait(None)

    loop.call_soon_threadsafe(end)


def _replay(after: int) -> list[str]:
    with _lock:
        return [frame for seq, frame in _ring if seq > after]


async def subscribe(*, last_id: int = 0) -> AsyncIterator[str]:
    """What was missed since `last_id`, then everything new, with a keepalive
    while nothing happens."""
    inbox: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
    with _lock:
        _subscribers.add(inbox)
    try:
        yield ": connected\n\n"
        for frame in _replay(last_id):
            yield frame
        while True:
            try:
                frame = await asyncio.wait_for(inbox.get(), timeout=KEEPALIVE_SECONDS)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            if frame is None:  # the server is stopping
                return
            yield frame
    finally:
        with _lock:
            _subscribers.discard(inbox)


def reset() -> None:
    """For tests."""
    global _seq
    with _lock:
        _seq = 0
        _ring.clear()
        _subscribers.clear()
