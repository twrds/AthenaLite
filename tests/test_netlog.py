"""The egress log: what is kept, what is never kept, and the counts."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from core import netlog
from core.database import EgressEvent
from core.egress import assert_allowed
from core.exceptions import EgressDenied


def _client(status: int = 200) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, text="ok")), trust_env=False)


@pytest.fixture(autouse=True)
def hooked(env):
    netlog.install()
    yield


def _rows(db):
    netlog.flush()
    db.expire_all()
    return db.query(EgressEvent).order_by(EgressEvent.id).all()


def test_public_request_is_logged_without_query_headers_or_body(db) -> None:
    with _client() as client, netlog.purpose("chat"):
        client.post("https://api.example.com/v1/chat?key=sekret-query-value",
                    headers={"Authorization": "Bearer sekret-header-value"}, json={"prompt": "sekret-body-value"})
    rows = _rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert (row.host, row.path, row.method, row.purpose, row.result, row.status) == (
        "api.example.com", "/v1/chat", "POST", "chat", "sent", 200)
    assert row.bytes_out > 0
    stored = " ".join(str(getattr(row, c.name)) for c in EgressEvent.__table__.columns)
    assert "sekret" not in stored


def test_loopback_is_not_kept_by_default_but_is_with_all(db) -> None:
    with _client() as client:
        client.get("http://127.0.0.1:11434/api/tags")
    assert _rows(db) == []
    netlog.configure("all")
    with _client() as client:
        client.get("http://127.0.0.1:11434/api/tags")
    rows = _rows(db)
    assert [r.scope for r in rows] == ["loopback"]


def test_off_keeps_nothing(db) -> None:
    netlog.configure("off")
    with _client() as client:
        client.get("https://api.example.com/")
    with pytest.raises(EgressDenied):
        assert_allowed("http://169.254.169.254/")
    assert _rows(db) == []


def test_blocked_requests_are_kept(db) -> None:
    with pytest.raises(EgressDenied):
        assert_allowed("https://www.google-analytics.com/collect")
    rows = _rows(db)
    assert [(r.host, r.result) for r in rows] == [("www.google-analytics.com", "blocked")]
    assert "tracker" in rows[0].reason


def test_failed_request(db) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with httpx.Client(transport=httpx.MockTransport(boom), trust_env=False) as client, pytest.raises(httpx.ConnectError):
        client.get("https://down.example.com/")
    rows = _rows(db)
    assert [(r.result, r.reason) for r in rows] == [("failed", "ConnectError")]


def test_async_client_is_logged(db) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(204))

    async def go() -> None:
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            await client.get("https://async.example.com/x")

    asyncio.run(go())
    assert [r.host for r in _rows(db)] == ["async.example.com"]


def test_summary_counts_today(db) -> None:
    with _client() as client:
        client.get("https://a.example.com/")
        client.get("https://b.example.com/")
    with pytest.raises(EgressDenied):
        assert_allowed("http://169.254.169.254/")
    netlog.flush()
    summary = netlog.summary(db)
    assert summary["today"] == 2
    assert summary["blockedToday"] == 1
    assert summary["keepDays"] == 7


def test_entries_and_prune(db) -> None:
    old = int(time.time() * 1000) - 8 * 86_400_000
    db.add(EgressEvent(at=old, host="old.example.com", scope="public", result="sent"))
    db.add(EgressEvent(at=int(time.time() * 1000), host="new.example.com", scope="public", result="sent"))
    db.commit()
    assert [e["host"] for e in netlog.entries(db)] == ["new.example.com"]
    assert netlog.prune(db) == 1
    assert db.query(EgressEvent).count() == 1


def test_service_note(db) -> None:
    netlog.note_service("imap.example.com", 993, "imap", tls=True)
    rows = _rows(db)
    assert [(r.method, r.host, r.path, r.reason) for r in rows] == [("IMAP", "imap.example.com", ":993", "TLS")]


def test_log_routes(client) -> None:
    with _client() as http:
        http.get("https://api.example.com/")
    netlog.flush()
    data = client.get("/api/egress/log").json()
    assert data["today"] == 1 and data["entries"][0]["host"] == "api.example.com"
    assert set(data["entries"][0]) >= {"at", "host", "path", "purpose", "bytesOut", "result"}
    assert client.get("/api/egress/summary").json()["today"] == 1
    assert client.delete("/api/egress/log").json()["today"] == 0
    assert client.get("/api/egress/log").json()["entries"] == []


def test_a_write_tells_the_live_stream(db) -> None:
    from src import live

    with _client() as client:
        client.get("https://api.example.com/")
    netlog.flush()
    assert any("event: egress" in frame for _, frame in live._ring)


def test_a_purpose_left_from_another_context_does_not_raise() -> None:
    """A stopped chat closes its stream from another task, in another context."""
    import contextvars

    label = netlog.purpose("chat")
    contextvars.copy_context().run(label.__enter__)
    contextvars.copy_context().run(label.__exit__, None, None, None)
    assert label.token is None
