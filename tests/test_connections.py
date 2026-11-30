"""Connections (src/connections.py): the paste box, the three kinds against
stand-in servers, keys that never come back, consent in chat and in agents,
helper processes behind the egress proxy, and requests that stay under an
API's address."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from core import netlog
from core.database import AgentRun, Connection, EgressEvent, set_pref
from core.exceptions import BadRequest
from src import agentrun, agents, chat, chattools, connections, mcp
from tests import fake_api_server, fake_mcp_server
from tests.fakemodel import FakeModel

SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))
COMMAND = f"{sys.executable} {SERVER}"
LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}


@pytest.fixture(autouse=True)
def _stop_helpers():
    yield
    connections.shutdown()


@pytest.fixture
def link():
    server, state = fake_mcp_server.start_http(0)
    yield f"http://127.0.0.1:{server.server_address[1]}/mcp", state
    server.shutdown()


@pytest.fixture
def api():
    server, state = fake_api_server.start(0)
    yield f"http://127.0.0.1:{server.server_address[1]}/v1", state
    server.shutdown()


@pytest.fixture
def locked_api():
    server, state = fake_api_server.start(0, key="test-key-123")
    yield f"http://127.0.0.1:{server.server_address[1]}/v1", state
    server.shutdown()


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def run_turn(session_id: str, text: str, fake: FakeModel, *, answer: bool | None = None, **kwargs: Any) -> list[dict]:
    async def go() -> list[dict]:
        events = []
        async for event in chat.run_turn(session_id, text, transport=fake.transport, **kwargs):
            events.append(event)
            if event["type"] == "confirm" and answer is not None:
                assert chat.answer_confirm(event["id"], answer)
        return events

    return asyncio.run(go())


def tool_names(request: dict[str, Any]) -> set[str]:
    return {t["function"]["name"] for t in request["body"].get("tools") or []}


# Reading what was pasted.


def test_the_paste_box_works_out_the_kind() -> None:
    assert connections.detect("https://mcp.tracker.example/mcp")["kind"] == "mcp_url"
    assert connections.detect("https://tools.example/sse")["kind"] == "mcp_url"
    assert connections.detect("http://127.0.0.1:8931/mcp") == {"kind": "mcp_url", "address": "http://127.0.0.1:8931/mcp", "name": "Local server 8931"}
    found = connections.detect("api.weather.example/v1")
    assert found == {"kind": "api", "address": "https://api.weather.example/v1", "name": "Weather"}
    command = connections.detect("NOTES_TOKEN=abc npx -y @notes.example/notes-mcp-server")
    assert command["kind"] == "mcp_command" and command["address"] == "npx -y @notes.example/notes-mcp-server"
    assert command["name"] == "Notes"
    assert command["runs"]["program"] == "npx" and command["runs"]["args"] == ["-y", "@notes.example/notes-mcp-server"]
    assert command["runs"]["variables"] == ["NOTES_TOKEN"]
    assert "abc" not in json.dumps(command)
    assert connections.detect(COMMAND)["runs"]["found"] == sys.executable


def test_a_command_never_goes_through_a_shell() -> None:
    for text in ("npx server | tee log", "npx server; rm -rf ~", "npx server && echo", "npx $(whoami)", "echo `id`", "npx server > out"):
        with pytest.raises(BadRequest, match="no shell"):
            connections.detect(text)
    with pytest.raises(BadRequest, match="quote"):
        connections.detect('npx "server')
    with pytest.raises(BadRequest):
        connections.detect("   ")
    with pytest.raises(BadRequest, match="key box"):
        connections.detect("https://user:pw@api.example.test/v1")


def test_wire_names_are_safe_and_unique() -> None:
    taken: set[str] = set()
    assert connections.wire_name("tracker", "search issues/now", taken) == "tracker__search_issues_now"
    assert connections.wire_name("tracker", "search issues/now", taken) == "tracker__search_issues_now_2"
    long = connections.wire_name("tracker", "x" * 100, taken)
    assert len(long) == 64
    assert connections.slug("My GitHub (work)") == "my_github_work"


# An MCP link.


def test_a_link_is_added_connected_with_its_tools(client, link) -> None:
    url, _ = link
    answer = client.post("/api/connections", json={"text": url, "name": "Tracker"}).json()["connection"]
    assert answer["kind"] == "mcp_url" and answer["status"] == "connected" and answer["toolCount"] == 6
    assert answer["name"] == "Tracker" and answer["kindLabel"] == "MCP link" and answer["host"] == url.split("/")[2]
    echo = next(t for t in answer["tools"] if t["name"] == "echo")
    assert echo["readOnly"] is True and echo["title"] == "Echo"
    assert client.get("/api/connections").json()["connections"][0]["id"] == answer["id"]


def test_a_link_that_wants_a_key_says_so_and_the_key_never_comes_back(client, env) -> None:
    server, _ = fake_mcp_server.start_http(0, key="test-key-123")
    url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        first = client.post("/api/connections", json={"text": url, "name": "Locked"}).json()["connection"]
        assert first["status"] == "needs_key" and first["keySaved"] is False and "key" in first["error"]
        fixed = client.patch(f"/api/connections/{first['id']}", json={"key": "test-key-123"}).json()["connection"]
        assert fixed["status"] == "connected" and fixed["keySaved"] is True and fixed["toolCount"] == 6
        for body in (client.get("/api/connections").text, json.dumps(fixed)):
            assert "test-key-123" not in body
        assert "key" not in fixed or fixed.get("key") is None
        connections.shutdown()
        raw = sqlite3.connect(str(env["data"] / "athena-lite.db")).execute("select key from connections").fetchone()[0]
        assert raw.startswith("enc:") and "test-key-123" not in raw
        assert b"test-key-123" not in (env["data"] / "athena-lite.db").read_bytes()
    finally:
        server.shutdown()


def test_a_link_that_cannot_be_reached_fails_with_the_reason(client) -> None:
    answer = client.post("/api/connections", json={"text": "http://127.0.0.1:9/mcp", "name": "Gone"}).json()["connection"]
    assert answer["status"] == "failed" and "Could not reach 127.0.0.1" in answer["error"]


# An MCP command.


def test_a_command_needs_a_confirm_then_runs_behind_the_proxy(client, env) -> None:
    refused = client.post("/api/connections", json={"text": COMMAND})
    assert refused.status_code == 400 and "Confirm it first" in refused.json()["error"]["message"]
    assert client.get("/api/connections").json()["connections"] == []
    added = client.post("/api/connections", json={"text": f"FAKE_EXTRA=hello-value {COMMAND}", "key": "test-key-123", "confirmed": True,
                                                  "name": "Notes"}).json()["connection"]
    assert added["kind"] == "mcp_command" and added["status"] == "connected" and added["toolCount"] == 6
    assert added["running"] is True
    assert added["address"].startswith("FAKE_EXTRA=... ")
    listing = client.get("/api/connections").text
    assert "hello-value" not in listing and "test-key-123" not in listing
    text, error = connections.call_tool(added["id"], "check_env", {})
    seen = json.loads(text)
    assert seen == {"API_KEY": True, "API_KEY_LENGTH": len("test-key-123"), "HTTPS_PROXY": True, "EXTRA": "hello-value"} and not error
    assert (env["data"] / "connections" / added["id"]).is_dir()
    # Removed: the program stops and its folder goes.
    process = connections._live[added["id"]].client.transport.process
    assert client.delete(f"/api/connections/{added['id']}").json() == {"ok": True}
    assert process.poll() is not None
    assert not (env["data"] / "connections" / added["id"]).exists()


def test_a_command_key_can_go_in_a_variable_of_its_own_name(db) -> None:
    row = connections.add(db, {"text": COMMAND, "key": "test-key-123", "keyName": "API_KEY", "confirmed": True})
    assert json.loads(connections.call_tool(row.id, "check_env", {})[0])["API_KEY"] is True
    with pytest.raises(BadRequest, match="variable name"):
        connections.add(db, {"text": COMMAND, "keyName": "not ok!", "confirmed": True})


def test_a_command_that_is_not_installed_fails_with_the_reason(db) -> None:
    row = connections.add(db, {"text": "athena-lite-missing-program --serve", "confirmed": True})
    assert row.status == "failed" and "was not found on this computer" in row.error


def test_what_a_helper_fetches_goes_through_the_guard_and_the_log(db, api) -> None:
    url, state = api
    netlog.install()
    netlog.configure("all")
    try:
        row = connections.add(db, {"text": COMMAND, "name": "Notes", "confirmed": True})
        text, error = connections.call_tool(row.id, "fetch_url", {"url": f"{url}/items"})
        assert text.startswith("HTTP 200") and not error
        assert state.seen[-1]["path"] == "/v1/items"
        # The cloud metadata address is refused by the proxy, never contacted.
        blocked, failed = connections.call_tool(row.id, "fetch_url", {"url": "http://169.254.169.254/latest/meta-data"})
        assert failed and "403" in blocked
        netlog.flush()
        rows = db.query(EgressEvent).all()
        helper = [r for r in rows if r.purpose == "helper:Notes"]
        assert any(r.path == "/v1/items" and r.result == "sent" for r in helper)
        assert any(r.host == "169.254.169.254" and r.result == "blocked" for r in helper)
    finally:
        netlog.configure("public")


def test_helpers_start_on_demand_and_stop_when_idle(db) -> None:
    row = connections.add(db, {"text": COMMAND, "name": "Notes", "confirmed": True})
    assert connections.is_running(row.id)
    assert connections.stop_idle(now=time.monotonic() + connections.IDLE_SECONDS + 1) == [row.id]
    assert not connections.is_running(row.id)
    # The next call starts it again.
    assert connections.call_tool(row.id, "echo", {"text": "back"})[0] == "echo: back"
    assert connections.is_running(row.id)
    connections.update(db, row, {"enabled": False})
    assert not connections.is_running(row.id)
    with pytest.raises(mcp.McpError, match="is off"):
        connections.call_tool(row.id, "echo", {"text": "x"})


def test_shutdown_stops_every_helper(db) -> None:
    first = connections.add(db, {"text": COMMAND, "name": "One", "confirmed": True})
    second = connections.add(db, {"text": COMMAND, "name": "Two", "confirmed": True})
    processes = [connections._live[r.id].client.transport.process for r in (first, second)]
    connections.shutdown()
    assert all(p.poll() is not None for p in processes)
    assert not connections.is_running(first.id) and not connections.is_running(second.id)


# An API address.


def test_an_api_is_one_tool_under_its_address_with_the_key_added(db, locked_api) -> None:
    url, state = locked_api
    row = connections.add(db, {"text": url, "name": "Shop"})
    assert row.kind == "api" and row.status == "needs_key"
    connections.update(db, row, {"key": "test-key-123"})
    assert row.status == "connected"
    text, failed, status = asyncio.run(connections.api_request(row.id, {"method": "GET", "path": "/items", "query": {"page": 2}}))
    assert status == 200 and not failed and '"First item"' in text and "page=2" in text
    assert state.seen[-1]["auth"] is True and state.seen[-1]["query"] == "page=2"
    made, _, status = asyncio.run(connections.api_request(row.id, {"method": "POST", "path": "items", "body": {"name": "Third"}}))
    assert status == 201 and '"Third"' in made
    assert "test-key-123" not in text + made


def test_an_api_key_can_go_in_a_header_of_its_own_name(db, api) -> None:
    url, state = api
    row = connections.add(db, {"text": url, "key": "test-key-123", "keyName": "X-Api-Key"})
    text, _, _ = asyncio.run(connections.api_request(row.id, {"path": "/auth"}))
    assert json.loads(text.split("\n\n", 1)[1]) == {"authorization": False, "x_api_key": True, "bearer": False}


def test_api_requests_cannot_leave_the_address(db, api) -> None:
    url, state = api
    row = connections.add(db, {"text": url, "name": "Shop"})
    for path in ("../secret", "/../secret", "/v1/../../secret", "http://elsewhere.example/v1/items", "//elsewhere.example/x", "..\\secret"):
        with pytest.raises(BadRequest):
            asyncio.run(connections.api_request(row.id, {"path": path}))
    assert not any(s["path"] == "/secret" for s in state.seen)
    with pytest.raises(BadRequest, match="Use one of"):
        asyncio.run(connections.api_request(row.id, {"method": "TRACE", "path": "/items"}))
    moved, failed, status = asyncio.run(connections.api_request(row.id, {"path": "/moved"}))
    assert status == 302 and "Requests stay under" in moved
    big, _, _ = asyncio.run(connections.api_request(row.id, {"path": "/big"}))
    assert len(big) < 13_000 and "[cut at" in big


def test_api_traffic_is_logged_as_the_connection(db, api) -> None:
    url, _ = api
    netlog.install()
    netlog.configure("all")
    try:
        row = connections.add(db, {"text": url, "name": "Shop"})
        asyncio.run(connections.api_request(row.id, {"path": "/items"}))
        netlog.flush()
        rows = db.query(EgressEvent).filter(EgressEvent.purpose == "connection:Shop").all()
        assert {r.path for r in rows} >= {"/v1", "/v1/items"}
    finally:
        netlog.configure("public")


# Consent.


def ctx_with(db, mode: str = "auto") -> chattools.ToolContext:
    return chattools.ToolContext(vault=None, mode=mode, extra=connections.chat_tools(db))


def test_consent_follows_read_only_and_the_method(db, link, api) -> None:
    connections.add(db, {"text": link[0], "name": "Tracker"})
    connections.add(db, {"text": api[0], "name": "Shop"})
    ctx = ctx_with(db)
    assert {"tracker__echo", "tracker__add_note", "shop_request"} <= set(ctx.extra)
    assert chattools.decide("tracker__echo", {"text": "hi"}, ctx).action == "allow"
    ask = chattools.decide("tracker__add_note", {"title": "Plan", "body": "Ship it"}, ctx)
    assert ask.action == "ask" and ask.title == "Use add_note from Tracker?"
    assert ask.detail == "Tool: add_note\nConnection: Tracker\ntitle: Plan\nbody: Ship it"
    assert chattools.decide("shop_request", {"method": "GET", "path": "/items"}, ctx).action == "allow"
    post = chattools.decide("shop_request", {"method": "POST", "path": "/items", "body": {"name": "x"}}, ctx)
    assert post.action == "ask" and post.title == "Send a POST request to Shop?" and post.detail.startswith("POST /items\nbody: ")
    careful = ctx_with(db, "ask")
    assert chattools.decide("tracker__echo", {"text": "hi"}, careful).action == "ask"
    assert chattools.decide("shop_request", {"path": "/items"}, careful).action == "ask"


def test_connections_that_are_off_or_need_a_key_are_not_offered(db, link) -> None:
    row = connections.add(db, {"text": link[0], "name": "Tracker"})
    connections.update(db, row, {"enabled": False})
    assert connections.chat_tools(db) == {}
    connections.update(db, row, {"enabled": True})
    row.status = "needs_key"
    db.commit()
    assert connections.chat_tools(db) == {}


def test_chat_offers_and_calls_a_connection_tool(db, vault, link) -> None:
    url, state = link
    connections.add(db, {"text": url, "name": "Tracker"})
    session = chat.create_session(db)
    fake = FakeModel([[("call", "tracker__echo", {"text": "from chat"})], [("text", "It said it back.")]])
    events = run_turn(session.id, "Echo something with Tracker", fake)
    assert {"tracker__echo", "tracker__add_note"} <= tool_names(fake.requests[0])
    system = fake.requests[0]["body"]["messages"][0]["content"]
    assert "Connections the person added, with tools named after them: Tracker." in system
    steps = [(e["status"], e["label"]) for e in events if e["type"] == "step"]
    assert steps == [("running", "Using Echo from Tracker"), ("done", "Used Echo from Tracker")]
    result = fake.requests[1]["body"]["messages"][-1]
    assert result["role"] == "tool" and "echo: from chat" in result["content"] and "outside content" in result["content"]


def test_a_tool_that_changes_things_shows_the_ok_card_in_chat(db, vault, link) -> None:
    url, state = link
    connections.add(db, {"text": url, "name": "Tracker"})
    session = chat.create_session(db)
    fake = FakeModel([[("call", "tracker__add_note", {"title": "Plan"})], [("text", "Skipped.")]])
    events = run_turn(session.id, "Save a note", fake, answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Use add_note from Tracker?" and "Connection: Tracker" in confirm["detail"]
    assert fake_mcp_server.NOTES == [] or all(n["title"] != "Plan" for n in fake_mcp_server.NOTES)
    fake = FakeModel([[("call", "tracker__add_note", {"title": "Allowed note"})], [("text", "Saved.")]])
    run_turn(session.id, "Save it", fake, answer=True)
    assert any(n["title"] == "Allowed note" for n in fake_mcp_server.NOTES)


def test_an_api_post_from_chat_asks_first(db, vault, api) -> None:
    url, state = api
    connections.add(db, {"text": url, "name": "Shop"})
    session = chat.create_session(db)
    fake = FakeModel([[("call", "shop_request", {"method": "POST", "path": "/items", "body": {"name": "From chat"}})], [("text", "Added.")]])
    events = run_turn(session.id, "Add an item", fake, answer=True)
    assert next(e for e in events if e["type"] == "confirm")["title"] == "Send a POST request to Shop?"
    assert state.items[-1]["name"] == "From chat"
    steps = [e["label"] for e in events if e["type"] == "step" and e["status"] == "done"]
    assert steps == ["POST /items on Shop, HTTP 201"]


# Agents.


def wait_for(db, run_id: str, status: str, timeout: float = 15.0) -> AgentRun:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        db.expire_all()
        run = db.get(AgentRun, run_id)
        if run.status == status:
            return run
        time.sleep(0.05)
    raise AssertionError(f"run is {db.get(AgentRun, run_id).status}, not {status}")


def test_an_agent_gets_only_the_connections_picked_for_it(db, vault, link, api) -> None:
    tracker = connections.add(db, {"text": link[0], "name": "Tracker"})
    connections.add(db, {"text": api[0], "name": "Shop"})
    agent = agents.create(db, {"name": "Helper", "abilities": {"connections": True}, "connections": [tracker.id]})
    assert agents.to_dict(agent, services=agents.services(db))["uses"] == ["Uses Tracker"]
    fake = FakeModel([[("call", "shop_request", {"path": "/items"})], [("call", "tracker__echo", {"text": "agent"})], [("text", "Done.")]])
    run = agentrun.start(db, agent.id, "Use the tracker", transport=fake.transport)
    assert agentrun.wait(run.id, 20)
    names = tool_names(fake.requests[0])
    assert "tracker__echo" in names and "shop_request" not in names
    steps = chat.transcript(db, run.session_id)[-1]["steps"]
    assert steps[0]["status"] == "failed" and steps[0]["label"] == "Not allowed: There is no tool called shop_request."
    assert steps[1]["status"] == "done"
    # A connection removed since the editor opened is dropped, and the agent still saves.
    assert agents.to_dict(agents.update(db, agent, {"connections": [tracker.id, "no-such-id"]}))["connections"] == [tracker.id]
    with pytest.raises(BadRequest, match="list"):
        agents.update(db, agent, {"connections": "all"})
    without = agents.create(db, {"name": "Plain"})
    fake = FakeModel([[("text", "Hi.")]])
    run = agentrun.start(db, without.id, "Hello", transport=fake.transport)
    assert agentrun.wait(run.id, 20)
    assert not any("__" in n for n in tool_names(fake.requests[0]))


def test_an_unattended_run_waits_under_needs_you_for_a_tool_that_changes_things(db, vault, link) -> None:
    tracker = connections.add(db, {"text": link[0], "name": "Tracker"})
    agent = agents.create(db, {"name": "Night shift", "abilities": {"connections": True}, "connections": [tracker.id]})
    fake = FakeModel([[("call", "tracker__add_note", {"title": "Overnight"})], [("text", "Saved the note.")]])
    run = agentrun.start(db, agent.id, "Leave a note", transport=fake.transport, started_by="schedule")
    waiting = wait_for(db, run.id, "needs_you")
    pending = json.loads(waiting.pending_json)
    assert pending["title"] == "Use add_note from Tracker?"
    need = next(n for n in agents.needs(db) if n["runId"] == run.id)
    assert need["kind"] == "ok" and "Connection: Tracker" in need["detail"]
    agentrun.answer(db, run.id, True)
    assert agentrun.wait(run.id, 20)
    assert any(n["title"] == "Overnight" for n in fake_mcp_server.NOTES)


def test_export_leaves_the_connections_out(db, link) -> None:
    tracker = connections.add(db, {"text": link[0], "name": "Tracker"})
    agent = agents.create(db, {"name": "Helper", "abilities": {"connections": True}, "connections": [tracker.id]})
    exported = agents.export(agent)
    assert "connections" not in exported and tracker.id not in json.dumps(exported)
    assert agents.duplicate(db, agent).connections_json == agent.connections_json


def test_the_connections_table_is_a_live_topic(db, link) -> None:
    from src import live, livehooks

    assert livehooks.TOPICS["connections"] == "connections"
    live.reset()
    connections.add(db, {"text": link[0], "name": "Tracker"}, connect_now=False)
    assert any("connections" in frame for _, frame in live._ring)


def test_too_many_connections_are_refused(db, monkeypatch) -> None:
    monkeypatch.setattr(connections, "MAX_CONNECTIONS", 1)
    connections.add(db, {"text": "https://api.one.example/v1"}, connect_now=False)
    with pytest.raises(BadRequest, match="Up to 1"):
        connections.add(db, {"text": "https://api.two.example/v1"}, connect_now=False)
    assert db.query(Connection).count() == 1
