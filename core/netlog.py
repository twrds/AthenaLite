"""The egress log: what left this computer, request by request.

The guard in core/egress.py decides what may be contacted. This module
records what was, at the one place every HTTP request passes through:
httpx's `send`. The hook is installed once at start, so a module that opens
its own client is logged like every other.

Each line keeps: when, method, host and path (query dropped), where the host
is, what the request was for (a context variable the caller sets), bytes out
and in, status, time taken, and whether it was sent, failed or blocked.
Never a header, a body or a key.

Lines are written to the database and kept for `KEEP_DAYS` days, so Settings,
Privacy can show today and the week. Bodies are never written to disk.

The preference `egressLog` chooses what is kept: `public` (requests that left
this computer, the default), `all` (your own network too) or `off`. Blocked
requests are kept unless the log is off.

IMAP, SMTP and other sockets are recorded with `note_service` by the code that
opens them.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import logging
import queue
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from core import egress
from core.egress import HostScope, classify_host

log = logging.getLogger("athena.netlog")

KEEP_DAYS = 7
KEEP_VALUES = ("public", "all", "off")

PURPOSE: contextvars.ContextVar[str] = contextvars.ContextVar("athena_egress_purpose", default="")

_KEEP = {"value": "public"}
_INSTALLED = {"done": False}
_QUEUE: queue.Queue[dict[str, Any] | None] = queue.Queue()
_WRITER: dict[str, threading.Thread | None] = {"thread": None}
_WRITER_LOCK = threading.Lock()


class purpose:
    """`with netlog.purpose("chat"):` names what the requests inside are for."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.token: contextvars.Token[str] | None = None

    def __enter__(self) -> purpose:
        self.token = PURPOSE.set(self.name)
        return self

    def __exit__(self, *_: Any) -> None:
        if self.token is not None:
            # A streamed answer that is stopped closes its generator from another
            # task, in another context; there is nothing of ours to undo there.
            with contextlib.suppress(ValueError):
                PURPOSE.reset(self.token)
            self.token = None


def configure(value: object) -> None:
    _KEEP["value"] = value if value in KEEP_VALUES else "public"


def keep() -> str:
    return _KEEP["value"]


def _wanted(scope: str, result: str) -> bool:
    rule = keep()
    if rule == "off":
        return False
    if rule == "all" or result == "blocked":
        return True
    return scope == HostScope.PUBLIC.value


def _path_of(url: str) -> str:
    try:
        return (urlsplit(url).path or "/")[:255]
    except ValueError:
        return ""


# Writing: one background thread, so a request never waits on SQLite.


def _writer() -> None:
    from core.database import EgressEvent, SessionLocal, engine

    while True:
        item = _QUEUE.get()
        try:
            if item is None:
                return
            engine()
            db = SessionLocal()
            try:
                db.add(EgressEvent(**item))
                db.commit()
            finally:
                db.close()
            from src import live

            live.publish("egress", {"host": item["host"], "result": item["result"]})
        except Exception as exc:  # noqa: BLE001  the log is never load-bearing
            log.debug("egress log write failed: %s", exc.__class__.__name__)
        finally:
            _QUEUE.task_done()


def _enqueue(item: dict[str, Any]) -> None:
    with _WRITER_LOCK:
        thread = _WRITER["thread"]
        if thread is None or not thread.is_alive():
            thread = threading.Thread(target=_writer, name="egress-log", daemon=True)
            _WRITER["thread"] = thread
            thread.start()
    _QUEUE.put(item)


def flush(timeout: float = 5.0) -> None:
    """Wait until every line is written. For tests and shutdown."""
    deadline = time.monotonic() + timeout
    while _QUEUE.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.01)


def _record(*, method: str, host: str, path: str, scope: str, result: str, status: int = 0,
            bytes_out: int = 0, bytes_in: int = 0, ms: int = 0, reason: str = "") -> None:
    if not _wanted(scope, result):
        return
    _enqueue({
        "at": int(time.time() * 1000), "method": method.upper()[:16], "host": host[:255], "path": path,
        "scope": scope, "purpose": (PURPOSE.get() or "other")[:40], "bytes_out": int(bytes_out),
        "bytes_in": int(bytes_in), "status": int(status), "ms": int(ms), "result": result,
        "reason": reason[:300],
    })


def note_service(host: str, port: int, service: str, *, tls: bool) -> None:
    """A non-HTTP connection, such as IMAP. Bytes are not counted."""
    scope = classify_host(host).value
    _record(method=service, host=host, path=f":{int(port)}", scope=scope, result="sent",
            reason="TLS" if tls else "no TLS")


def note_container(image: str) -> None:
    """A Docker container given the internet (src/dockertools.py). What it reaches is
    not seen here, so it is listed as going out, once per run."""
    _record(method="DOCKER RUN", host=f"container {image}", path="", scope="public", result="sent",
            reason="A build with the internet on. Project Athena does not see where it connects.")


