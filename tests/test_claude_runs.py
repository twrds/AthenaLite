"""Claude Desktop running agents and workflows (src/claudeserver.py, running
on): made ready at once, runs started and read, why a run failed, and the
switch in Settings, Claude Desktop that turns it all off."""

from __future__ import annotations

import functools
import time
from pathlib import Path

import pytest

from core.database import Agent, ClaudeProposal, Workflow, set_pref
from src import agentrun, claudeserver, dockerbox, workflowrun
from tests.fakemodel import FakeModel
from tests.test_claude import PINNED, PINNED_RUNS, call, rpc

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "m"}


@pytest.fixture
def full(client) -> str:
    """The connector on, as Install leaves it; running is on unless turned off."""
    assert client.patch("/api/claude", json={"enabled": True}).status_code == 200
    return claudeserver.read_key()


@pytest.fixture
def vault(env, db, monkeypatch) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    # A run Claude starts is unattended: no Docker here, so its Python runs contained.
    monkeypatch.setattr(dockerbox, "ready", lambda: False)
    return folder


def model(monkeypatch, turns: list[list[tuple]]) -> FakeModel:
    fake = FakeModel(turns)
    monkeypatch.setattr(agentrun, "start", functools.partial(agentrun.start, transport=fake.transport))
    return fake


def test_running_is_on_by_default_with_the_run_tools_and_the_workflow_guide(client, full) -> None:
    status = client.get("/api/claude").json()
    assert status["runs"] is True and status["tools"] == PINNED + PINNED_RUNS
    listed = [t["name"] for t in rpc(client, "tools/list", {}, token=full).json()["result"]["tools"]]
    assert listed == PINNED + PINNED_RUNS
    told = rpc(client, "initialize", {"protocolVersion": "2025-06-18"}, token=full).json()["result"]["instructions"]
    assert "run agents and workflows, and read how each run went" in told
    assert "vault/<path> for each Vault folder or file the step lists in vaultFiles" in told
    assert 'import sys; sys.path.insert(0, "vault/Scripts"); import forecast' in told
    assert "It runs in Docker when Docker is ready (Python 3.12), else in the app's own Python" in told


def test_turning_running_off_hides_the_run_tools_and_changes_wait_again(client, full, db) -> None:
    off = client.patch("/api/claude", json={"runs": False}).json()
    assert off["runs"] is False and off["tools"] == PINNED
    assert client.patch("/api/claude", json={"runs": "yes"}).status_code == 400
    listed = [t["name"] for t in rpc(client, "tools/list", {}, token=full).json()["result"]["tools"]]
    assert listed == PINNED
    refused = rpc(client, "tools/call", {"name": "list_runs", "arguments": {}}, token=full).json()
    assert refused["error"]["code"] == -32602
    told = rpc(client, "initialize", {}, token=full).json()["result"]["instructions"]
    assert "you cannot start runs" in told
    made, error = call(client, full, "create_agent", {"name": "Digest"})
    assert not error and made["agent"]["status"].startswith("proposed by Claude")


def test_an_agent_is_made_ready_and_its_edits_apply_at_once(client, full, db) -> None:
    made, error = call(client, full, "create_agent", {"name": "Market scan", "instructions": "Look at the Nordic market."})
    assert not error and made["agent"]["status"] == "on" and made["note"] == claudeserver.READY
    db.expire_all()
    agent = db.get(Agent, made["agent"]["id"])
    assert agent.enabled is True and db.query(ClaudeProposal).count() == 0
    changed, error = call(client, full, "edit_agent", {"id": agent.id, "instructions": "Look at Norway and Sweden."})
    assert not error and changed["note"] == "The change is applied."
    db.expire_all()
    assert db.get(Agent, agent.id).instructions == "Look at Norway and Sweden."
    flow, error = call(client, full, "create_workflow", {"name": "Scan", "graph": {
        "nodes": [{"id": "a", "kind": "agent", "agentId": agent.id, "label": "Scan", "prompt": "{{request}}"}], "edges": []}})
    assert not error and flow["workflow"]["status"] == "on" and flow["workflow"]["problems"] == []
    assert db.get(Workflow, flow["workflow"]["id"]).enabled is True


