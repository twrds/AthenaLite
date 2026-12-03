"""Claude Desktop: the MCP endpoint (`/mcp`), its key and off switch, the
pinned tool list, every tool, what Claude can never read, proposals under
Needs you and approving them, the request log, and the `.mcpb` builder."""

from __future__ import annotations

import hmac
import io
import json
import os
import re
import zipfile
from pathlib import Path

import httpx
import pytest

from core import config
from core.database import (
    Agent,
    AgentRun,
    CalendarEvent,
    CalendarSource,
    ChatMessage,
    ChatSession,
    ClaudeProposal,
    ClaudeRequest,
    Connection,
    EgressEvent,
    Endpoint,
    MailAccount,
    MailMessage,
    Schedule,
    Workflow,
    WorkflowRun,
    now_ms,
    set_pref,
    set_secret,
)
from core.exceptions import BadRequest
from src import agentrun, agents, apppage, apps, claudeext, claudeserver, proposals, scheduler, workflows

#: The tools Claude Desktop gets: exactly these, in this order. Changing the
#: list is a decision (docs/PLAN.md, Decision 13), not a refactor.
PINNED = [
    "list_agents", "read_agent", "create_agent", "edit_agent",
    "list_workflows", "read_workflow", "create_workflow", "edit_workflow", "export_workflow", "check_workflow_import",
    "list_schedules", "read_schedule", "create_schedule", "edit_schedule",
    "list_apps", "read_app", "create_app", "edit_app",
]
#: And while running is on (the default), these after them.
PINNED_RUNS = ["run_agent", "run_workflow", "list_runs", "read_run", "stop_run"]

PAGE = """<main class="app"><header class="app-head"><div><h1>Reading list</h1></div></header><div class="list" id="list"></div></main>
<script>athena.onData(function () { var list = document.getElementById("list"); list.replaceChildren(); });</script>"""


class Via(httpx.BaseTransport):
    """src/mcp.py's HTTP transport, sent through the app's test client."""

    def __init__(self, client) -> None:
        self.client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r = self.client.request(request.method, str(request.url), content=request.read(),
                                headers={k: v for k, v in request.headers.items() if k.lower() != "content-length"})
        return httpx.Response(r.status_code, headers={k: v for k, v in r.headers.items() if k.lower() not in ("content-length", "content-encoding")},
                              content=r.content)


@pytest.fixture
def key(client) -> str:
    """The connector on, as Install leaves it, with running turned off: every
    change waits under Needs you (the tests of running use `full`)."""
    assert client.patch("/api/claude", json={"enabled": True, "runs": False}).status_code == 200
    return claudeserver.read_key()


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    db.commit()
    return folder.resolve()


