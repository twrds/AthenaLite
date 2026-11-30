"""Tokens generated: counted from every answer, exact when the server says, an
estimate when it does not, kept by day, and told on the live stream."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Any

import httpx

from core.database import get_pref, set_pref
from src import live, providers, tokencount
from src.providers import Target
from tests.fakemodel import FakeModel

LOCAL = Target("lmstudio", "http://127.0.0.1:1234/v1", "local-model", label="LM Studio")
CLAUDE = Target("anthropic", "https://api.anthropic.com", "claude-test", api_key="test-key-1234", label="Anthropic", kind="cloud")
MESSAGES = [{"role": "user", "content": "Hi"}]


def answer(target: Target, transport: httpx.AsyncBaseTransport) -> list[dict[str, Any]]:
    async def go() -> list[dict[str, Any]]:
        return [e async for e in providers.stream_chat(target, MESSAGES, [], transport=transport)]

    return asyncio.run(go())


def test_an_answer_adds_the_count_the_server_gave(env) -> None:
    fake = FakeModel([[("text", "Hello there, how can I help?")]])
    answer(LOCAL, fake.transport)
    assert fake.requests[0]["body"]["stream_options"] == {"include_usage": True}, "OpenAI-style servers are asked for their counts"
    assert tokencount.summary() == {"total": 5, "today": 5, "week": 5}
    claude = FakeModel([[("text", "Hi.")]], dialect="anthropic")
    answer(CLAUDE, claude.transport)
    assert tokencount.summary()["total"] == 12, "Anthropic's output_tokens"


def test_a_server_that_gives_no_count_is_estimated_from_the_text(env) -> None:
    text = "x" * 400

    def handler(request: httpx.Request) -> httpx.Response:
        frames = [{"choices": [{"delta": {"content": text}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
        body = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    answer(LOCAL, httpx.MockTransport(handler))
    assert tokencount.summary()["total"] == 100, "about 4 characters a token"


def test_a_server_that_refuses_stream_options_is_asked_again_without_it(env) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "stream_options" in body:
            return httpx.Response(400, json={"error": {"message": "Unrecognized request argument supplied: stream_options"}})
        frames = [{"choices": [{"delta": {"content": "Fine without it."}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
        return httpx.Response(200, content=("".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n").encode(),
                              headers={"content-type": "text/event-stream"})

    events = answer(LOCAL, httpx.MockTransport(handler))
    assert "".join(e.get("text", "") for e in events) == "Fine without it."
    assert ["stream_options" in b for b in seen] == [True, False]


def test_what_was_written_counts_even_when_the_answer_fails(env) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="broken")

    try:
        answer(LOCAL, httpx.MockTransport(handler))
    except Exception:  # noqa: BLE001
        pass
    assert tokencount.summary()["total"] == 0, "nothing was written"


def test_the_total_is_kept_by_day_and_old_days_go(env, db) -> None:
    old = (dt.date.today() - dt.timedelta(days=20)).isoformat()
    last_week = (dt.date.today() - dt.timedelta(days=3)).isoformat()
    long_ago = (dt.date.today() - dt.timedelta(days=9)).isoformat()
    set_pref(db, tokencount.PREF, {"total": 1_000_000, "days": {old: 50, long_ago: 70, last_week: 300}})
    db.commit()
    tokencount.reset()
    tokencount.finish("a", 25)
    assert tokencount.summary() == {"total": 1_000_025, "today": 25, "week": 325}
    db.expire_all()
    kept = get_pref(db, tokencount.PREF)
    assert kept["total"] == 1_000_025 and old not in kept["days"] and kept["days"][long_ago] == 70, "two weeks are kept"


def test_an_answer_in_flight_counts_toward_the_total_and_tells_the_live_stream(env) -> None:
    tokencount.finish("before", 10)
    live.reset()
    tokencount.progress("k", 40)
    assert tokencount.summary()["total"] == 50, "what is streaming now is in the number"
    tokencount.progress("k", 44)  # told again only after a moment
    frames = [frame for _, frame in live._ring if "event: tokens" in frame]
    assert len(frames) == 1 and '"total": 50' in frames[0]
    tokencount.finish("k", 42)
    assert tokencount.summary()["total"] == 52, "the exact count replaces the estimate"


def test_the_page_gets_the_count_at_start_and_on_request(client) -> None:
    tokencount.finish("x", 7)
    assert client.get("/api/state").json()["tokens"] == {"total": 7, "today": 7, "week": 7}
    assert client.get("/api/tokens").json()["total"] == 7
