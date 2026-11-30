"""How much a model thinks: the choice per model, what each server is sent, and a server that refuses it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from core.database import get_pref, set_pref
from src import chat, reasoning
from tests.fakemodel import FakeModel

QWEN = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "qwen3.8-flash-next"}


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", QWEN)
    db.commit()
    return folder


def run(session_id: str, text: str, fake: FakeModel) -> list[dict]:
    async def go() -> list[dict]:
        return [e async for e in chat.run_turn(session_id, text, transport=fake.transport)]

    return asyncio.run(go())


def test_which_models_take_which_choices() -> None:
    assert reasoning.control("anthropic", "claude-sonnet-5-5") == "levels"
    assert reasoning.control("anthropic", "claude-3-5-sonnet") == ""
    assert reasoning.control("lmstudio", "qwen3.8-flash-next") == "switch"
    assert reasoning.control("openai", "o3-mini") == "levels" and reasoning.control("openai", "gpt-4o") == ""
    assert reasoning.control("ollama", "llama3.3:8b") == ""


def test_each_server_is_sent_the_same_choice_its_own_way() -> None:
    f = reasoning.fields
    assert f("openai", "http://box:8080/v1", "qwen3.8-flash-next", "auto") == {}
    assert f("openai", "http://box:8080/v1", "qwen3.8-flash-next", "off") == {"chat_template_kwargs": {"enable_thinking": False}}
    assert f("openai", "http://box:8080/v1", "qwen3.8-flash-next", "high") == {"chat_template_kwargs": {"enable_thinking": True}}
    assert f("openai", "http://box:8080/v1", "gpt-oss-20b", "low") == {"chat_template_kwargs": {"enable_thinking": True}, "reasoning_effort": "low"}
    assert f("anthropic", "https://api.anthropic.com", "claude-sonnet-5-5", "medium") == {"output_config": {"effort": "medium"}}
    assert f("anthropic", "https://api.anthropic.com", "claude-sonnet-5-5", "off") == {
        "thinking": {"type": "between_tools"}, "output_config": {"effort": "low"}}
    assert f("anthropic", "https://api.anthropic.com", "claude-opus-5-5", "off") == {"output_config": {"effort": "low"}}
    assert f("anthropic", "https://api.anthropic.com", "claude-opus-4-8", "off") == {"thinking": {"type": "disabled"}}
    assert f("ollama", "http://127.0.0.1:11434", "qwen3:14b", "off") == {"think": False}
    assert f("ollama", "http://127.0.0.1:11434", "gpt-oss:20b", "high") == {"think": "high"}
    assert f("openai", "https://api.openai.com/v1", "gpt-5", "off") == {"reasoning_effort": "minimal"}
    assert f("openai", "https://openrouter.ai/api/v1", "deepseek-r1", "off") == {"reasoning": {"enabled": False}}
    assert f("openai", "http://box:8080/v1", "llama3.3", "off") == {}, "a model that cannot be steered is sent nothing"


def test_the_choice_is_kept_per_model_and_sent_with_its_chats(db, vault, client) -> None:
    answer = client.post("/api/chat/reasoning", json={"model": QWEN, "level": "off"})
    assert answer.status_code == 200 and answer.json()["choices"] == {"lmstudio|qwen3.8-flash-next": "off"}
    assert client.post("/api/chat/reasoning", json={"model": QWEN, "level": "loud"}).status_code == 400
    state = client.get("/api/state").json()["reasoning"]
    assert ["qwen3", "switch"] in state["table"] and state["choices"] == {"lmstudio|qwen3.8-flash-next": "off"}
    db.expire_all()
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hello.")]])
    run(session.id, "Hi", fake)
    assert fake.requests[0]["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    chat.set_reasoning(db, QWEN, "auto")
    fake = FakeModel([[("text", "Hello.")]])
    run(session.id, "Again", fake)
    assert "chat_template_kwargs" not in fake.requests[0]["body"], "Auto sends nothing"


def test_a_server_that_refuses_the_setting_is_asked_without_it_and_remembered(db, vault) -> None:
    chat.set_reasoning(db, QWEN, "off")

    class Refuses(FakeModel):
        def handler(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content or b"{}")
            if request.method == "POST" and "chat_template_kwargs" in body:
                self.requests.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
                return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument supplied: chat_template_kwargs"}}')
            return super().handler(request)

    session = chat.create_session(db)
    fake = Refuses([[("text", "Answered without it.")]])
    events = run(session.id, "Hi", fake)
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Answered without it."
    assert [e["text"] for e in events if e["type"] == "notice"] == [
        "qwen3.8-flash-next does not take a reasoning setting, so it thinks as it does by default."]
    db.expire_all()
    assert get_pref(db, "noReasoning") == ["lmstudio|qwen3.8-flash-next"]
    assert chat.reasoning_choice(db, QWEN) is None, "not sent again"
    fake = Refuses([[("text", "Fine.")]])
    events = run(session.id, "Again", fake)
    assert not [e for e in events if e["type"] == "notice"] and len(fake.requests) == 1


def test_a_refusal_for_something_else_is_not_taken_for_the_setting() -> None:
    assert reasoning.rejected(400, "Unrecognized request argument supplied: chat_template_kwargs")
    assert reasoning.rejected(400, "thinking.type: between_tools is not supported for this model")
    assert not reasoning.rejected(400, "This model's maximum context length is 8192 tokens")
    assert not reasoning.rejected(401, "invalid reasoning key")