def rpc(client, method: str, params: dict | None = None, *, token: str | None, msg_id: int | None = 1, headers: dict | None = None):
    body: dict = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        body["id"] = msg_id
    if params is not None:
        body["params"] = params
    sent = {**({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
    return client.post("/mcp", json=body, headers=sent)


def call(client, token: str, name: str, args: dict | None = None):
    """(parsed answer or text, is it an error)."""
    r = rpc(client, "tools/call", {"name": name, "arguments": args or {}}, token=token)
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    text = result["content"][0]["text"]
    try:
        value = json.loads(text)
    except ValueError:
        value = text
    return value, result["isError"]


def ok(client, token: str, name: str, args: dict | None = None):
    value, error = call(client, token, name, args)
    assert not error, value
    return value


def fail(client, token: str, name: str, args: dict | None = None) -> str:
    value, error = call(client, token, name, args)
    assert error, value
    return value


def person_agent(db, name: str = "Weekly summary", **extra) -> Agent:
    return agents.create(db, {"name": name, "description": "Sums up the week.", "instructions": "Read the notes.", **extra})


# The door.


def test_the_tool_list_is_fixed(client, key) -> None:
    assert [t["name"] for t in claudeserver.tools()] == PINNED
    assert list(claudeserver.TOOL_NAMES) == PINNED
    assert list(claudeserver.HANDLERS) == PINNED + PINNED_RUNS
    assert list(claudeserver.RUN_TOOLS) == PINNED_RUNS
    listed = rpc(client, "tools/list", {}, token=key).json()["result"]["tools"]
    assert [t["name"] for t in listed] == PINNED
    for tool in listed:
        assert tool["inputSchema"]["type"] == "object" and tool["inputSchema"]["additionalProperties"] is False
        # export_workflow and check_workflow_import read too. export_workflow is the one tool that gives Vault content:
        # the scripts a workflow's Python steps name, as Settings, Claude Desktop says.
        reads = tool["name"].startswith(("list_", "read_")) or tool["name"] in ("export_workflow", "check_workflow_import")
        assert tool["annotations"]["readOnlyHint"] is reads and tool["annotations"]["destructiveHint"] is False
        assert "enabled" not in json.dumps(tool["inputSchema"])
    # Nothing that could reach what Claude must never see, and nothing that runs.
    words = re.compile(r"mail|calendar|chat|file|vault|record|connection|skill|key|secret|setting|pref|run|trace|result|delete|start")
    assert not [t["name"] for t in listed if words.search(t["name"])]


def test_everything_is_refused_while_it_is_off(client) -> None:
    token = claudeserver.ensure_key()
    for method in ("initialize", "tools/list", "tools/call"):
        r = rpc(client, method, {"name": "list_agents", "arguments": {}}, token=token)
        assert r.status_code == 403
        assert r.json()["error"]["message"] == claudeserver.OFF_MESSAGE
        assert r.headers[claudeserver.MARK_HEADER] == "mcp"
    # On, then off again from Settings.
    client.patch("/api/claude", json={"enabled": True})
    assert rpc(client, "tools/list", {}, token=token).status_code == 200
    assert client.patch("/api/claude", json={"enabled": False}).json()["enabled"] is False
    assert rpc(client, "tools/list", {}, token=token).status_code == 403


def test_the_key_is_needed_and_compared_in_constant_time(client, key, monkeypatch) -> None:
    seen = []
    real = hmac.compare_digest
    monkeypatch.setattr(claudeserver.hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b))
    r = rpc(client, "tools/list", {}, token=None)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert rpc(client, "tools/list", {}, token="not-the-key").status_code == 401
    assert rpc(client, "tools/list", {}, token=key + "x").status_code == 401
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Authorization": key}).status_code == 401
    assert rpc(client, "tools/list", {}, token=key).status_code == 200
    assert seen, "the key must be compared with hmac.compare_digest"
    # The key lives in the data folder, readable by this user only.
    path = claudeserver.key_path()
    assert path.read_text(encoding="utf-8").strip() == key and len(key) >= 40
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0


def test_reset_key_stops_the_old_one(client, key) -> None:
    client.post("/api/claude/build")
    assert claudeext.bundle_path().is_file()
    status = client.post("/api/claude/reset-key").json()
    assert status["key"]["set"] is True and status["extension"]["built"] is False
    assert not claudeext.folder().exists()
    assert rpc(client, "tools/list", {}, token=key).status_code == 401
    assert rpc(client, "tools/list", {}, token=claudeserver.read_key()).status_code == 200
    assert claudeserver.read_key() != key


def test_protocol_basics(client, key) -> None:
    r = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}, token=key)
    result = r.json()["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["serverInfo"]["name"] == "project-athena"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert "Needs you" in result["instructions"] and "athena.onData" in result["instructions"]
    assert rpc(client, "initialize", {"protocolVersion": "1999-01-01"}, token=key).json()["result"]["protocolVersion"] == "2025-06-18"
    note = rpc(client, "notifications/initialized", None, token=key, msg_id=None)
    assert note.status_code == 202 and note.content == b""
    assert rpc(client, "ping", {}, token=key).json() == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert rpc(client, "resources/list", {}, token=key).json()["error"]["code"] == -32601
    assert rpc(client, "tools/call", {"name": "run_agent", "arguments": {}}, token=key).json()["error"]["code"] == -32602
    bad = client.post("/mcp", content=b"{not json", headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
    batch = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 7, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/x"}],
                        headers={"Authorization": f"Bearer {key}"})
    assert batch.json() == [{"jsonrpc": "2.0", "id": 7, "result": {}}]
    assert client.get("/mcp").status_code == 405
    # Another web page cannot post to it, key or not.
    foreign = rpc(client, "tools/list", {}, token=key, headers={"Origin": "https://pages.example"})
    assert foreign.status_code == 403


def test_the_stage_7_client_talks_to_it(client, key) -> None:
    from src import mcp

    session = mcp.Client(mcp.HttpTransport("http://127.0.0.1:7300/mcp", headers={"Authorization": f"Bearer {key}"}, transport=Via(client))).open()
    try:
        assert session.server["name"] == "project-athena"
        assert [t["name"] for t in session.list_tools()] == PINNED
        text, error = mcp.result_text(session.call_tool("list_agents", {}))
        assert not error and json.loads(text) == {"agents": []}
    finally:
        session.close()


# Agents.


def test_a_new_agent_is_off_and_waits_under_needs_you(client, key, db) -> None:
    made = ok(client, key, "create_agent", {"name": "Inbox digest", "description": "Reads new mail.", "instructions": "Sum it up.",
                                            "abilities": {"mail": True, "web": True}, "mode": "ask", "output": {"kind": "note", "folder": "Agents/Digest"}})
    agent = made["agent"]
    assert agent["status"] == claudeserver.STATUS_NEW and "Needs you" in made["note"]
    assert agent["abilities"]["mail"] and agent["abilities"]["web"] and agent["abilities"]["vault_read"]
    assert agent["model"] == "the default model" and agent["output"] == {"kind": "note", "folder": "Agents/Digest"}
    row = db.get(Agent, agent["id"])
    assert row.enabled is False
    # It cannot run until the person turns it on.
    with pytest.raises(BadRequest, match="Turn this agent on"):
        agentrun.start(db, row.id, "Go")
    library = client.get("/api/agents").json()["agents"]
    assert [a["proposed"] for a in library if a["id"] == row.id] == [True]
    home = client.get("/api/home").json()
    card = home["proposals"][0]
    assert card["kind"] == "agent" and card["action"] == "create" and card["title"] == "Turn on the agent Inbox digest?"
    labels = {s["label"]: s["value"] for s in card["summary"]}
    assert labels["Does"] == "Reads new mail." and "Reads your mail and writes drafts" in labels["Can use"]
    assert labels["Mode"].startswith("Ask first") and labels["Results"] == "A note in Vault/Agents/Digest"
    # Claude can still change it before it is on; it stays off.
    again = ok(client, key, "edit_agent", {"id": row.id, "instructions": "Sum it up in three lines."})
    assert again["note"] == claudeserver.NEW_STILL
    db.refresh(row)
    assert row.instructions == "Sum it up in three lines." and row.enabled is False
    assert len(client.get("/api/home").json()["proposals"]) == 1
    # Turn on.
    done = client.post(f"/api/claude/proposals/{card['id']}/apply").json()
    assert done["done"] == {"kind": "agent", "action": "create", "id": row.id} and done["proposals"] == []
    db.refresh(row)
    assert row.enabled is True
    assert ok(client, key, "read_agent", {"id": row.id})["status"] == "on"


def test_keep_off_leaves_it_off_and_turning_it_on_elsewhere_counts(client, key, db) -> None:
    first = ok(client, key, "create_agent", {"name": "One"})["agent"]["id"]
    second = ok(client, key, "create_agent", {"name": "Two"})["agent"]["id"]
    cards = {c["targetId"]: c for c in client.get("/api/home").json()["proposals"]}
    assert client.post(f"/api/claude/proposals/{cards[first]['id']}/discard").status_code == 200
    assert db.get(Agent, first).enabled is False
    # Switched on in the library instead of under Needs you.
    agents.update(db, db.get(Agent, second), {"enabled": True})
    assert client.get("/api/home").json()["proposals"] == []
    assert db.get(ClaudeProposal, cards[second]["id"]).status == "applied"
    assert db.get(ClaudeProposal, cards[first]["id"]).status == "discarded"
    assert client.post(f"/api/claude/proposals/{cards[first]['id']}/apply").status_code == 404


def test_an_edit_waits_and_the_agent_stays_as_it_is(client, key, db) -> None:
    agent = person_agent(db)
    answer = ok(client, key, "edit_agent", {"id": agent.id, "instructions": "Read the notes and the mail.", "abilities": {"web": True}})
    assert "stays as it is" in answer["note"]
    db.refresh(agent)
    assert agent.instructions == "Read the notes." and not agents.abilities_of(agent)["web"]
    read = ok(client, key, "read_agent", {"id": agent.id})
    assert read["instructions"] == "Read the notes." and read["waitingChange"]["instructions"] == "Read the notes and the mail."
    # A second change joins the first.
    ok(client, key, "edit_agent", {"id": agent.id, "name": "Weekly digest"})
    cards = client.get("/api/home").json()["proposals"]
    assert len(cards) == 1 and cards[0]["action"] == "edit" and cards[0]["title"] == "Change the agent Weekly summary?"
    changes = {c["label"]: c for c in cards[0]["changes"]}
    assert set(changes) == {"Name", "Instructions", "Can use"}
    assert changes["Instructions"]["before"] == "Read the notes." and changes["Instructions"]["after"] == "Read the notes and the mail."
    assert "Searches the web" in changes["Can use"]["after"] and "Searches the web" not in changes["Can use"]["before"]
    client.post(f"/api/claude/proposals/{cards[0]['id']}/apply")
    db.refresh(agent)
    assert agent.name == "Weekly digest" and agent.instructions == "Read the notes and the mail." and agents.abilities_of(agent)["web"]
    assert agent.enabled is True


def test_a_discarded_edit_changes_nothing(client, key, db) -> None:
    agent = person_agent(db)
    ok(client, key, "edit_agent", {"id": agent.id, "mode": "ask"})
    card = client.get("/api/home").json()["proposals"][0]
    client.post(f"/api/claude/proposals/{card['id']}/discard")
    db.refresh(agent)
    assert agents.mode_of(agent) == "auto"
    assert "waitingChange" not in ok(client, key, "read_agent", {"id": agent.id})


def test_agent_fields_are_checked(client, key, db) -> None:
    assert "name" in fail(client, key, "create_agent", {"description": "No name"})
    assert "Unknown field" in fail(client, key, "create_agent", {"name": "X", "enabled": True})
    assert "Unknown field" in fail(client, key, "create_agent", {"name": "X", "folders": ["/tmp"]})
    assert "Unknown abilities" in fail(client, key, "create_agent", {"name": "X", "abilities": {"shell": True}})
    assert "auto or ask" in fail(client, key, "create_agent", {"name": "X", "mode": "yolo"})
    agent = person_agent(db)
    assert "at least one" in fail(client, key, "edit_agent", {"id": agent.id})
    assert "Unknown field" in fail(client, key, "edit_agent", {"id": agent.id, "enabled": False})
    assert "no agent" in fail(client, key, "read_agent", {"id": "nope"})
    assert db.query(Agent).count() == 1


# Workflows.


def test_workflows_are_made_off_and_edits_wait(client, key, db) -> None:
    helper = person_agent(db, "Reader")
    graph = {"nodes": [{"id": "read", "kind": "agent", "label": "Read", "agentId": helper.id, "prompt": "{{request}}"},
                       {"id": "count", "kind": "python", "label": "Count", "code": "print('{\"n\": 1}')"}],
             "edges": [{"from": "read", "to": "count"}]}
    made = ok(client, key, "create_workflow", {"name": "Notes to numbers", "description": "Reads, then counts.", "graph": graph})["workflow"]
    flow = db.get(Workflow, made["id"])
    assert flow.enabled is False and made["status"] == claudeserver.STATUS_NEW and made["problems"] == []
    card = client.get("/api/home").json()["proposals"][0]
    summary = {s["label"]: s["value"] for s in card["summary"]}
    assert summary["Steps"].startswith("1. Read (Reader)") and summary["Links"] == "Read then Count" and "print(" in summary["Python"]
    assert [w["proposed"] for w in client.get("/api/workflows").json()["workflows"]] == [True]
    client.post(f"/api/claude/proposals/{card['id']}/apply")
    db.refresh(flow)
    assert flow.enabled is True
    # An edit replaces the graph only when applied.
    changed = {**graph, "nodes": [graph["nodes"][0], {**graph["nodes"][1], "code": "print('{\"n\": 2}')"}]}
    ok(client, key, "edit_workflow", {"id": flow.id, "graph": changed})
    assert "n\\\": 1" in flow.graph_json or "'{\"n\": 1}'" in workflows.graph_of(flow)["nodes"][1]["code"]
    card = client.get("/api/home").json()["proposals"][0]
    assert [c["label"] for c in card["changes"]] == ["Python"]
    client.post(f"/api/claude/proposals/{card['id']}/apply")
    db.refresh(flow)
    assert "2" in workflows.graph_of(flow)["nodes"][1]["code"]


def test_a_workflow_on_a_proposed_agent_cannot_run(client, key, db) -> None:
    agent_id = ok(client, key, "create_agent", {"name": "Writer"})["agent"]["id"]
    made = ok(client, key, "create_workflow", {"name": "Write", "graph": {"nodes": [{"id": "w", "kind": "agent", "agentId": agent_id}], "edges": []}})
    assert any("turned off" in p for p in made["workflow"]["problems"])
    notes = [c for c in client.get("/api/home").json()["proposals"] if c["kind"] == "workflow"][0]["notes"]
    assert notes and "turned off" in notes[0]


def test_workflow_graphs_are_checked(client, key) -> None:
    circle = {"nodes": [{"id": "a", "kind": "python", "code": "x"}, {"id": "b", "kind": "python", "code": "y"}],
              "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}]}
    assert "circle" in fail(client, key, "create_workflow", {"name": "Loop", "graph": circle})
    assert "name" in fail(client, key, "create_workflow", {"graph": {}})
    assert "no workflow" in fail(client, key, "edit_workflow", {"id": "nope", "name": "X"})


# Schedules.


def test_schedules_are_made_off_and_edits_wait(client, key, db) -> None:
    agent = person_agent(db)
    made = ok(client, key, "create_schedule", {"target": {"kind": "agent", "id": agent.id}, "cron": "0 8 * * 1-5", "task": "Sum up yesterday"})
    s = db.get(Schedule, made["schedule"]["id"])
    assert s.enabled is False and made["schedule"]["when"] == "Weekdays at 08:00"
    # The worker never starts it while it is off.
    assert scheduler.fire(db, s) is None
    listing = client.get("/api/home").json()["schedule"]["schedules"]
    assert listing[0]["proposed"] is True
    card = client.get("/api/home").json()["proposals"][0]
    summary = {x["label"]: x["value"] for x in card["summary"]}
    assert summary == {"Runs": "Weekly summary (agent)", "When": "Weekdays at 08:00", "Works on": "Sum up yesterday", "Results": "As the agent or workflow says"}
    client.post(f"/api/claude/proposals/{card['id']}/apply")
    db.refresh(s)
    assert s.enabled is True
    ok(client, key, "edit_schedule", {"id": s.id, "cron": "30 7 * * *"})
    db.refresh(s)
    assert s.cron == "0 8 * * 1-5"
    card = client.get("/api/home").json()["proposals"][0]
    assert card["changes"] == [{"label": "When", "before": "Weekdays at 08:00", "after": "Every day at 07:30"}]
    client.post(f"/api/claude/proposals/{card['id']}/apply")
    db.refresh(s)
    assert s.cron == "30 7 * * *" and s.enabled is True
    assert "does not work" in fail(client, key, "edit_schedule", {"id": s.id, "cron": "every day"})
    assert "does not exist" in fail(client, key, "create_schedule", {"target": {"kind": "agent", "id": "nope"}, "cron": "0 8 * * *", "task": "x"})
    assert "Unknown field" in fail(client, key, "create_schedule", {"target": {"kind": "agent", "id": agent.id}, "task": "x", "enabled": True})


# Apps.


def test_apps_need_a_vault(client, key) -> None:
    assert ok(client, key, "list_apps") == {"apps": []}
    assert "no Vault" in fail(client, key, "create_app", {"name": "Reading list", "page": PAGE})


def test_a_new_app_is_made_only_when_added(client, key, vault) -> None:
    made = ok(client, key, "create_app", {"name": "Reading list", "description": "Books to read.", "page": PAGE})
    app_id = made["app"]["id"]
    assert app_id.startswith("proposed:") and not (vault / "Apps").exists()
    assert [a["id"] for a in ok(client, key, "list_apps")["apps"]] == [app_id]
    assert ok(client, key, "read_app", {"id": app_id})["page"].startswith("<main")
    ok(client, key, "edit_app", {"id": app_id, "description": "Books I want to read."})
    card = client.get("/api/home").json()["proposals"][0]
    assert card["title"] == "Add the app Reading list?"
    assert {s["label"]: s["value"] for s in card["summary"]}["Does"] == "Books I want to read."
    done = client.post(f"/api/claude/proposals/{card['id']}/apply").json()["done"]
    assert done["id"] == "Reading list"
    app = apps.get_app(vault, "Reading list")
    assert app["description"] == "Books I want to read." and "athena.onData" in app["html"] and app["kind"] == "custom"
    assert ok(client, key, "list_apps")["apps"][0]["id"] == "Reading list"


def test_an_app_change_becomes_a_version_only_when_applied(client, key, vault) -> None:
    apps.create_app(vault, "Team tasks", "tasks", apppage.template("tasks"))
    before = apps.get_app(vault, "Team tasks")["html"]
    ok(client, key, "edit_app", {"id": "Team tasks", "page": PAGE, "description": "Our tasks."})
    app = apps.get_app(vault, "Team tasks")
    assert app["html"] == before and app["versions"] == [] and app["description"] == ""
    card = client.get("/api/home").json()["proposals"][0]
    assert card["title"] == "Change the app Team tasks?" and card["link"] == "#/apps/Team tasks"
    assert [c["label"] for c in card["changes"]] == ["Does", "Page"]
    client.post(f"/api/claude/proposals/{card['id']}/apply")
    app = apps.get_app(vault, "Team tasks")
    assert "Reading list" in app["html"] and app["description"] == "Our tasks."
    assert [v["note"] for v in app["versions"]] == ["Before Claude's change"]
    # Undo in the app puts the old page back.
    assert apps.undo(vault, "Team tasks")["html"] == before


def test_app_pages_are_checked_like_the_app_maker_checks_them(client, key, vault) -> None:
    assert "kit" in fail(client, key, "create_app", {"name": "Plain", "page": "<p>Hello there, this is a page without the kit at all.</p>"})
    made = ok(client, key, "create_app", {"name": "Leaky", "page": PAGE + '<img src="https://track.example/p.gif">'})
    assert made["changed"] == ["Took out an internet address."]
    assert "track.example" not in ok(client, key, "read_app", {"id": made["app"]["id"]})["page"]
    templated = ok(client, key, "create_app", {"name": "Tasks", "template": "tasks"})
    assert templated["app"]["kind"] == "tasks"
    assert "not both" in fail(client, key, "create_app", {"name": "X", "template": "tasks", "page": PAGE})
    assert "does not exist" in fail(client, key, "read_app", {"id": "../Apps"})


def test_too_many_waiting_changes_are_refused(client, key, monkeypatch) -> None:
    monkeypatch.setattr(proposals, "PENDING_LIMIT", 2)
    ok(client, key, "create_agent", {"name": "A"})
    ok(client, key, "create_agent", {"name": "B"})
    assert "already wait" in fail(client, key, "create_agent", {"name": "C"})


# What Claude never sees.


def _seed_everything_private(db, vault: Path, env) -> dict[str, str]:
    """One marker in every place Claude must not reach."""
    marks: dict[str, str] = {}

    def mark(name: str) -> str:
        marks[name] = f"ZQXMARK{name.upper()}9"
        return marks[name]

    (vault / "Notes").mkdir()
    (vault / "Notes" / "plain.md").write_text(f"# Plan\n\n{mark('note')}\n", encoding="utf-8")
    (vault / "Notes" / f"{mark('notename')}.md").write_text("x", encoding="utf-8")
    (vault / "Data").mkdir()
    (vault / "Data" / f"{mark('source')}.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    account = MailAccount(name=mark("mailname"), address=f"{mark('mailaddr').lower()}@mail.example", host="imap.mail.example", password=mark("mailpass"))
    db.add(account)
    db.flush()
    db.add(MailMessage(account_id=account.id, folder="INBOX", uid=1, subject=mark("subject"), body=mark("mailbody"), snippet=mark("snippet"),
                       from_address=f"{mark('sender').lower()}@mail.example"))
    source = CalendarSource(name=mark("calname"), kind="local")
    db.add(source)
    db.flush()
    db.add(CalendarEvent(source_id=source.id, uid="e1", title=mark("event"), description=mark("eventbody"), location=mark("place"), start_at=now_ms()))
    chat = ChatSession(title=mark("chat"))
    db.add(chat)
    db.flush()
    db.add(ChatMessage(session_id=chat.id, role="user", content=mark("chatmsg")))
    conn = Connection(name=mark("conn"), kind="mcp_url", address=f"https://{mark('connaddr').lower()}.example/mcp", key=mark("connkey"),
                      tools_json=json.dumps([{"name": mark("conntool")}]))
    db.add(conn)
    db.add(Endpoint(label=mark("endpoint"), base_url=f"http://{mark('endpointurl').lower()}.example/v1", api_key=mark("endpointkey")))
    set_secret(db, "anthropic", mark("secret"))
    set_pref(db, "searxngUrl", f"http://{mark('pref').lower()}.example")
    set_pref(db, "egressLog", "public")
    db.add(EgressEvent(at=now_ms(), host=f"{mark('egress').lower()}.example", purpose="chat"))
    db.commit()
    skill = env["data"] / "skills" / "plan-helper"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(f"---\nname: plan-helper\ndescription: Helps with plans.\n---\n\n{mark('skill')}\n", encoding="utf-8")
    (skill / "notes.txt").write_text(mark("skillfile"), encoding="utf-8")
    folder = env["home"] / mark("folder")
    folder.mkdir()
    agent = agents.create(db, {"name": "Helper", "instructions": "Help.", "folders": [str(folder)], "abilities": {"folders": True, "connections": True},
                               "output": {"kind": "draft", "to": [f"{mark('recipient').lower()}@mail.example"]}, "connections": [conn.id],
                               "model": {"kind": "server", "provider": "openai-compatible", "baseUrl": f"http://{mark('modelurl').lower()}.example/v1",
                                         "model": "local-model", "label": mark("modellabel"), "host": mark("modelhost")}})
    agent.template = mark("template")[:40]
    db.add(AgentRun(agent_id=agent.id, agent_name="Helper", session_id=chat.id, task=mark("runtask"), status="done", error=mark("runerror"),
                    result_json=json.dumps({"note": {"rel": mark("runnote")}}), pending_json=json.dumps({"title": mark("pending")})))
    flow = workflows.create(db, {"name": "Flow", "graph": {"nodes": [{"id": "a", "kind": "agent", "agentId": agent.id, "prompt": "Go"}], "edges": []}})
    db.add(WorkflowRun(workflow_id=flow.id, workflow_name="Flow", request=mark("wfrequest"), status="done", folder=mark("wffolder"),
                       steps_json=json.dumps({"a": {"answer": mark("stepanswer")}}), result_json=json.dumps({"answer": mark("wfanswer")})))
    sched = scheduler.create(db, {"target": {"kind": "agent", "id": agent.id}, "cron": "0 8 * * *", "task": "Help out"})
    sched.last_status = mark("schedstatus")
    db.commit()
    app = apps.create_app(vault, "Dashboard", "dashboard", apppage.template("dashboard"), source=f"Data/{marks['source']}.csv")
    apps.save_record(vault, app["id"], "rows", {"data": {"title": mark("record")}, "body": mark("recordbody")})
    marks["claudekey"] = claudeserver.read_key()
    return marks


def test_no_tool_ever_returns_what_claude_must_not_see(client, key, db, vault, env) -> None:
    marks = _seed_everything_private(db, vault, env)
    ids = {
        "agent": db.query(Agent).one().id, "workflow": db.query(Workflow).one().id, "schedule": db.query(Schedule).one().id,
        "run": db.query(AgentRun).one().id, "wfrun": db.query(WorkflowRun).one().id, "chat": db.query(ChatSession).one().id,
        "conn": db.query(Connection).one().id, "mail": db.query(MailAccount).one().id,
    }
    probes = [None, "", "nope", "../", "../../Notes/plain.md", "Notes/plain.md", "Apps/../Notes", "Dashboard/rows", ".obsidian", *ids.values()]
    bodies: list[str] = []

    def send(method: str, params: dict | None) -> None:
        r = rpc(client, method, params, token=key)
        bodies.append(r.text)

    send("initialize", {"protocolVersion": "2025-06-18"})
    send("tools/list", {})
    for name in PINNED:
        send("tools/call", {"name": name, "arguments": {}})
        for probe in probes:
            send("tools/call", {"name": name, "arguments": {"id": probe}})
        send("tools/call", {"name": name, "arguments": {"id": ids["agent"], "name": "x", "unexpected": ids["mail"]}})
        send("tools/call", {"name": name, "arguments": "not an object"})
    send("tools/call", {"name": "read_app", "arguments": {"id": "Dashboard"}})
    send("tools/call", {"name": "edit_app", "arguments": {"id": "Dashboard", "description": "Charts."}})
    send("tools/call", {"name": "edit_agent", "arguments": {"id": ids["agent"], "description": "Helps."}})
    send("tools/call", {"name": "read_agent", "arguments": {"id": ids["agent"]}})
    send("tools/call", {"name": "create_schedule", "arguments": {"target": {"kind": "agent", "id": ids["run"]}, "task": "x", "cron": "0 8 * * *"}})
    send("tools/call", {"name": "create_workflow", "arguments": {"name": "W", "graph": {"nodes": [{"id": "a", "kind": "agent", "agentId": ids["run"]}], "edges": []}}})
    send("tools/call", {"name": "edit_schedule", "arguments": {"id": ids["schedule"], "trigger": "run", "after": {"kind": "workflow", "id": ids["wfrun"]}}})
    send("tools/call", {"name": "read_schedule", "arguments": {"id": ids["schedule"]}})
    send("tools/call", {"name": "read_workflow", "arguments": {"id": ids["workflow"]}})
    send("bogus/method", {})
    everything = "\n".join(bodies)
    assert "Dashboard" in everything and "Helper" in everything  # the definitions were read
    leaked = sorted(name for name, value in marks.items() if value.lower() in everything.lower())
    assert not leaked, f"Claude could read: {leaked}"
    assert "ZQXMARK" not in everything.upper()


# The request log.


def test_requests_are_logged_by_time_and_tool_only(client, key, db) -> None:
    ok(client, key, "create_agent", {"name": "Notes helper", "instructions": "Some private words."})
    rpc(client, "tools/list", {}, token="wrong")
    rows = db.query(ClaudeRequest).order_by(ClaudeRequest.id).all()
    assert [(r.what, r.ok) for r in rows] == [("create_agent", True), ("(wrong key)", False)]
    assert set(ClaudeRequest.__table__.columns.keys()) == {"id", "at", "what", "ok"}
    status = client.get("/api/claude").json()
    assert status["last"]["what"] == "(wrong key)" and status["last"]["ok"] is False
    assert status["waiting"] == 1 and status["tools"] == PINNED


def test_the_log_keeps_the_newest(client, key, db, monkeypatch) -> None:
    monkeypatch.setattr(claudeserver, "LOG_KEEP", 3)
    for _ in range(6):
        rpc(client, "ping", {}, token=key)
        rpc(client, "tools/list", {}, token=key)
    assert db.query(ClaudeRequest).count() == 3


# The extension.


def _zip(path: Path) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(path.read_bytes()))


def test_the_extension_is_a_valid_mcpb(client, key) -> None:
    status = client.post("/api/claude/build").json()
    assert status["extension"]["built"] is True and status["enabled"] is True
    bundle = _zip(claudeext.bundle_path())
    assert sorted(bundle.namelist()) == ["icon.png", "manifest.json", "server/relay.js"]
    manifest = json.loads(bundle.read("manifest.json"))
    assert manifest["manifest_version"] == claudeext.MANIFEST_VERSION
    assert manifest["name"] == "project-athena" and manifest["display_name"] == "Project Athena" and manifest["version"] == config.VERSION
    assert manifest["description"] and manifest["author"]["name"] == "Project Athena contributors" and manifest["license"] == "Apache-2.0"
    server = manifest["server"]
    assert server["type"] == "node" and server["entry_point"] == "server/relay.js"
    assert server["mcp_config"]["command"] == "node" and server["mcp_config"]["args"] == ["${__dirname}/server/relay.js"]
    assert server["mcp_config"]["env"] == {"ATHENA_LITE_URL": "http://127.0.0.1:7300/mcp", "ATHENA_LITE_KEY": key}
    assert [t["name"] for t in manifest["tools"]] == PINNED and all(t["description"] for t in manifest["tools"])
    assert manifest["compatibility"]["platforms"] == ["darwin", "win32", "linux"]
    assert bundle.read("server/relay.js") == claudeext.RELAY.read_bytes()
    # The same files unpacked, for the config-file way.
    assert json.loads((claudeext.unpacked() / "manifest.json").read_text()) == manifest
    if os.name != "nt":
        assert claudeext.bundle_path().stat().st_mode & 0o077 == 0


def test_the_relay_uses_node_built_ins_only() -> None:
    source = claudeext.RELAY.read_text(encoding="utf-8")
    assert set(re.findall(r"require\(\"([^\"]+)\"\)", source)) == {"fs", "http", "path"}
    assert "import " not in re.sub(r"//.*|/\*.*?\*/", "", source, flags=re.S)
    assert "https" not in re.findall(r"require\(\"([^\"]+)\"\)", source)


def test_install_builds_and_opens_it_with_the_system(client, monkeypatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(claudeext, "opener", lambda path: opened.append(path))
    status = client.post("/api/claude/install").json()
    assert status["opened"] is True and status["enabled"] is True and opened == [claudeext.bundle_path()]

    def broken(path: Path) -> None:
        raise OSError("no app for that")

    monkeypatch.setattr(claudeext, "opener", broken)
    r = client.post("/api/claude/install")
    assert r.status_code == 400 and "Download the extension" in r.json()["error"]["message"]


def test_the_system_opener_per_platform(monkeypatch, tmp_path) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(claudeext.subprocess, "run", lambda argv, **kw: ran.append(argv))
    monkeypatch.setattr(claudeext.sys, "platform", "darwin")
    claudeext._system_open(tmp_path / "x.mcpb")
    monkeypatch.setattr(claudeext.sys, "platform", "linux")
    monkeypatch.setattr(claudeext.os, "name", "posix")
    claudeext._system_open(tmp_path / "x.mcpb")
    assert [a[0] for a in ran] == ["open", "xdg-open"]


def test_download_gives_the_file_and_not_to_other_sites(client) -> None:
    assert client.get("/api/claude/extension").status_code == 404
    client.post("/api/claude/build")
    r = client.get("/api/claude/extension")
    assert r.status_code == 200 and "project-athena.mcpb" in r.headers["content-disposition"]
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert client.get("/api/claude/extension", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_the_config_file_way_only_shows_the_lines(client, env) -> None:
    answer = client.post("/api/claude/config").json()
    snippet = json.loads(answer["config"]["text"])
    entry = snippet["mcpServers"]["project-athena"]
    assert entry["command"] == "node" and Path(entry["args"][0]).is_file() and entry["args"][0].endswith("relay.js")
    assert entry["env"]["ATHENA_LITE_KEY"] == claudeserver.read_key() and entry["env"]["ATHENA_LITE_URL"].endswith("/mcp")
    assert answer["config"]["file"].endswith("claude_desktop_config.json")
    assert answer["enabled"] is True
    # Nothing was written where Claude Desktop keeps its config.
    assert not list(env["home"].rglob("claude_desktop_config.json"))


# Workflow files (docs/PLAN-workflow-import.md).


def test_export_workflow_gives_the_file_with_its_scripts_but_not_the_model_server(client, key, db, vault) -> None:
    (vault / "Scripts").mkdir()
    (vault / "Scripts" / "units.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    (vault / "Scripts" / "rows.csv").write_text("private,data\n", encoding="utf-8")
    writer = agents.create(db, {"name": "Writer", "model": {"kind": "local", "provider": "lmstudio", "label": "Desk box",
                                                            "baseUrl": "http://10.0.0.9:1234/v1", "model": "qwen3"}})
    flow = workflows.create(db, {"name": "Report", "graph": {"nodes": [
        {"id": "p", "kind": "python", "label": "Sum", "code": "print(1)", "vaultFiles": ["Scripts"]},
        {"id": "w", "kind": "agent", "agentId": writer.id, "label": "Write", "prompt": "{{previous}}"}],
        "edges": [{"from": "p", "to": "w"}]}})
    got = ok(client, key, "export_workflow", {"id": flow.id})["file"]
    assert got["vault"] == {"folders": ["Scripts"], "files": [{"path": "Scripts/units.py", "text": "X = 1\n"}]}
    assert got["agents"][0]["modelName"] == "qwen3" and "model" not in got["agents"][0]
    assert "10.0.0.9" not in json.dumps(got) and "Desk box" not in json.dumps(got) and "private,data" not in json.dumps(got)
    assert "There is no workflow" in fail(client, key, "export_workflow", {"id": "nope"})


def test_check_workflow_import_says_what_is_wrong_and_what_it_would_make(client, key, db, vault) -> None:
    good = {"format": "project-athena-workflow", "version": 2, "name": "Report",
            "graph": {"nodes": [{"id": "p", "kind": "python", "label": "Sum", "code": "print(1)", "vaultFiles": ["Scripts"]},
                                {"id": "w", "kind": "agent", "agentName": "Writer", "label": "Write", "prompt": "{{previous}}"},
                                {"id": "c", "kind": "agent", "agentName": "Checker", "label": "Check", "prompt": "{{previous}}"}],
                      "edges": [{"from": "p", "to": "w"}, {"from": "w", "to": "c"}]},
            "agents": [{"format": "project-athena-agent", "version": 1, "name": "Writer", "abilities": {"vault_read": True, "teleport": True}}],
            "vault": {"folders": ["Scripts"], "files": [{"path": "Scripts/units.py", "text": "X = 1\n"}]}}
    got = ok(client, key, "check_workflow_import", {"file": good})
    assert got["ok"] is True and got["problems"] == []
    assert got["wouldMake"] == {"workflow": "Report", "agents": {"used": [], "made": ["Writer"], "plain": ["Checker"]},
                                "folders": ["Scripts"], "scripts": ["Scripts/units.py"]}
    assert any("unknown abilities left out: teleport" in n for n in got["notes"])
    assert any(n.startswith("Checker is not in the file") for n in got["notes"])
    assert not (vault / "Scripts").exists(), "checking writes nothing"
    bad = ok(client, key, "check_workflow_import", {"file": {**good, "vault": {"files": [{"path": "../x.py", "text": ""}]}}})
    assert bad["ok"] is False and "is not a path inside the Vault" in bad["problems"][0]
    nameless = json.loads(json.dumps(good))
    del nameless["graph"]["nodes"][1]["agentName"]
    assert "Write has no agentName." in ok(client, key, "check_workflow_import", {"file": nameless})["problems"]
