"""Workflows in chat: a message that names a workflow with @ runs it, with the
message as its request (src/chat.py, src/chatrefs.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from core.database import WorkflowRun, set_pref
from core.exceptions import BadRequest
from src import chat, chatrefs, workflowrun, workflows
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}
ANSWER = "Spring Launch spent the most."


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Campaigns").mkdir()
    (folder / "Campaigns" / "plan.md").write_text("# Plan\n", encoding="utf-8")
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def py(node_id: str, code: str, label: str) -> dict[str, Any]:
    return {"id": node_id, "kind": "python", "label": label, "code": code}


def report(db, name: str = "Weekly campaign report", **fields: Any):
    code = "import json\nreq = json.load(open('workflow.json'))['request']\nopen('seen.txt', 'w').write(req)\n" \
           f"print({ANSWER!r})"
    return workflows.create(db, {"name": name, "graph": {"nodes": [py("check", code, "Check today")], "edges": []}, **fields})


def run(session_id: str, text: str, fake: FakeModel | None = None, **kwargs: Any) -> list[dict]:
    async def go() -> list[dict]:
        return [e async for e in chat.run_turn(session_id, text, transport=fake.transport if fake else None, **kwargs)]

    return asyncio.run(go())


def ref(flow) -> dict[str, str]:
    return {"kind": "workflow", "id": flow.id}


# The palette.


def test_the_palette_lists_workflows_and_says_why_one_cannot_run(db, vault) -> None:
    ready = report(db)
    report(db, "Monthly report", enabled=False)
    workflows.create(db, {"name": "Report triage", "graph": {"nodes": [{"id": "a", "kind": "agent", "agentId": "", "label": "Read"}],
                                                             "edges": []}})
    found = chatrefs.suggest(db, "report")
    group = next(g for g in found["groups"] if g["kind"] == "workflow")
    assert found["groups"][0] is group and group["label"] == "Workflows"
    items = {i["label"]: i for i in group["items"]}
    assert items["Weekly campaign report"] == {"kind": "workflow", "id": ready.id, "label": "Weekly campaign report", "detail": "1 step",
                                               "at": None, "off": ""}
    assert items["Monthly report"]["off"] == "Off"
    assert items["Report triage"]["off"] == "A step needs a fix"
    assert [i["label"] for i in next(g for g in chatrefs.suggest(db, "weekly")["groups"] if g["kind"] == "workflow")["items"]] == [
        "Weekly campaign report"]
    # With nothing typed the palette still offers them.
    assert any(g["kind"] == "workflow" for g in chatrefs.suggest(db, "")["groups"])


def test_a_workflow_reference_is_kept_but_never_read_into_the_message(db, vault) -> None:
    flow = report(db)
    assert chatrefs.checked([{"kind": "workflow", "id": flow.id}]) == [{"kind": "workflow", "id": flow.id}]
    resolved = chatrefs.resolve(db, [ref(flow)])
    assert resolved == [{"kind": "workflow", "id": flow.id, "label": "Weekly campaign report", "detail": "1 step"}]
    assert chatrefs.context(resolved, vault) == ""
    assert chatrefs.resolve(db, [{"kind": "workflow", "id": "gone"}])[0]["missing"] is True


# Sending.


def test_a_message_naming_a_workflow_runs_it_without_asking_the_model(db, vault) -> None:
    flow = report(db)
    session = chat.create_session(db)
    fake = FakeModel([[("text", "should not be asked")]])
    events = run(session.id, "Make this week's report", fake, references=[ref(flow)],
                 attachments=[{"path": "Campaigns/plan.md", "name": "plan.md", "display": "Vault/Campaigns/plan.md"}])
    assert [e["type"] for e in events] == ["start", "workflow", "done"]
    assert fake.requests == []
    started = events[1]["run"]
    assert started["workflowName"] == "Weekly campaign report" and started["chatId"] == session.id
    assert started["request"] == "Make this week's report\n\nFiles and items named with it: Vault/Campaigns/plan.md"
    assert events[0]["userMessage"]["references"] == [{"kind": "workflow", "id": flow.id, "label": "Weekly campaign report",
                                                       "detail": "1 step"}]
    assert workflowrun.wait(started["id"], 30)
    db.expire_all()
    done = db.get(WorkflowRun, started["id"])
    assert done.status == "done" and done.started_by == "person" and done.chat_id == session.id
    # The page gets the run's id with the answer, and the model reads what the run did.
    turns = chat.transcript(db, session.id)
    assert turns[-1]["role"] == "assistant" and turns[-1]["workflowRun"] == started["id"]
    told = chat.workflow_history(db, started["id"])
    assert told.startswith("Ran the workflow Weekly campaign report (done).\nIts answer:\nSpring Launch spent the most.")
    assert f"Files it made: Vault/{done.folder}/Answer.md" in told


def test_the_next_message_reads_the_workflows_answer(db, vault) -> None:
    flow = report(db)
    session = chat.create_session(db)
    started = run(session.id, "Make the report", references=[ref(flow)])[1]["run"]
    assert workflowrun.wait(started["id"], 30)
    fake = FakeModel([[("text", "Spring Launch.")]])
    run(session.id, "Which campaign spent the most?", fake)
    sent = fake.requests[0]["body"]["messages"]
    assert [m["role"] for m in sent[1:]] == ["user", "assistant", "user"]
    assert sent[1]["content"] == "Make the report"
    assert "Its answer:\nSpring Launch spent the most." in sent[2]["content"]


def test_a_workflow_that_cannot_run_ends_the_answer_with_why(db, vault) -> None:
    off = report(db, "Monthly report", enabled=False)
    session = chat.create_session(db)
    events = run(session.id, "Go", references=[ref(off)])
    assert events[-1] == {"type": "error", "message": "Turn this workflow on to run it.", "kind": "bad-request"}
    assert chat.transcript(db, session.id)[-1]["error"] == "Turn this workflow on to run it."
    assert db.query(WorkflowRun).count() == 0
    events = run(session.id, "Go", references=[{"kind": "workflow", "id": "gone"}])
    assert events[-1]["message"] == "That workflow no longer exists."


def test_one_workflow_per_message(db, vault) -> None:
    first, second = report(db), report(db, "Second report")
    session = chat.create_session(db)
    with pytest.raises(BadRequest, match="One workflow per message."):
        run(session.id, "Both", references=[ref(first), ref(second)])
    assert chat.transcript(db, session.id) == []


def test_the_history_text_for_a_failed_and_a_running_workflow_and_a_long_answer(db, vault) -> None:
    flow = report(db)
    long = "word " * 3000
    failed = WorkflowRun(workflow_id=flow.id, workflow_name="Weekly campaign report", status="failed", error="Check today failed: exit 1",
                         result_json=json.dumps({"files": []}))
    working = WorkflowRun(workflow_id=flow.id, workflow_name="Weekly campaign report", status="working", result_json="{}")
    done = WorkflowRun(workflow_id=flow.id, workflow_name="Weekly campaign report", status="done", result_json=json.dumps({"text": long}))
    db.add_all([failed, working, done])
    db.commit()
    assert chat.workflow_history(db, failed.id) == "Ran the workflow Weekly campaign report (failed).\nWhy: Check today failed: exit 1"
    assert chat.workflow_history(db, working.id) == "Ran the workflow Weekly campaign report (still running)."
    told = chat.workflow_history(db, done.id)
    assert len(told) < chat.WORKFLOW_ANSWER_LIMIT + 200 and told.endswith("[Cut here: the answer is longer, in its Answer.md.]")
    assert chat.workflow_history(db, "gone") == "(A workflow ran here. Its run was deleted.)"


def test_deleting_the_chat_leaves_the_run(db, vault) -> None:
    flow = report(db)
    session = chat.create_session(db)
    started = run(session.id, "Make the report", references=[ref(flow)])[1]["run"]
    assert workflowrun.wait(started["id"], 30)
    chat.delete_session(db, session.id)
    db.expire_all()
    kept = db.get(WorkflowRun, started["id"])
    assert kept is not None and (vault / kept.folder / "Answer.md").is_file()
    assert workflows.run_dict(kept)["chatId"] == session.id


def test_the_route_sends_a_workflow_reference(client, vault, db) -> None:
    flow = report(db)
    session = client.post("/api/chat/sessions", json={}).json()["session"]
    found = client.get("/api/chat/mentions", params={"q": "weekly"}).json()
    assert found["groups"][0]["items"][0]["id"] == flow.id
    with client.stream("POST", f"/api/chat/sessions/{session['id']}/messages",
                       json={"text": "Make the report", "references": [ref(flow)]}) as response:
        body = "".join(response.iter_text())
    assert '"type": "workflow"' in body
    run_id = json.loads(next(line[6:] for line in body.splitlines() if '"type": "workflow"' in line))["run"]["id"]
    assert workflowrun.wait(run_id, 30)
    read = client.get(f"/api/workflows/runs/{run_id}").json()["run"]
    assert read["chatId"] == session["id"] and read["status"] == "done"


def test_a_workflow_runs_from_a_chat_with_no_model_chosen(db, vault) -> None:
    flow = report(db)
    set_pref(db, "model", None)
    db.commit()
    session = chat.create_session(db)
    events = run(session.id, "Make the report", references=[ref(flow)])
    assert [e["type"] for e in events] == ["start", "workflow", "done"]
    assert workflowrun.wait(events[1]["run"]["id"], 30)
    # A message without a workflow still asks for a model first.
    events = run(session.id, "Which campaign spent the most?")
    assert events[-1]["message"] == "Choose a model first, in Settings, Models."
