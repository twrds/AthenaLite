"""Helpers: work handed to a fresh, small context (src/helpers.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.database import AgentRun, ChatMessage, ChatSession, set_pref
from src import agentrun, agents, chat, chatindex, chattools, contextfit, helpers, providers
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}
TASK = "Read Notes/plan.md and say in one line what it plans"


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Notes").mkdir()
    (folder / "Notes" / "plan.md").write_text("# Plan\nShip the foundation.\n", encoding="utf-8")
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def run(session_id: str, text: str, fake: Any, *, answer: bool | None = None, stop_on=None, **kwargs: Any) -> list[dict]:
    transport = fake.transport if isinstance(fake, FakeModel) else fake

    async def go() -> list[dict]:
        events = []
        async for event in chat.run_turn(session_id, text, transport=transport, **kwargs):
            events.append(event)
            if event["type"] == "confirm" and answer is not None:
                assert chat.answer_confirm(event["id"], answer)
            if stop_on is not None and stop_on(event):
                chat.request_stop(session_id)
        return events

    return asyncio.run(go())


def names(request: dict[str, Any]) -> set[str]:
    return {t["function"]["name"] for t in request["body"].get("tools") or []}


def system_of(request: dict[str, Any]) -> str:
    return request["body"]["messages"][0]["content"]


def helper_sessions(db, parent_id: str) -> list[ChatSession]:
    db.expire_all()
    return list(db.query(ChatSession).filter(ChatSession.parent_id == parent_id))


def script(*helper_turns: list[tuple], answer: str = "The plan is to ship the foundation.", call: dict | None = None) -> FakeModel:
    """The chat calls helper, the helper takes its turns, the chat answers."""
    return FakeModel([[("call", "helper", call or {"task": TASK, "answer": "one line"})], *helper_turns, [("text", answer)]])


READ_AND_SAY = ([("call", "read_file", {"path": "Notes/plan.md"})], [("text", "It plans to ship the foundation.")])


# The tool and what goes with it.


def test_a_chat_is_offered_helper_and_told_when_to_use_it(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hi.")]])
    run(session.id, "Hello", fake)
    assert "helper" in names(fake.requests[0])
    assert helpers.INSTRUCTIONS in system_of(fake.requests[0])


def test_the_helper_runs_in_its_own_small_context_and_answers_the_chat(db, vault) -> None:
    session = chat.create_session(db)
    run(session.id, "Earlier message with a lot of history in it", FakeModel([[("text", "Noted.")]]))
    fake = script(*READ_AND_SAY)
    events = run(session.id, "What does the plan say?", fake)
    assert len(fake.requests) == 4
    chat_first, helper_first, helper_second, chat_last = fake.requests
    sent = helper_first["body"]["messages"]
    # Only its instructions and its task: none of the chat's history and no answer cards.
    assert [m["role"] for m in sent] == ["system", "user"]
    assert sent[1]["content"].startswith(TASK)
    assert "Earlier message" not in json.dumps(sent)
    assert "```ui" not in system_of(helper_first) and "```ui" in system_of(chat_first)
    assert "in this shape: one line." in system_of(helper_first)
    assert len(system_of(helper_first)) < len(system_of(chat_first))
    # The same tools, but no helper inside a helper, and memory only to look up.
    assert "helper" not in names(helper_first) and "read_file" in names(helper_first)
    assert not {"memory_save", "memory_forget"} & names(helper_first)
    assert helper_first["body"]["model"] == chat_first["body"]["model"]
    # The chat reads the helper's answer as the step's result.
    result = chat_last["body"]["messages"][-1]
    assert result["role"] == "tool"
    assert result["content"] == "Helper finished (1 step).\nIt plans to ship the foundation."
    # The steps: the helper, and its own step beneath it.
    steps = [e for e in events if e["type"] == "step"]
    head = [s for s in steps if s.get("tool") == "helper"]
    assert head[0]["status"] == "running" and head[-1]["status"] == "done" and head[-1]["count"] == 1
    assert head[0]["label"] == f"Helper: {TASK}"
    inner = [s for s in steps if s.get("parent")]
    assert inner and all(s["parent"] == head[0]["id"] for s in inner)
    # Its text is not streamed into the chat.
    assert "".join(e["text"] for e in events if e["type"] == "text") == "The plan is to ship the foundation."
    # Saved with the chat, so a reload shows the same.
    turn = chat.transcript(db, session.id)[-1]
    saved = turn["steps"]
    assert saved[0]["tool"] == "helper" and saved[0]["status"] == "done" and saved[0]["count"] == 1
    assert saved[1]["parent"] == saved[0]["id"] and saved[1]["status"] == "done"


def test_the_helper_is_a_hidden_chat_tied_to_its_chat(db, vault) -> None:
    session = chat.create_session(db)
    run(session.id, "What does the plan say?", script(*READ_AND_SAY))
    kids = helper_sessions(db, session.id)
    assert len(kids) == 1 and kids[0].kind == "helper"
    assert json.loads(kids[0].model_json)["model"] == "local-model"
    kid = kids[0].id
    listed = [s["id"] for s in chat.list_sessions(db)]
    assert session.id in listed and kid not in listed
    assert db.query(ChatSession).filter(chatindex.shown(), ChatSession.id == kid).count() == 0
    chat.delete_session(db, session.id)
    db.expire_all()
    assert db.get(ChatSession, kid) is None
    assert db.query(ChatMessage).filter(ChatMessage.session_id == kid).count() == 0


def test_files_it_made_show_in_the_chats_answer(db, vault) -> None:
    session = chat.create_session(db)
    fake = script([("call", "write_file", {"path": "Reports/plan.md", "content": "Ship it."})], [("text", "Wrote the report.")])
    events = run(session.id, "Write the report", fake)
    assert (vault / "Reports" / "plan.md").read_text() == "Ship it."
    assert any(e["type"] == "files" for e in events)
    turn = chat.transcript(db, session.id)[-1]
    assert [f["name"] for f in turn["files"]] == ["plan.md"]
    result = fake.requests[-1]["body"]["messages"][-1]["content"].replace("\\", "/")
    assert result.endswith("Files it made: Vault/Reports/plan.md")


def test_the_files_given_are_in_its_task(db, vault) -> None:
    session = chat.create_session(db)
    fake = script(*READ_AND_SAY, call={"task": "Sum it up", "files": ["Notes/plan.md"]})
    run(session.id, "Sum up the plan", fake)
    assert fake.requests[1]["body"]["messages"][1]["content"] == "Sum it up\n\nFiles to start from: Notes/plan.md"


def test_obsidian_folders_are_not_handed_on(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "helper", {"task": "Read the settings", "files": [".obsidian/app.json"]})], [("text", "Could not.")]])
    events = run(session.id, "Read Obsidian's settings", fake)
    assert len(fake.requests) == 2
    step = [e for e in events if e["type"] == "step"][-1]
    assert step["status"] == "failed" and "Obsidian" in step["label"]


# Rules.


def test_a_helper_cannot_start_a_helper(vault) -> None:
    ctx = chattools.ToolContext(vault=vault, helpers=False)
    assert "helper" not in {t["name"] for t in chattools.definitions(ctx)}
    assert chattools.decide("helper", {"task": "x"}, ctx).action == "deny"
    assert chattools.decide("helper", {"task": "x"}, chattools.ToolContext(vault=vault, helpers=True)).action == "allow"


def test_the_ninth_helper_in_an_answer_is_turned_away(db, vault, monkeypatch) -> None:
    monkeypatch.setattr(helpers, "MAX_PER_ANSWER", 2)
    session = chat.create_session(db)
    # Each round the chat asks for a helper with a new task; each helper answers at once.
    turns: list[list[tuple]] = []
    for n in range(3):
        turns += [[("call", "helper", {"task": f"Part {n}"})], [("text", f"Part {n} done.")]]
    fake = FakeModel([*turns[:5], [("text", "All done.")]])
    run(session.id, "Do three parts", fake)
    assert len(helper_sessions(db, session.id)) == 2
    result = fake.requests[-1]["body"]["messages"][-1]["content"].replace("\\", "/")
    assert result == "This answer has started 2 helpers, the most it may. Do the rest yourself."


def test_a_helper_stops_at_its_most_rounds(db, vault, monkeypatch) -> None:
    monkeypatch.setattr(chat, "HELPER_MAX_ROUNDS", 3)
    for n in range(5):
        (vault / "Notes" / f"step{n}.md").write_text(f"Step {n}", encoding="utf-8")
    session = chat.create_session(db)
    reads = [[("call", "read_file", {"path": f"Notes/step{n}.md"})] for n in range(3)]
    fake = script(*reads, answer="It ran out.")
    events = run(session.id, "Read them all", fake)
    result = fake.requests[-1]["body"]["messages"][-1]["content"].replace("\\", "/")
    assert result.startswith("Helper stopped: stopped after 3 rounds of steps, the most a helper takes.\nWhat it had so far:\n")
    head = [e for e in events if e["type"] == "step" and e.get("tool") == "helper"][-1]
    assert head["status"] == "failed" and head["count"] == 3
    # The chat goes on: its own answer does not fail.
    assert events[-1]["type"] == "done"


def test_a_helper_that_errors_does_not_fail_the_chat(db, vault) -> None:
    session = chat.create_session(db)
    fake = script([("text", "never")], answer="I will do it myself.")
    real = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and len(fake.requests) == 1:
            fake.requests.append({"body": json.loads(request.content)})
            return httpx.Response(500, text="model crashed")
        return real(request)

    fake.handler = handler  # type: ignore[method-assign]
    events = run(session.id, "Try it", httpx.MockTransport(handler))
    result = fake.requests[-1]["body"]["messages"][-1]["content"].replace("\\", "/")
    assert result.startswith("Helper stopped: ") and "What it had so far:\n(nothing yet)" in result
    assert events[-1]["type"] == "done"
    assert not any(e["type"] == "error" for e in events)


# Permissions.


def test_permissions_carry_over_ask_mode_asks_and_the_answer_reaches_the_helper(db, vault) -> None:
    session = chat.create_session(db)
    fake = script([("call", "write_file", {"path": "Notes/new.md", "content": "x"})], [("text", "Saved.")])
    events = run(session.id, "Save a note", fake, mode="ask", answer=True)
    confirms = [e for e in events if e["type"] == "confirm"]
    assert len(confirms) == 1 and confirms[0]["title"].startswith("Save")
    assert (vault / "Notes" / "new.md").read_text() == "x"


def test_no_in_a_helper_skips_its_step(db, vault) -> None:
    session = chat.create_session(db)
    fake = script([("call", "write_file", {"path": "Notes/new.md", "content": "x"})], [("text", "Not saved.")])
    events = run(session.id, "Save a note", fake, mode="ask", answer=False)
    assert not (vault / "Notes" / "new.md").exists()
    skipped = [e for e in events if e["type"] == "step" and e["status"] == "skipped"]
    assert skipped and skipped[0]["parent"]


def test_web_off_stays_off(db, vault) -> None:
    session = chat.create_session(db)
    fake = script(*READ_AND_SAY)
    run(session.id, "What does the plan say?", fake, web=False)
    assert "web_search" not in names(fake.requests[1])


def test_stop_in_the_chat_stops_the_helper(db, vault) -> None:
    session = chat.create_session(db)
    fake = script([("call", "read_file", {"path": "Notes/plan.md"})], [("text", "Going on.")])
    events = run(session.id, "Read", fake, stop_on=lambda e: e["type"] == "step" and e.get("parent") and e["status"] == "done")
    # The chat stopped, the helper with it: no request after the helper's first.
    assert len(fake.requests) == 2
    head = [e for e in events if e["type"] == "step" and e.get("tool") == "helper"][-1]
    assert head["status"] == "failed"
    assert not chat.is_running(session.id) and not chat._CHILDREN
    assert chat.transcript(db, session.id)[-1].get("stopped") is True


# Agents.


def test_agent_runs_get_helpers_within_their_abilities(db, vault) -> None:
    agent = agents.create(db, {"name": "Reporter", "abilities": {"vault_read": True}})
    fake = script([("call", "write_file", {"path": "Notes/x.md", "content": "x"})], [("text", "Could not write.")])
    run_ = agentrun.start(db, agent.id, "Write a note", transport=fake.transport)
    assert agentrun.wait(run_.id, 20)
    db.expire_all()
    assert db.get(AgentRun, run_.id).status == "done"
    assert "helper" in names(fake.requests[0])
    # The helper has the agent's tools, no more: it may read the Vault but not write.
    assert "write_file" not in names(fake.requests[1])
    assert not (vault / "Notes" / "x.md").exists()


def test_an_ok_inside_an_agents_helper_moves_the_run_to_needs_you(db, vault, env) -> None:
    import time

    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    agent = agents.create(db, {"name": "Saver", "abilities": {"vault_write": True}})
    fake = script([("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Saved.")])
    run_ = agentrun.start(db, agent.id, "Save it outside", transport=fake.transport)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        db.expire_all()
        if db.get(AgentRun, run_.id).status == "needs_you":
            break
        time.sleep(0.02)
    assert db.get(AgentRun, run_.id).status == "needs_you"
    agentrun.answer(db, run_.id, True)
    assert agentrun.wait(run_.id, 10)
    db.expire_all()
    assert db.get(AgentRun, run_.id).status == "done"
    assert (outside / "x.md").read_text() == "x"


# The server's slots.


class SlotServer(FakeModel):
    def __init__(self, script_: list[list[tuple]], slots: int) -> None:
        super().__init__(script_)
        self.slots = slots

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/props"):
            self.lookups.append(request.url.path)
            return httpx.Response(200, json={"total_slots": self.slots, "n_ctx": 32768})
        return super().handler(request)


def test_a_server_with_several_slots_keeps_the_chat_and_the_helper_apart(db, vault) -> None:
    set_pref(db, "model", {**LOCAL, "provider": "llamacpp", "label": "llama.cpp", "baseUrl": "http://127.0.0.1:8080/v1"})
    db.commit()
    session = chat.create_session(db)
    fake = SlotServer([[("call", "helper", {"task": TASK})], *READ_AND_SAY, [("text", "Done.")]], slots=2)
    run(session.id, "What does the plan say?", fake)
    slots = [r["body"].get("id_slot") for r in fake.requests]
    # The chat's first request went before anyone knew; then the helper in slot 1 and the chat in slot 0.
    assert slots == [None, 1, 1, 0]


def test_one_slot_sends_no_slot(db, vault) -> None:
    session = chat.create_session(db)
    fake = SlotServer([[("call", "helper", {"task": TASK})], *READ_AND_SAY, [("text", "Done.")]], slots=1)
    run(session.id, "What does the plan say?", fake)
    assert all("id_slot" not in r["body"] for r in fake.requests)


def test_slot_count_asks_props_once_and_only_on_a_models_own_server() -> None:
    fake = SlotServer([[("text", "x")]], slots=3)
    target = providers.Target(provider="llamacpp", base_url="http://127.0.0.1:8080/v1", model="m")
    assert asyncio.run(providers.slot_count(target, transport=fake.transport)) == 3
    assert asyncio.run(providers.slot_count(target, transport=fake.transport)) == 3
    assert fake.lookups == ["/props"]
    cloud = providers.Target(provider="openai", base_url="https://api.openai.example/v1", model="m", kind="cloud")
    assert asyncio.run(providers.slot_count(cloud, transport=fake.transport)) == 1
    contextfit.reset()
    assert providers._slots == {}


# What comes back.


def test_the_result_says_what_happened() -> None:
    files = [{"display": "Vault/Research/apps.xlsx"}]
    assert helpers.result_text(ok=True, steps=9, answer="A table.", files=files) == \
        "Helper finished (9 steps).\nA table.\nFiles it made: Vault/Research/apps.xlsx"
    assert helpers.result_text(ok=False, steps=2, answer="", files=[], reason="the person stopped it.") == \
        "Helper stopped: the person stopped it.\nWhat it had so far:\n(nothing yet)"


def test_a_long_answer_is_shown_by_reference(db, vault) -> None:
    session = chat.create_session(db)
    long = "word " * 4000
    fake = script([("text", long)])
    run(session.id, "Write a lot", fake)
    result = fake.requests[-1]["body"]["messages"][-1]["content"].replace("\\", "/")
    assert "read it with result_read" in result and len(result) < len(long)


def test_the_step_line_mentions_helpers_only_where_they_are() -> None:
    room = contextfit.Room(32_768, True)
    assert "hand work that reads a lot to a helper" in chat.step_line(room, 4000, helpers=True)
    assert "helper" not in chat.step_line(room, 4000, helpers=False)


def test_labels_are_short() -> None:
    assert helpers.label_of("Compare five note apps on price") == "Helper: Compare five note apps on price"
    label = helpers.label_of("word " * 40)
    assert len(label) <= len("Helper: ") + helpers.LABEL_LIMIT + 3 and label.endswith("...")


def test_the_stand_in_model_hands_work_to_a_helper() -> None:
    from tests import fake_model_server

    tools = [{"function": {"name": "helper"}}, {"function": {"name": "list_files"}}]
    asked = fake_model_server.plan([{"role": "user", "content": "Try a helper"}], tools)
    assert asked[-1][0] == "call" and asked[-1][1] == "helper"
    inside = fake_model_server.plan([{"role": "user", "content": asked[-1][2]["task"]}], tools[1:])
    assert inside == [("call", "list_files", {})]
