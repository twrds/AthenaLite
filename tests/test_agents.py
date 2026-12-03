"""Agents: the data, the runner on the chat engine, abilities, the OK pause,
stop, interrupted runs, where results go, templates, import and export."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.database import AgentRun, ChatSession, MailAccount, MailNewDraft, set_pref
from core.exceptions import BadRequest
from src import agentrun, agents, chat, chatindex
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}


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


def make(db, **fields: Any):
    return agents.create(db, {"name": "Reporter", **fields})


def run_to_end(db, agent_id: str, task: str, fake: FakeModel) -> AgentRun:
    run = agentrun.start(db, agent_id, task, transport=fake.transport)
    assert agentrun.wait(run.id, 20), "the run did not end"
    db.expire_all()
    return db.get(AgentRun, run.id)


def wait_for(db, run_id: str, status: str, timeout: float = 10.0) -> AgentRun:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        db.expire_all()
        run = db.get(AgentRun, run_id)
        if run.status == status:
            return run
        time.sleep(0.02)
    raise AssertionError(f"run is {db.get(AgentRun, run_id).status}, not {status}")


def tool_names(request: dict[str, Any]) -> set[str]:
    return {t["function"]["name"] for t in request["body"].get("tools") or []}


# The data.


def test_a_blank_agent_reads_the_vault_and_works_in_auto(db) -> None:
    agent = agents.create(db)
    data = agents.to_dict(agent)
    assert data["name"] == "New agent" and data["mode"] == "auto" and data["enabled"] is True
    assert data["abilities"]["vault_read"] is True and not data["abilities"]["web"]
    assert data["output"] == {"kind": "none", "folder": "", "to": []}
    assert data["uses"] == ["Reads notes and files in the Vault"]
    assert data["results"] == "Shown in the run"
    assert agents.create(db).name == "New agent 2"


def test_abilities_turn_on_what_they_need() -> None:
    a = agents.clean_abilities({"vault_write": True, "mail_send": True, "calendar_write": True, "made_up": True})
    assert a["vault_read"] and a["mail"] and a["calendar"]
    assert "made_up" not in a


def test_tools_follow_the_abilities() -> None:
    assert agents.tools_for({"vault_read": True}) == agents.READ_TOOLS + agents.VAULT_TOOLS
    folder_only = agents.tools_for({"folders": True})
    assert "write_file" in folder_only and "vault_search" not in folder_only
    assert "create_word" not in agents.tools_for({"office": True, "vault_read": True})
    assert "create_word" in agents.tools_for({"office": True, "vault_write": True})
    mail = agents.tools_for({"mail": True})
    assert mail == ["mail_search", "mail_read", "mail_read_attachment", "mail_draft"]
    assert "mail_send" in agents.tools_for({"mail_send": True})
    assert agents.tools_for({}) == []


def test_updates_are_checked(db, env) -> None:
    agent = make(db)
    with pytest.raises(BadRequest):
        agents.update(db, agent, {"name": "  "})
    with pytest.raises(BadRequest):
        agents.update(db, agent, {"mode": "yolo"})
    with pytest.raises(BadRequest):
        agents.update(db, agent, {"folders": ["relative/path"]})
    with pytest.raises(BadRequest):
        agents.update(db, agent, {"output": {"kind": "note", "folder": "../outside"}})
    with pytest.raises(BadRequest):
        agents.update(db, agent, {"model": {"provider": "x"}})
    project = env["home"] / "Project"
    project.mkdir()
    agents.update(db, agent, {"folders": [str(project)], "output": {"kind": "draft", "to": "lena@nordvik.example, ola@nordvik.example"},
                              "model": LOCAL, "mode": "ask", "description": "Writes reports."})
    data = agents.to_dict(agent)
    assert data["folders"] == [str(project.resolve())]
    assert data["output"]["to"] == ["lena@nordvik.example", "ola@nordvik.example"]
    assert data["model"]["model"] == "local-model" and data["mode"] == "ask"
    assert data["results"] == "An email draft to lena@nordvik.example, ola@nordvik.example"


def test_the_library_lists_starred_first_then_the_last_run(db) -> None:
    old = make(db, name="Old")
    recent = make(db, name="Recent")
    star = make(db, name="Starred", starred=True)
    old.last_run_at, recent.last_run_at = 1000, 5000
    db.commit()
    assert [a["name"] for a in agents.listing(db)] == [star.name, recent.name, old.name]


def test_words_say_what_is_not_set_up(db) -> None:
    agent = make(db, abilities={"mail": True, "calendar_write": True, "office": True})
    words = agents.uses(agent, mail=False, calendar=False)
    assert "Reads your mail and writes drafts" in words
    assert "Adds and changes events; invites and deletes wait for your OK" in words
    assert "Office files need Write in the Vault or a folder" in words
    assert "Mail is not set up yet" in words and "No calendar is set up yet" in words


# Runs on the chat engine.


def test_a_run_answers_saves_a_note_and_stays_out_of_the_chats(db, vault) -> None:
    agent = make(db, name="Weekly", instructions="Be brief.", output={"kind": "note"})
    fake = FakeModel([[("call", "read_file", {"path": "Notes/plan.md"})], [("text", "## Summary\nShip the foundation.")]])
    run = run_to_end(db, agent.id, "Sum up the plan", fake)
    assert run.status == "done" and run.ended_at
    system = fake.requests[0]["body"]["messages"][0]["content"]
    assert 'working as the agent "Weekly"' in system and "Be brief." in system and "saved as a note" in system
    result = json.loads(run.result_json)
    note = Path(result["note"]["path"])
    assert note.parent == vault / "Agents" / "Weekly"
    assert note.name.endswith(" Sum up the plan.md")
    text = note.read_text(encoding="utf-8")
    assert text.startswith("---\nagent: \"Weekly\"\ntask: \"Sum up the plan\"\n") and "Ship the foundation." in text
    assert result["note"]["display"].startswith("Vault/Agents/Weekly/")
    session = db.get(ChatSession, run.session_id)
    assert session.kind == "agent"
    assert run.session_id not in {s["id"] for s in chat.list_sessions(db)}
    assert chatindex.search(db, "foundation") == []
    from src import chatrefs

    mentioned = [i["id"] for g in chatrefs.suggest(db, "")["groups"] if g["kind"] == "chat" for i in g["items"]]
    assert run.session_id not in mentioned
    assert chatrefs.resolve(db, [{"kind": "chat", "id": run.session_id}])[0].get("missing") is True
    turn = chat.transcript(db, run.session_id)[-1]
    assert [s["status"] for s in turn["steps"]] == ["done"]
    db.expire_all()
    assert agents.get(db, agent.id).last_run_at == run.ended_at


def test_the_tools_offered_are_only_its_abilities(db, vault) -> None:
    agent = make(db, abilities={"vault_read": True})
    fake = FakeModel([[("call", "write_file", {"path": "Notes/x.md", "content": "x"})], [("text", "Could not.")]])
    run = run_to_end(db, agent.id, "Write something", fake)
    # Memory: it may look things up (it uses your memory by default), never save.
    # result_read goes with every run: a big step result is shown in part and read on request.
    # helper too: a helper can do only what the agent can (src/helpers.py).
    assert tool_names(fake.requests[0]) == set(agents.READ_TOOLS + agents.VAULT_TOOLS) | {"memory_search", "result_read", "helper"}
    assert not (vault / "Notes" / "x.md").exists()
    step = chat.transcript(db, run.session_id)[-1]["steps"][0]
    assert step["status"] == "failed" and "may not use write_file" in step["label"]


def test_web_and_python_are_offered_only_when_turned_on(db, vault) -> None:
    fake = FakeModel([[("text", "Ok")]])
    run_to_end(db, make(db, abilities={"web": True, "python": True}).id, "Go", fake)
    assert tool_names(fake.requests[0]) == {"web_search", "web_fetch", "run_python", "memory_search", "result_read", "helper"}


def test_an_agent_that_only_reads_the_vault_writes_in_its_folders(db, vault, env) -> None:
    project = env["home"] / "Project"
    project.mkdir()
    agent = make(db, abilities={"vault_read": True, "folders": True}, folders=[str(project)])
    fake = FakeModel([
        [("call", "write_file", {"path": "Notes/x.md", "content": "no"}), ("call", "write_file", {"path": str(project / "y.md"), "content": "yes"})],
        [("text", "Done.")],
    ])
    run = run_to_end(db, agent.id, "Write both", fake)
    assert not (vault / "Notes" / "x.md").exists()
    assert (project / "y.md").read_text() == "yes"
    steps = chat.transcript(db, run.session_id)[-1]["steps"]
    assert steps[0]["status"] == "failed" and "may read the Vault but not change it" in steps[0]["label"]
    assert steps[1]["status"] == "done"
    assert str(project.resolve()) in fake.requests[0]["body"]["messages"][0]["content"]


def test_an_agent_without_the_vault_cannot_read_it(db, vault) -> None:
    agent = make(db, abilities={"web": True})
    fake = FakeModel([[("call", "read_file", {"path": "Notes/plan.md"})], [("text", "No.")]])
    run = run_to_end(db, agent.id, "Read the plan", fake)
    assert "does not use the Vault" in fake.requests[0]["body"]["messages"][0]["content"]
    assert chat.transcript(db, run.session_id)[-1]["steps"][0]["status"] == "failed"
    assert "Ship the foundation" not in fake.requests[1]["body"]["messages"][-1]["content"]


def test_a_step_that_needs_an_ok_pauses_the_run_until_answered(db, vault, env, monkeypatch) -> None:
    seen: dict[str, Any] = {}
    real = chat.run_turn

    def spy(*args: Any, **kwargs: Any):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(agentrun.chat, "run_turn", spy)
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    agent = make(db, abilities={"vault_write": True})
    fake = FakeModel([[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Saved it.")]])
    run = agentrun.start(db, agent.id, "Save it outside", transport=fake.transport)
    waiting = wait_for(db, run.id, "needs_you")
    assert seen["confirm_timeout"] is None
    pending = json.loads(waiting.pending_json)
    assert pending["title"] == "Change files outside your Vault?" and "Elsewhere" in pending["detail"]
    need = agents.needs(db)[0]
    assert need["kind"] == "ok" and need["runId"] == run.id and need["title"] == pending["title"] and need["agentName"] == "Reporter"
    assert agents.to_dict(agent, running=agent.id in agents.running_ids(db))["running"] is True
    time.sleep(0.3)
    assert wait_for(db, run.id, "needs_you").status == "needs_you"
    agentrun.answer(db, run.id, True)
    assert agentrun.wait(run.id, 10)
    db.expire_all()
    done = db.get(AgentRun, run.id)
    assert done.status == "done" and done.pending_json is None
    assert (outside / "x.md").read_text() == "x"
    assert agents.needs(db) == []


def test_no_skips_the_step_and_the_run_goes_on(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    agent = make(db, abilities={"vault_write": True})
    fake = FakeModel([[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Left it.")]])
    run = agentrun.start(db, agent.id, "Save it outside", transport=fake.transport)
    wait_for(db, run.id, "needs_you")
    agentrun.answer(db, run.id, False)
    assert agentrun.wait(run.id, 10)
    db.expire_all()
    assert db.get(AgentRun, run.id).status == "done"
    assert not (outside / "x.md").exists()
    assert chat.transcript(db, run.session_id)[-1]["steps"][0]["status"] == "skipped"
    with pytest.raises(BadRequest):
        agentrun.answer(db, run.id, True)


def test_sending_mail_always_asks_even_in_auto(db, vault) -> None:
    db.add(MailAccount(name="Office", address="office@nordvik.example", host="127.0.0.1", username="office@nordvik.example"))
    db.commit()
    agent = make(db, abilities={"mail_send": True})
    fake = FakeModel([[("call", "mail_send", {"to": ["lena@nordvik.example"], "subject": "Q3", "body": "Soon."})], [("text", "Not sent.")]])
    run = agentrun.start(db, agent.id, "Send it", transport=fake.transport)
    waiting = wait_for(db, run.id, "needs_you")
    assert json.loads(waiting.pending_json)["title"] == "Send this email to 1 person?"
    agentrun.stop(db, run.id)
    assert agentrun.wait(run.id, 10)


def test_stop_while_waiting_for_an_ok(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    agent = make(db, abilities={"vault_write": True})
    fake = FakeModel([[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "More.")]])
    run = agentrun.start(db, agent.id, "Save it outside", transport=fake.transport)
    wait_for(db, run.id, "needs_you")
    agentrun.stop(db, run.id)
    assert agentrun.wait(run.id, 10)
    db.expire_all()
    stopped = db.get(AgentRun, run.id)
    assert stopped.status == "stopped" and stopped.pending_json is None
    assert not (outside / "x.md").exists()
    assert agents.needs(db) == []


def test_stop_ends_a_run_whose_model_does_not_answer(db, vault, monkeypatch) -> None:
    monkeypatch.setattr(agentrun, "STOP_GRACE", 0.1)

    async def hang(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(500)

    agent = make(db)
    run = agentrun.start(db, agent.id, "Think forever", transport=httpx.MockTransport(hang))
    time.sleep(0.2)
    agentrun.stop(db, run.id)
    assert agentrun.wait(run.id, 5)
    db.expire_all()
    assert db.get(AgentRun, run.id).status == "stopped"
    assert not chat.is_running(run.session_id)


def test_a_run_without_a_model_fails_and_says_why(db, env) -> None:
    agent = make(db)
    run = run_to_end(db, agent.id, "Go", FakeModel([[("text", "x")]]))
    assert run.status == "failed" and "Choose a model" in run.error


def test_an_agent_that_is_off_does_not_run(db, vault) -> None:
    agent = make(db, enabled=False)
    with pytest.raises(BadRequest):
        agentrun.start(db, agent.id, "Go")
    with pytest.raises(BadRequest):
        agentrun.start(db, make(db).id, "  ")


def test_runs_that_were_working_when_the_app_closed_are_interrupted(db, vault) -> None:
    agent = make(db)
    working = AgentRun(agent_id=agent.id, agent_name=agent.name, task="Old task", status="working", created_at=int(time.time() * 1000))
    waiting = AgentRun(agent_id=agent.id, agent_name=agent.name, task="Waiting task", status="needs_you",
                       pending_json=json.dumps({"id": "gone", "title": "Go ahead?"}), created_at=int(time.time() * 1000))
    db.add_all([working, waiting])
    db.commit()
    import app

    app._startup()
    db.expire_all()
    assert db.get(AgentRun, working.id).status == "interrupted"
    assert db.get(AgentRun, waiting.id).status == "interrupted" and db.get(AgentRun, waiting.id).pending_json is None
    kinds = [(n["kind"], n["task"]) for n in agents.needs(db)]
    assert ("interrupted", "Old task") in kinds and ("interrupted", "Waiting task") in kinds
    fake = FakeModel([[("text", "Done again.")]])
    again = agentrun.again(db, working.id, transport=fake.transport)
    assert agentrun.wait(again.id, 10)
    db.expire_all()
    assert db.get(AgentRun, again.id).status == "done" and db.get(AgentRun, again.id).task == "Old task"
    agentrun.dismiss(db, waiting.id)
    assert agents.needs(db) == []


def test_the_result_can_be_an_email_draft(db, vault) -> None:
    db.add(MailAccount(name="Office", address="office@nordvik.example", host="127.0.0.1", username="office@nordvik.example"))
    db.commit()
    agent = make(db, abilities={}, output={"kind": "draft", "to": ["lena@nordvik.example"]})
    run = run_to_end(db, agent.id, "Thank Lena for the numbers", FakeModel([[("text", "Hi Lena,\nThanks for the numbers.")]]))
    result = json.loads(run.result_json)
    assert result["draft"]["to"] == ["lena@nordvik.example"]
    draft = db.query(MailNewDraft).one()
    assert draft.subject == "Thank Lena for the numbers" and "Thanks for the numbers." in draft.body
    assert "lena@nordvik.example" in draft.to_json


def test_a_draft_without_mail_says_what_is_missing(db, vault) -> None:
    agent = make(db, abilities={}, output={"kind": "draft"})
    run = run_to_end(db, agent.id, "Write to the team", FakeModel([[("text", "Hello team.")]]))
    assert run.status == "done"
    assert "Add a mail account" in json.loads(run.result_json)["problem"]


def test_files_a_run_made_are_listed_with_the_run(db, vault) -> None:
    agent = make(db, abilities={"vault_write": True})
    fake = FakeModel([[("call", "write_file", {"path": "Reports/week.md", "content": "Week."})], [("text", "Wrote the report.")]])
    run = run_to_end(db, agent.id, "Write the report", fake)
    files = json.loads(run.result_json)["files"]
    assert [f["name"] for f in files] == ["week.md"]
    assert agents.runs_of(db, agent.id)[0]["result"]["files"][0]["name"] == "week.md"


def test_the_live_feed_replays_then_follows(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    agent = make(db, abilities={"vault_write": True})
    fake = FakeModel([[("text", "Working on it. "), ("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Done.")]])
    run = agentrun.start(db, agent.id, "Save it outside", transport=fake.transport)
    wait_for(db, run.id, "needs_you")
    live = agentrun.feed(run.id)

    async def watch() -> list[dict[str, Any]]:
        out = []
        async for event in live.follow():
            out.append(event)
            if event["type"] == "confirm":
                agentrun.answer(db, run.id, True)
        return out

    events = asyncio.run(watch())
    kinds = [e["type"] for e in events]
    assert kinds[0] == "start" and "confirm" in kinds and "confirmed" in kinds and kinds[-1] == "end"
    assert events[-1]["status"] == "done"
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Working on it. Done."
    assert agentrun.feed(run.id) is None


# Templates, import and export.


def test_templates_are_offered_when_what_they_need_is_set_up(db, vault) -> None:
    offered = {t["slug"]: t for t in agents.templates(db)}
    assert offered["weekly-summary"]["ready"] is True
    assert offered["inbox-digest"]["ready"] is False and offered["inbox-digest"]["setup"] == "Add a mail account in Settings, Mail."
    assert offered["meeting-prep"]["setup"] == "Add a calendar in Settings, Calendar."
    with pytest.raises(BadRequest):
        agents.from_template(db, "inbox-digest")
    agent = agents.from_template(db, "weekly-summary")
    data = agents.to_dict(agent)
    assert data["name"] == "Weekly summary" and data["output"]["kind"] == "note" and data["template"] == "weekly-summary"
    assert data["results"] == "A note in Vault/Agents/Weekly summary"


def test_export_and_import_keep_the_agent_but_not_this_computer(db, env) -> None:
    project = env["home"] / "Project"
    project.mkdir()
    agent = make(db, description="Writes reports.", instructions="Use tables.", abilities={"web": True, "vault_write": True},
                 folders=[str(project)], mode="ask", output={"kind": "draft", "to": ["lena@nordvik.example"]}, model=LOCAL)
    data = agents.export(agent)
    assert data["format"] == "project-athena-agent" and data["version"] == 1
    assert "folders" not in data and "to" not in data["output"]
    copy = agents.import_agent(db, json.loads(json.dumps(data)))
    out = agents.to_dict(copy)
    assert out["name"] == "Reporter 2" and out["instructions"] == "Use tables." and out["mode"] == "ask"
    assert out["abilities"]["web"] and out["abilities"]["vault_read"] and out["folders"] == []
    assert out["output"] == {"kind": "draft", "folder": "", "to": []} and out["model"]["model"] == "local-model"
    with pytest.raises(BadRequest):
        agents.import_agent(db, {"name": "x"})
    gone = agents.import_agent(db, {**data, "model": {**LOCAL, "endpointId": "missing"}})
    assert agents.to_dict(gone)["model"] is None


def test_duplicate_and_delete(db, vault) -> None:
    agent = make(db, instructions="Same.")
    copy = agents.duplicate(db, agent)
    assert copy.name == "Reporter copy" and copy.instructions == "Same."
    run = run_to_end(db, agent.id, "Go", FakeModel([[("text", "Ok")]]))
    agents.delete(db, agent)
    db.expire_all()
    assert db.get(AgentRun, run.id) is None and db.get(ChatSession, run.session_id) is None
    assert [a["name"] for a in agents.listing(db)] == ["Reporter copy"]


# The routes.


def test_the_routes(client, vault, monkeypatch) -> None:
    fake = FakeModel([[("text", "All done.")]])
    real = chat.run_turn

    def with_fake(*args: Any, **kwargs: Any):
        kwargs["transport"] = fake.transport
        return real(*args, **kwargs)

    monkeypatch.setattr(agentrun.chat, "run_turn", with_fake)
    made = client.post("/api/agents", json={}).json()["agent"]
    assert made["name"] == "New agent"
    patched = client.patch(f"/api/agents/{made['id']}", json={"name": "Helper", "abilities": {"web": True}})
    assert patched.status_code == 200 and patched.json()["agent"]["abilities"]["web"] is True
    assert client.patch(f"/api/agents/{made['id']}", json={"name": ""}).status_code == 400
    library = client.get("/api/agents").json()
    assert [a["name"] for a in library["agents"]] == ["Helper"] and library["needs"] == []
    assert {t["slug"] for t in library["templates"]} == {"weekly-summary", "inbox-digest", "meeting-prep"}
    assert library["abilities"][0]["key"] == "vault_read" and library["services"]["vault"] is True
    started = client.post(f"/api/agents/{made['id']}/run", json={"task": "Say hi"}).json()["run"]
    assert started["status"] == "working" and started["agentName"] == "Helper"
    assert agentrun.wait(started["id"], 10)
    detail = client.get(f"/api/agents/runs/{started['id']}").json()
    assert detail["run"]["status"] == "done" and detail["live"] is False
    assert detail["messages"][0]["text"] == "Say hi" and detail["messages"][-1]["text"] == "All done."
    stream = client.get(f"/api/agents/runs/{started['id']}/events")
    assert stream.text.strip() == 'data: {"type": "end", "status": ""}'
    assert client.get(f"/api/agents/{made['id']}").json()["runs"][0]["id"] == started["id"]
    exported = client.get(f"/api/agents/{made['id']}/export")
    assert "attachment" in exported.headers["content-disposition"] and exported.json()["name"] == "Helper"
    imported = client.post("/api/agents/import", json={"agent": exported.json()}).json()["agent"]
    assert imported["name"] == "Helper 2"
    assert client.post("/api/agents/import", json={"agent": {"name": "x"}}).status_code == 400
    assert client.post(f"/api/agents/{imported['id']}/duplicate").json()["agent"]["name"] == "Helper 2 copy"
    assert client.post("/api/agents", json={"template": "weekly-summary"}).json()["agent"]["name"] == "Weekly summary"
    assert client.post("/api/agents", json={"template": "inbox-digest"}).status_code == 400
    assert client.post(f"/api/agents/runs/{started['id']}/answer", json={"allow": True}).status_code == 400
    assert client.post(f"/api/agents/runs/{started['id']}/stop").json()["run"]["status"] == "done"
    assert client.delete(f"/api/agents/{made['id']}").json() == {"ok": True}
    assert client.get(f"/api/agents/{made['id']}").status_code == 404
    assert client.get("/api/agents/runs/nothing").status_code == 404


def test_a_result_note_is_named_after_the_tasks_first_sentence() -> None:
    from src import agents

    assert agents.note_title("Status report for the Falcon project. Also save it as Reports/Falcon status.md.") == \
        "Status report for the Falcon project"
    assert agents.note_title("What changed in the supplier contracts this quarter, and who owns each follow-up item?") == \
        "What changed in the supplier contracts this quarter, and"
    assert agents.note_title("") == "Run"


def test_a_run_shows_paths_inside_the_vault_as_vault_paths(db, vault) -> None:
    """A workflow step's task names its run folder in full for the model; people see Vault/..."""
    agent = make(db)
    task = f"Read Report.md in {vault}/Workflows/Notes to report/2026-11-28 04.33 and check it."
    row = AgentRun(agent_id=agent.id, agent_name=agent.name, task=task, status="done", created_at=int(time.time() * 1000))
    db.add(row)
    db.commit()
    assert agents.run_dict(row)["task"] == "Read Report.md in Vault/Workflows/Notes to report/2026-11-28 04.33 and check it."
    assert db.get(AgentRun, row.id).task == task, "the run keeps the full path its step was given"
    assert agents.shown_paths("C:\\Users\\example\\Vault\\Notes\\a.md", "C:\\Users\\example\\Vault") == "Vault/Notes\\a.md"
    assert agents.shown_paths(f"{vault}2/elsewhere.md", str(vault)) == f"{vault}2/elsewhere.md"
    assert agents.shown_paths("No paths here.", None) == "No paths here."


def test_the_run_view_shows_the_step_task_with_a_vault_path(client, db, vault) -> None:
    agent = make(db)
    session = chat.create_session(db, "Step")
    task = f"Read Report.md in {vault}/Workflows/Run and check it."
    chat._save(db, session.id, "user", task)
    row = AgentRun(agent_id=agent.id, agent_name=agent.name, task=task, status="done", session_id=session.id,
                   created_at=int(time.time() * 1000))
    db.add(row)
    db.commit()
    answer = client.get(f"/api/agents/runs/{row.id}").json()
    assert answer["run"]["task"] == "Read Report.md in Vault/Workflows/Run and check it."
    assert [m["text"] for m in answer["messages"] if m["role"] == "user"] == ["Read Report.md in Vault/Workflows/Run and check it."]