def note_outside(method: str, url: str, reason: str) -> None:
    """A request another program makes for Project Athena (the desktop app's
    updater), allowed by the guard first, so it is listed like the rest."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    _record(method=method, host=host, path=_path_of(url), scope=classify_host(host).value, result="sent", reason=reason)


def note_device(name: str, login: str = "") -> None:
    """Another device signed in over the tailnet (src/devices.py). Always listed,
    whatever the log keeps, so a new device never goes unseen."""
    _enqueue({
        "at": int(time.time() * 1000), "method": "SIGN IN", "host": f"device {name}"[:255], "path": "",
        "scope": "private", "purpose": "devices", "bytes_out": 0, "bytes_in": 0, "status": 0, "ms": 0,
        "result": "sent", "reason": (f"A new device signed in over your tailnet as {login}." if login
                                     else "A new device signed in over your tailnet.")[:300],
    })


def note_blocked(host: str, reason: str) -> None:
    _record(method="", host=host, path="", scope=classify_host(host).value, result="blocked", reason=reason)


# Reading, for Settings, Privacy and the line above Settings in the rail.


def _day_start(now: float | None = None) -> int:
    today = dt.datetime.fromtimestamp(now or time.time()).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(today.timestamp() * 1000)


def _row(event: Any) -> dict[str, Any]:
    return {
        "id": event.id, "at": event.at, "method": event.method, "host": event.host, "path": event.path,
        "scope": event.scope, "purpose": event.purpose, "bytesOut": event.bytes_out,
        "bytesIn": event.bytes_in, "status": event.status, "ms": event.ms, "result": event.result,
        "reason": event.reason,
    }


def entries(db: Any, *, days: int = KEEP_DAYS, limit: int = 300) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from core.database import EgressEvent

    since = int(time.time() * 1000) - max(1, min(int(days), KEEP_DAYS)) * 86_400_000
    rows = db.scalars(
        select(EgressEvent).where(EgressEvent.at >= since)
        .order_by(EgressEvent.at.desc(), EgressEvent.id.desc()).limit(max(1, min(int(limit), 1000)))
    )
    return [_row(event) for event in rows]


def summary(db: Any) -> dict[str, Any]:
    """Today's counts: requests that left this computer, and blocked ones."""
    from sqlalchemy import func, select

    from core.database import EgressEvent

    since = _day_start()
    sent = db.scalar(select(func.count()).select_from(EgressEvent).where(
        EgressEvent.at >= since, EgressEvent.scope == HostScope.PUBLIC.value, EgressEvent.result != "blocked"))
    blocked = db.scalar(select(func.count()).select_from(EgressEvent).where(
        EgressEvent.at >= since, EgressEvent.result == "blocked"))
    return {"today": int(sent or 0), "blockedToday": int(blocked or 0), "keep": keep(), "keepDays": KEEP_DAYS}


def prune(db: Any, *, days: int = KEEP_DAYS) -> int:
    from sqlalchemy import delete

    from core.database import EgressEvent

    cutoff = int(time.time() * 1000) - days * 86_400_000
    result = db.execute(delete(EgressEvent).where(EgressEvent.at < cutoff))
    db.commit()
    return int(result.rowcount or 0)


def clear(db: Any) -> None:
    from sqlalchemy import delete

    from core.database import EgressEvent

    db.execute(delete(EgressEvent))
    db.commit()


# The httpx hook.


def install() -> None:
    """Hook httpx and the guard once. Safe to call twice."""
    if _INSTALLED["done"]:
        return
    _INSTALLED["done"] = True
    import httpx

    _hook(httpx)
    egress.DENIED_HOOKS.append(note_blocked)
    try:
        import httpx2  # a fork of httpx some libraries use (the MCP SDK)
    except ImportError:
        return
    _hook(httpx2)


def _hook(httpx: Any) -> None:
    def _size(request: Any) -> int:
        try:
            return len(request.content or b"")
        except Exception:  # noqa: BLE001  a streamed upload has no length here
            return 0

    def _done(request: Any, started: float, response: Any = None, error: str = "") -> None:
        host = request.url.host or ""
        scope = classify_host(host).value
        _record(
            method=request.method, host=host, path=_path_of(str(request.url)), scope=scope,
            result="failed" if error else "sent", status=getattr(response, "status_code", 0) or 0,
            bytes_out=_size(request), ms=int((time.monotonic() - started) * 1000), reason=error,
            bytes_in=int(response.headers.get("content-length") or 0) if response is not None else 0,
        )

    original_async = httpx.AsyncClient.send
    original_sync = httpx.Client.send

    async def send_async(self: Any, request: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            response = await original_async(self, request, **kwargs)
        except Exception as exc:
            _done(request, started, error=exc.__class__.__name__)
            raise
        _done(request, started, response)
        return response

    def send_sync(self: Any, request: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            response = original_sync(self, request, **kwargs)
        except Exception as exc:
            _done(request, started, error=exc.__class__.__name__)
            raise
        _done(request, started, response)
        return response

    httpx.AsyncClient.send = send_async  # type: ignore[method-assign]
    httpx.Client.send = send_sync  # type: ignore[method-assign]