def test_claude_runs_an_agent_and_reads_how_it_went(client, full, db, vault, monkeypatch) -> None:
    model(monkeypatch, [[("call", "read_file", {"path": "Missing/plan.md"})], [("text", "There is no plan yet.")]])
    made, _ = call(client, full, "create_agent", {"name": "Planner"})
    started, error = call(client, full, "run_agent", {"id": made["agent"]["id"], "task": "Read the plan", "wait": 20})
    assert not error, started
    run = started["run"]
    assert run["status"] == "done" and run["startedBy"] == "claude" and run["agent"]["name"] == "Planner"
    assert run["answer"] == "There is no plan yet."
    failed = [s for s in run["steps"] if s["status"] == "failed"]
    assert failed and failed[0]["tool"] == "read_file" and "does not exist" in failed[0]["why"]
    listed, _ = call(client, full, "list_runs", {})
    assert [(r["kind"], r["id"], r["status"]) for r in listed["runs"]] == [("agent", run["id"], "done")]
    again, _ = call(client, full, "read_run", {"kind": "agent", "id": run["id"]})
    assert again["answer"] == "There is no plan yet."
    missing, error = call(client, full, "read_run", {"kind": "agent", "id": "nope"})
    assert error and missing == "There is no run with that id. list_runs gives them."


def test_claude_runs_a_workflow_and_sees_why_a_python_step_failed(client, full, db, vault) -> None:
    (vault / "Campaigns" / "Inputs").mkdir(parents=True)
    (vault / "Campaigns" / "Inputs" / "q2.csv").write_text("sku,units\nA,3\n", encoding="utf-8")
    code = "import csv\nrows = list(csv.DictReader(open('vault/Campaigns/Inputs/q2.csv')))\nprint(rows[0]['price'])\n"
    made, error = call(client, full, "create_workflow", {"name": "Forecast", "graph": {
        "nodes": [{"id": "read", "kind": "python", "label": "Read inputs", "code": code, "vaultFiles": ["Campaigns/Inputs"]}], "edges": []}})
    assert not error, made
    started, error = call(client, full, "run_workflow", {"id": made["workflow"]["id"], "request": "Forecast Q2", "wait": 30})
    assert not error, started
    run = started["run"]
    assert run["status"] == "failed" and run["error"] == "Read inputs failed: Python exit code 1: KeyError: 'price'"
    step = run["steps"][0]
    assert step["step"] == "Read inputs" and step["status"] == "failed" and step["python"]["exit"] == 1
    assert step["python"]["ranIn"] == "contained" and "Traceback" in step["python"]["errorOutput"]
    assert run["folder"].startswith("Vault/Workflows/Forecast/")


def test_a_run_still_working_says_so_and_can_be_stopped(client, full, db, vault) -> None:
    made, _ = call(client, full, "create_workflow", {"name": "Slow", "graph": {
        "nodes": [{"id": "wait", "kind": "python", "label": "Wait", "code": "import time\ntime.sleep(20)", "timeout": 60}], "edges": []}})
    started, _ = call(client, full, "run_workflow", {"id": made["workflow"]["id"], "request": "Go"})
    run = started["run"]
    assert run["status"] == "working" and run["note"] == "Still working. read_run with wait follows it."
    time.sleep(0.3)
    stopped, error = call(client, full, "stop_run", {"kind": "workflow", "id": run["id"]})
    assert not error
    assert workflowrun.wait(run["id"], 15)
    after, _ = call(client, full, "read_run", {"kind": "workflow", "id": run["id"]})
    assert after["status"] == "stopped"
    bad, error = call(client, full, "read_run", {"kind": "workflow", "id": run["id"], "wait": "long"})
    assert error and bad == "wait is a number of seconds, 0 to 60."


def test_a_helpers_steps_are_marked_and_do_not_take_the_runs_own_reasons(client, full, db, vault, monkeypatch) -> None:
    model(monkeypatch, [[("call", "helper", {"task": "Read Missing/a.md"})],
                        [("call", "read_file", {"path": "Missing/a.md"})], [("text", "Could not read it.")],
                        [("call", "read_file", {"path": "Missing/b.md"})], [("text", "Nothing found.")]])
    made, _ = call(client, full, "create_agent", {"name": "Reader"})
    started, error = call(client, full, "run_agent", {"id": made["agent"]["id"], "task": "Read both", "wait": 20})
    assert not error, started
    steps = started["run"]["steps"]
    inner = [s for s in steps if s.get("inHelper")]
    assert [s["tool"] for s in inner] == ["read_file"] and "why" not in inner[0]
    own = [s for s in steps if s["tool"] == "read_file" and not s.get("inHelper")]
    assert own[0]["status"] == "failed" and "b.md" in own[0]["why"]
    assert any(s["tool"] == "helper" for s in steps)
