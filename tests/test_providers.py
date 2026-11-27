"""The provider layer: three wire formats in, one event stream out."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from core.egress import Guard, NetworkPolicy
from core.exceptions import EgressDenied, NetworkFailure
from src import providers
from src.providers import Target
from tests.fakemodel import FakeModel

TARGETS = {
    "openai": Target("lmstudio", "http://127.0.0.1:1234/v1", "local-model", label="LM Studio"),
    "anthropic": Target("anthropic", "https://api.anthropic.com", "claude-test", api_key="test-key-1234", label="Anthropic", kind="cloud"),
    "ollama": Target("ollama", "http://127.0.0.1:11434", "qwen3:14b", label="Ollama"),
}
TOOLS = [{"name": "read_file", "description": "Read a file.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}]
MESSAGES = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hi"}]


def collect(target: Target, fake: FakeModel, messages=MESSAGES, tools=TOOLS) -> list[dict[str, Any]]:
    async def go() -> list[dict[str, Any]]:
        return [e async for e in providers.stream_chat(target, messages, tools, transport=fake.transport)]

    return asyncio.run(go())


@pytest.mark.parametrize("dialect", ["openai", "anthropic", "ollama"])
def test_text_reasoning_and_tool_calls(dialect: str) -> None:
    fake = FakeModel([[("think", "Let me look."), ("text", "Reading it now."), ("call", "read_file", {"path": "a.md"}), ("call", "read_file", {"path": "b.md"})]], dialect)
    events = collect(TARGETS[dialect], fake)
    text = "".join(e["text"] for e in events if e["type"] == "text")
    assert text == "Reading it now."
    assert any(e["type"] == "reasoning" and e["text"] == "Let me look." for e in events)
    calls = next(e["calls"] for e in events if e["type"] == "tool_calls")
    assert [(c["name"], c["arguments"]) for c in calls] == [("read_file", {"path": "a.md"}), ("read_file", {"path": "b.md"})]
    assert all(c["id"] for c in calls)
    assert events[-1]["type"] == "done"


def test_request_shapes() -> None:
    history = [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Read a.md"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "read_file", "arguments": {"path": "a.md"}}]},
        {"role": "tool", "content": "# A", "tool_call_id": "c1", "name": "read_file"},
    ]
    for dialect in ("openai", "anthropic", "ollama"):
        fake = FakeModel([[("text", "Done.")]], dialect)
        collect(TARGETS[dialect], fake, messages=history)
        request = fake.requests[0]
        body = request["body"]
        assert body["stream"] is True
        if dialect == "openai":
            assert request["url"] == "http://127.0.0.1:1234/v1/chat/completions"
            assert body["messages"][2]["tool_calls"][0]["function"] == {"name": "read_file", "arguments": '{"path": "a.md"}'}
            assert body["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "# A"}
            assert body["tools"][0]["function"]["name"] == "read_file"
            assert "authorization" not in request["headers"]
        elif dialect == "anthropic":
            assert request["url"] == "https://api.anthropic.com/v1/messages"
            assert request["headers"]["x-api-key"] == "test-key-1234"
            assert body["system"] == "Be brief."
            assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
            assert body["messages"][1]["content"][0] == {"type": "tool_use", "id": "c1", "name": "read_file", "input": {"path": "a.md"}}
            assert body["messages"][2]["content"][0]["type"] == "tool_result"
            assert body["tools"][0]["input_schema"]["required"] == ["path"]
        else:
            assert request["url"] == "http://127.0.0.1:11434/api/chat"
            assert body["options"]["num_ctx"] == providers.OLLAMA_NUM_CTX
            assert body["messages"][2]["tool_calls"][0]["function"]["arguments"] == {"path": "a.md"}
            assert body["messages"][3]["tool_name"] == "read_file"


def test_gemini_uses_its_openai_endpoint() -> None:
    fake = FakeModel([[("text", "Hi")]])
    target = Target("gemini", "https://generativelanguage.googleapis.com", "gemini-test", api_key="test-key-5678", kind="cloud")
    collect(target, fake)
    assert fake.requests[0]["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert fake.requests[0]["headers"]["authorization"] == "Bearer test-key-5678"


def test_anthropic_merges_turns_and_starts_with_user() -> None:
    system, wire = providers.anthropic_messages([
        {"role": "system", "content": "S"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "a"},
        {"role": "user", "content": "b"},
    ])
    assert system == "S"
    assert [m["role"] for m in wire] == ["user", "assistant", "user"]
    assert len(wire[2]["content"]) == 2


@pytest.mark.parametrize(
    ("status", "body", "kind", "words"),
    [
        (401, "invalid key", "model", "refused the API key"),
        (404, '{"error":"model not found"}', "model", "has no model named"),
        (400, '{"error":"registry.ollama.ai/library/tiny does not support tools"}', "tools-unsupported", "cannot use tools"),
        (429, "slow down", "model", "rate limiting"),
        (500, "boom", "model", "error (500)"),
    ],
)
def test_errors(status: int, body: str, kind: str, words: str) -> None:
    fake = FakeModel([[("text", "x")]], "ollama")
    fake.fail_with = (status, body)
    with pytest.raises(providers.ModelError) as info:
        collect(TARGETS["ollama"], fake)
    assert info.value.kind == kind and words in info.value.message


def test_unreachable_server() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async def go() -> None:
        async for _ in providers.stream_chat(TARGETS["ollama"], MESSAGES, transport=httpx.MockTransport(down)):
            pass

    with pytest.raises(NetworkFailure):
        asyncio.run(go())


def test_the_guard_applies() -> None:
    fake = FakeModel([[("text", "x")]])
    target = Target("openai", "https://api.example.com/v1", "m", api_key="test-key-0000")

    async def go() -> None:
        async for _ in providers.stream_chat(target, MESSAGES, guard=Guard(NetworkPolicy.LOOPBACK_ONLY, endpoint_enabled=True), transport=fake.transport):
            pass

    with pytest.raises(EgressDenied):
        asyncio.run(go())
    assert fake.requests == []


def test_bad_tool_arguments_are_kept_for_the_loop() -> None:
    assert providers.parse_arguments('{"a": 1}') == {"a": 1}
    assert providers.parse_arguments({"a": 1}) == {"a": 1}
    assert providers.parse_arguments("") == {}
    assert providers.parse_arguments("{not json") == {"_raw": "{not json"}


def test_list_models() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "b:1"}, {"name": "a:2"}]})
        if request.url.path == "/v1/models" and request.url.host == "api.anthropic.com":
            assert request.headers["x-api-key"] == "test-key-1234"
            return httpx.Response(200, json={"data": [{"id": "claude-b"}, {"id": "claude-a"}]})
        if request.url.path == "/v1beta/openai/models":
            return httpx.Response(200, json={"data": [{"id": "models/gemini-x"}]})
        return httpx.Response(500)

    transport = httpx.MockTransport(handler)
    run = lambda t: asyncio.run(providers.list_models(t, transport=transport))  # noqa: E731
    assert run(TARGETS["ollama"]) == ["a:2", "b:1"]
    assert run(TARGETS["anthropic"]) == ["claude-a", "claude-b"]
    assert run(Target("gemini", "https://generativelanguage.googleapis.com", "", api_key="k" * 10)) == ["gemini-x"]
    assert run(TARGETS["openai"]) == []


def test_think_tags_become_reasoning_even_when_split() -> None:
    splitter = providers.ThinkSplitter()
    events = []
    for chunk in ["<thi", "nk>Plan it.", " Check.</th", "ink>\n\nThe answer", " is 4. a<b"]:
        events += splitter.feed(chunk)
    events += splitter.flush()
    reasoning = "".join(e["text"] for e in events if e["type"] == "reasoning")
    text = "".join(e["text"] for e in events if e["type"] == "text")
    assert reasoning == "Plan it. Check."
    assert text == "The answer is 4. a<b"


def test_think_tags_in_a_stream() -> None:
    fake = FakeModel([[("text", "<think>hidden</think>Shown.")]])
    events = collect(TARGETS["openai"], fake)
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Shown."
    assert "".join(e["text"] for e in events if e["type"] == "reasoning") == "hidden"
