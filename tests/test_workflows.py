"""Workflows: the graph and its problems, the engine (each link kind, send
back, pick one, for each task, Python steps, the OK pause, stop, interrupted
runs, the run folder), import and export, and the routes."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.database import AgentRun, WorkflowRun, set_pref
from core.exceptions import BadRequest, NotFound
from src import agentrun, agents, workflowrun, workflows
from tests.fakemodel import openai_body

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}


class StepModel:
    """A model that answers each workflow step from its own script, read from
    the step's name in the system prompt. A step's turns are used in order and
    the last one repeats."""

    def __init__(self, scripts: dict[str, list[list[tuple]]]) -> None:
        self.scripts = scripts
        self.seen: dict[str, list[dict[str, Any]]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        system = body["messages"][0]["content"]
        label = re.search(r'the step "([^"]+)"', system).group(1)
        asked = self.seen.setdefault(label, [])
        asked.append(body)
        turns = self.scripts[label]
        turn = turns[min(len(asked) - 1, len(turns) - 1)]
        return httpx.Response(200, content=openai_body(turn), headers={"content-type": "text/event-stream"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def prompts(self, label: str) -> list[str]:
        """What each run of a step was asked: its first user message."""
        out = []
        for body in self.seen.get(label, []):
            users = [m for m in body["messages"] if m["role"] == "user"]
            if len(users) == 1 and body["messages"][-1]["role"] == "user":
                out.append(users[0]["content"])
        return out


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


def agent(db, name: str, **fields: Any) -> str:
    return agents.create(db, {"name": name, **fields}).id


def step(node_id: str, agent_id: str = "", **fields: Any) -> dict[str, Any]:
    return {"id": node_id, "kind": "agent", "agentId": agent_id, "label": fields.pop("label", node_id.title()), "prompt": fields.pop("prompt", "{{request}}"), **fields}


def py(node_id: str, code: str, **fields: Any) -> dict[str, Any]:
    return {"id": node_id, "kind": "python", "label": fields.pop("label", node_id.title()), "code": code, **fields}


def flow(db, graph: dict[str, Any], name: str = "Weekly report"):
    return workflows.create(db, {"name": name, "graph": graph})


def run_to_end(db, flow_id: str, request: str, model: Any = None, timeout: float = 30) -> WorkflowRun:
    run = workflowrun.start(db, flow_id, request, transport=model.transport if model else None)
    assert workflowrun.wait(run.id, timeout), "the run did not end"
    db.expire_all()
    return db.get(WorkflowRun, run.id)


def steps_of(run: WorkflowRun) -> dict[str, dict[str, Any]]:
    return json.loads(run.steps_json)


def wait_for(db, run_id: str, status: str, timeout: float = 10.0) -> WorkflowRun:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        db.expire_all()
        run = db.get(WorkflowRun, run_id)
        if run.status == status:
            return run
        time.sleep(0.02)
    raise AssertionError(f"run is {db.get(WorkflowRun, run_id).status}, not {status}")


# The graph.


def test_saving_refuses_only_what_makes_no_sense(db) -> None:
    made = flow(db, {"nodes": [step("a"), step("b")], "edges": [{"from": "a", "to": "b"}]})
    with pytest.raises(BadRequest, match="circle"):
        workflows.update(db, made, {"graph": {"nodes": [step("a"), step("b")], "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}]}})
    with pytest.raises(BadRequest, match="not there"):
        workflows.update(db, made, {"graph": {"nodes": [step("a")], "edges": [{"from": "a", "to": "z"}]}})
    with pytest.raises(BadRequest, match="itself"):
        workflows.update(db, made, {"graph": {"nodes": [step("a")], "edges": [{"from": "a", "to": "a"}]}})
    with pytest.raises(BadRequest, match="same id"):
        workflows.update(db, made, {"graph": {"nodes": [step("a"), step("a")], "edges": []}})
    with pytest.raises(BadRequest):
        workflows.update(db, made, {"graph": {"nodes": [{"id": "bad id!"}], "edges": []}})
    # A half-done workflow saves; its problems are listed instead.
    workflows.update(db, made, {"graph": {"nodes": [step("a"), step("b"), py("c", "")], "edges": [{"from": "a", "to": "b"}],
                                          "layout": {"a": {"x": 10.6, "y": 20}, "gone": {"x": 1, "y": 1}, "b": {"x": "x", "y": 1}}}})
    graph = workflows.graph_of(made)
    assert graph["layout"] == {"a": {"x": 10, "y": 20}}
    assert graph["nodes"][2]["timeout"] == workflows.PYTHON_TIMEOUT
    texts = [p["text"] for p in workflows.problems(graph, workflows.agents_by_id(db))]
    assert texts == ["A needs an agent to do it.", "B needs an agent to do it.", "C needs Python code to run.", "C is not linked to anything yet."]


def test_problems_name_each_half_done_link(db) -> None:
    a = agent(db, "Reader")
    off = agent(db, "Sleeper", enabled=False)
    graph = workflows.validate({
        "nodes": [step("a", a, answer={"fields": {"kind": ["data", "words"]}}), step("b", a), step("c", off), step("d", a, prompt="Use {{nonsense}}"),
                  step("e", a)],
        "edges": [{"from": "a", "to": "b", "when": {"field": "kind", "is": ""}}, {"from": "a", "to": "c", "when": {"ok": True}},
                  {"from": "b", "to": "d"}, {"from": "c", "to": "e"}],
        "sendBack": [{"node": "b", "to": "d"}],
        "picks": [{"by": "b", "nodes": ["d"]}],
    })
    texts = [p["text"] for p in workflows.problems(graph, workflows.agents_by_id(db))]
    assert "C uses Sleeper, which is turned off." in texts
    assert "D has {{nonsense}} in What to do, which nothing fills." in texts
    assert "The link from A to B needs its case: pick the answer it goes on." in texts
    assert "The link from A to C needs its case: only a Python step succeeds or fails." in texts
    assert "B sends work back to a step that does not come before it." in texts
    assert "B picks from one step only. Draw Pick one to a second step." in texts
    two = workflows.validate({"nodes": [step("a", a), step("b", a), step("c", a), step("d", a)],
                              "edges": [{"from": "a", "to": "b"}, {"from": "c", "to": "d"}]})
    assert [p["text"] for p in workflows.problems(two, workflows.agents_by_id(db))] == ["The workflow is in two pieces. Link them with a Then."]
    box = workflows.validate({"nodes": [step("list", a), step("x", a), step("in", a)],
                              "edges": [{"from": "list", "to": "in"}, {"from": "x", "to": "in"}, {"from": "list", "to": "x"}],
                              "forEach": {"list": "list", "nodes": ["in"]}})
    assert any("only List and the steps in the box may link into it" in p["text"] for p in workflows.problems(box, workflows.agents_by_id(db)))
    assert workflows.problems(workflows.empty_graph(), {}) == [{"id": "", "text": "Add a first step with +."}]


def test_a_run_needs_a_workflow_without_problems_and_a_vault(db, env) -> None:
    made = flow(db, {"nodes": [step("a")], "edges": []})
    with pytest.raises(BadRequest, match="Fix this first: A needs an agent"):
        workflowrun.start(db, made.id, "Go")
    workflows.update(db, made, {"graph": {"nodes": [step("a", agent(db, "Reader"))], "edges": []}})
    with pytest.raises(BadRequest, match="Choose a Vault"):
        workflowrun.start(db, made.id, "Go")
    with pytest.raises(BadRequest, match="Say what"):
        workflowrun.start(db, made.id, "  ")
    workflows.update(db, made, {"enabled": False})
    with pytest.raises(BadRequest, match="Turn this workflow on"):
        workflowrun.start(db, made.id, "Go")


def test_reading_answers_and_filling_prompts() -> None:
    text, values = workflowrun.read_answer('It looks fine.\n\n```json\n{"decision": "Accept", "score": "7", "ok": "yes"}\n```',
                                           {"decision": ["accept", "again"], "score": "number", "ok": "boolean"})
    assert text == "It looks fine." and values == {"decision": "accept", "score": 7, "ok": True}
    text, values = workflowrun.read_answer("Two points are missing.\nNEXT: again: add the dates", {"decision": ["accept", "again"], "reason": "text"})
    assert values == {"decision": "again", "reason": "add the dates"}
    _text, values = workflowrun.read_answer("**kind**: data\nsomething else", {"kind": ["data", "words"]})
    assert values == {"kind": "data"}
    assert workflowrun.task_items({}, "Plan:\n- One\n2. Two\n* [ ] Three\nnot a task", 2) == ([{"title": "One", "brief": ""}, {"title": "Two", "brief": ""}], True)
    assert workflowrun.task_items({"tasks": [{"title": "A", "brief": "why"}, "B", ""]}, "", 10)[0] == [{"title": "A", "brief": "why"}, {"title": "B", "brief": ""}]
    filled = workflowrun.fill("Check this", request="The request", upstream=[("Reader", "Facts")], feedback="Fix it", folder="/v/run", item="Task one")
    assert filled == "Check this\n\n## The current task\nTask one\n\n## From Reader\nFacts\n\nFix it"
    assert workflowrun.fill("{{request}} in {{folder}} on {{date}}", request="Go", upstream=[], folder="/v/run", today="Friday") == "Go in /v/run on Friday"
    assert workflowrun.fill("Summarize", request="Go", upstream=[]) == "Go\n\nSummarize"


# Running.


def test_then_links_hand_answers_on_and_the_answer_is_saved_in_the_run_folder(db, vault) -> None:
    reader = agent(db, "Reader")
    writer = agent(db, "Writer")
    made = flow(db, {"nodes": [step("read", reader, label="Read the notes"), step("write", writer, label="Write it", prompt="Write a report.")],
                     "edges": [{"from": "read", "to": "write"}]})
    model = StepModel({"Read the notes": [[("text", "The plan is to ship the foundation.")]], "Write it": [[("text", "## Report\n\n\n\n\nShip it.")]]})
    run = run_to_end(db, made.id, "Sum up the plan", model)
    assert run.status == "done" and run.ended_at
    assert model.prompts("Read the notes") == ["Sum up the plan"]
    assert model.prompts("Write it") == ["Write a report.\n\n## From Read the notes\nThe plan is to ship the foundation."]
    system = model.seen["Write it"][0]["messages"][0]["content"]
    assert 'You are one step of the workflow "Weekly report"' in system and "This run has a folder of its own" in system
    assert re.fullmatch(r"Workflows/Weekly report/\d{4}-\d\d-\d\d \d\d\.\d\d", run.folder)
    result = json.loads(run.result_json)
    answer = vault / result["answer"]["rel"]
    assert answer.parent == vault / run.folder and answer.name == "Answer.md"
    assert answer.read_text(encoding="utf-8").startswith('---\nworkflow: "Weekly report"\nrequest: "Sum up the plan"\n') and "Ship it." in answer.read_text()
    assert "## Report\n\nShip it." in answer.read_text(encoding="utf-8"), "runs of blank lines are collapsed"
    states = steps_of(run)
    assert [states[n]["status"] for n in ("read", "write")] == ["done", "done"]
    step_runs = db.query(AgentRun).filter(AgentRun.workflow_run_id == run.id).all()
    assert {r.workflow_step for r in step_runs} == {"read", "write"} and all(r.status == "done" for r in step_runs)
    assert states["write"]["runId"] in {r.id for r in step_runs}
    assert workflows.get(db, made.id).last_run_at == run.ended_at
    assert workflows.runs_of(db, made.id)[0]["folder"]["display"] == f"Vault/{run.folder}"


def test_a_step_may_write_in_the_run_folder_but_not_the_vault_it_only_reads(db, vault) -> None:
    reader = agent(db, "Reader", abilities={"vault_read": True})
    made = flow(db, {"nodes": [step("a", reader, label="Save")], "edges": []})
    model = StepModel({"Save": [[("call", "write_file", {"path": "PLACEHOLDER", "content": "x"}), ("call", "write_file", {"path": "Notes/x.md", "content": "no"})],
                                [("text", "Saved.")]]})
    run = workflowrun.start(db, made.id, "Save a file", transport=model.transport)
    folder = vault / run.folder
    model.scripts["Save"][0][0] = ("call", "write_file", {"path": str(folder / "out.md"), "content": "x"})
    assert workflowrun.wait(run.id, 20)
    db.expire_all()
    assert db.get(WorkflowRun, run.id).status == "done"
    assert (folder / "out.md").read_text() == "x"
    assert not (vault / "Notes" / "x.md").exists()


def test_only_when_and_otherwise(db, vault) -> None:
    a = agent(db, "Sorter")
    made = flow(db, {"nodes": [step("sort", a, label="Sort", answer={"fields": {"kind": ["data", "words"]}}), step("data", a, label="Data"),
                               step("other", a, label="Other")],
                     "edges": [{"from": "sort", "to": "data", "when": {"field": "kind", "is": "data"}}, {"from": "sort", "to": "other", "when": {"otherwise": True}}]})
    model = StepModel({"Sort": [[("text", 'It is numbers.\n```json\n{"kind": "data"}\n```')]], "Data": [[("text", "Counted.")]], "Other": [[("text", "Read.")]]})
    run = run_to_end(db, made.id, "Sort this", model)
    states = steps_of(run)
    assert states["sort"]["fields"] == {"kind": "data"} and states["sort"]["answer"] == "It is numbers."
    assert states["data"]["status"] == "done" and states["other"]["status"] == "skipped" and states["other"]["note"] == "Not taken"
    assert "kind: one of: data, words" in model.seen["Sort"][0]["messages"][0]["content"]
    model = StepModel({"Sort": [[("text", '```json\n{"kind": "words"}\n```')]], "Data": [[("text", "Counted.")]], "Other": [[("text", "Read.")]]})
    states = steps_of(run_to_end(db, made.id, "Sort that", model))
    assert states["data"]["status"] == "skipped" and states["other"]["status"] == "done"


def test_python_steps_give_fields_make_files_and_go_on_when_they_fail(db, vault) -> None:
    a = agent(db, "Writer")
    code = ("import json\nfrom pathlib import Path\ngiven = json.load(open('workflow.json'))\n"
            "Path('count.txt').write_text(str(len(given['request'])))\nprint(json.dumps({'size': len(given['request']), 'big': False}))\n")
    made = flow(db, {"nodes": [py("count", code, label="Count", answer={"fields": {"size": "number", "big": "boolean"}}),
                               step("small", a, label="Small"), step("big", a, label="Big")],
                     "edges": [{"from": "count", "to": "small", "when": {"field": "big", "is": False}},
                               {"from": "count", "to": "big", "when": {"field": "big", "is": True}}]})
    model = StepModel({"Small": [[("text", "A small one.")]], "Big": [[("text", "A big one.")]]})
    run = run_to_end(db, made.id, "Hello", model)
    assert run.status == "done", run.error
    states = steps_of(run)
    assert states["count"]["fields"] == {"size": 5, "big": False} and states["count"]["python"]["exit"] == 0
    assert (vault / run.folder / "count.txt").read_text() == "5"
    assert states["count"]["files"][0]["display"] == f"Vault/{run.folder}/count.txt"
    assert not (vault / run.folder / "workflow.json").exists()
    assert states["small"]["status"] == "done" and states["big"]["status"] == "skipped"
    assert "## From Count\n{" in model.prompts("Small")[0]

    failing = flow(db, {"nodes": [py("check", "import sys\nprint('half')\nsys.exit('bad input')", label="Check"), step("fix", a, label="Fix"),
                                  step("ok", a, label="Fine")],
                        "edges": [{"from": "check", "to": "fix", "when": {"ok": False}}, {"from": "check", "to": "ok", "when": {"ok": True}}]}, name="Checks")
    model = StepModel({"Fix": [[("text", "Fixed.")]], "Fine": [[("text", "Fine.")]]})
    run = run_to_end(db, failing.id, "Go", model)
    states = steps_of(run)
    assert run.status == "done" and states["check"]["status"] == "failed" and states["check"]["error"] == "Python exit code 1: bad input"
    assert states["fix"]["status"] == "done" and states["ok"]["status"] == "skipped"

    alone = flow(db, {"nodes": [py("check", "raise SystemExit(3)", label="Check"), step("next", a, label="Next")],
                      "edges": [{"from": "check", "to": "next"}]}, name="Alone")
    run = run_to_end(db, alone.id, "Go", StepModel({"Next": [[("text", "x")]]}))
    assert run.status == "failed" and run.error == "Check failed: Python exit code 3"
    assert steps_of(run)["next"]["status"] == "waiting"


def test_a_python_step_reads_the_vault_files_it_lists_and_imports_a_script_from_them(db, vault) -> None:
    (vault / "Campaigns" / "Inputs").mkdir(parents=True)
    (vault / "Campaigns" / "Inputs" / "q2.csv").write_text("sku,units\nA,3\nB,4\n", encoding="utf-8")
    (vault / "Campaigns" / "Inputs" / ".hidden.txt").write_text("secret", encoding="utf-8")
    (vault / "Scripts").mkdir()
    (vault / "Scripts" / "units.py").write_text("import csv\ndef total(path):\n    return sum(int(r['units']) for r in csv.DictReader(open(path)))\n",
                                                encoding="utf-8")
    code = ("import json, os, sys\nsys.path.insert(0, 'vault/Scripts')\nimport units\n"
            "n = units.total('vault/Campaigns/Inputs/q2.csv')\n"
            "open('vault/Campaigns/Inputs/q2.csv', 'a').write('C,100\\n')\n"
            "open('total.txt', 'w').write(str(n))\n"
            "print(json.dumps({'total': n, 'hidden': os.path.exists('vault/Campaigns/Inputs/.hidden.txt')}))\n")
    made = flow(db, {"nodes": [py("sum", code, label="Sum", vaultFiles=["Vault/Campaigns/Inputs/", "Scripts\\units.py", "Scripts/units.py"],
                                  answer={"fields": {"total": "number", "hidden": "boolean"}})], "edges": []}, name="Totals")
    assert workflows.graph_of(made)["nodes"][0]["vaultFiles"] == ["Campaigns/Inputs", "Scripts/units.py"]
    run = run_to_end(db, made.id, "Add them up")
    assert run.status == "done", run.error
    states = steps_of(run)
    assert states["sum"]["fields"] == {"total": 7, "hidden": False}
    assert (vault / run.folder / "total.txt").read_text() == "7"
    assert [f["name"] for f in states["sum"]["files"]] == ["total.txt"], "the copies it changed are not saved"
    assert (vault / "Campaigns" / "Inputs" / "q2.csv").read_text() == "sku,units\nA,3\nB,4\n", "the Vault file itself is untouched"

    gone = flow(db, {"nodes": [py("sum", "print(1)", label="Sum", vaultFiles=["Campaigns/Missing"])], "edges": []}, name="Missing")
    run = run_to_end(db, gone.id, "Go")
    assert run.status == "failed" and run.error == "Sum failed: Vault/Campaigns/Missing is not in the Vault"


def test_vault_files_stay_inside_the_vault(db) -> None:
    for paths, message in ((["../Desktop"], "is not a path inside the Vault"), (["~/notes"], "is not a path inside the Vault"),
                           (["C:/Data"], "is not a path inside the Vault"), ([".obsidian/plugins"], "Obsidian's own folders cannot be read."),
                           ([f"F{n}" for n in range(21)], "at most 20 Vault folders or files.")):
        with pytest.raises(BadRequest) as caught:
            workflows.validate({"nodes": [py("p", "print(1)", label="P", vaultFiles=paths)], "edges": []})
        assert message in caught.value.message, paths


def test_a_python_step_has_a_time_limit(db, vault) -> None:
    made = flow(db, {"nodes": [py("slow", "import time\ntime.sleep(30)", label="Slow", timeout=1)], "edges": []})
    started = time.monotonic()
    run = run_to_end(db, made.id, "Wait")
    assert time.monotonic() - started < 15
    assert run.status == "failed" and "timed out after 5 s" in run.error


def test_send_back_redoes_the_work_until_accepted_or_out_of_tries(db, vault) -> None:
    writer = agent(db, "Writer")
    checker = agent(db, "Checker")
    graph = {"nodes": [step("write", writer, label="Write"), step("check", checker, label="Check"), step("send", writer, label="Send")],
             "edges": [{"from": "write", "to": "check"}, {"from": "check", "to": "send"}], "sendBack": [{"node": "check", "to": "write", "times": 2}]}
    made = flow(db, graph)
    model = StepModel({"Write": [[("text", "Draft one.")], [("text", "Draft two.")]],
                       "Check": [[("text", 'Missing dates.\n```json\n{"decision": "again", "reason": "add the dates"}\n```')],
                                 [("text", '```json\n{"decision": "accept"}\n```')]],
                       "Send": [[("text", "Sent.")]]})
    run = run_to_end(db, made.id, "Write the note", model)
    assert run.status == "done"
    assert len(model.prompts("Write")) == 2 and len(model.prompts("Check")) == 2 and len(model.prompts("Send")) == 1
    second = model.prompts("Write")[1]
    assert "## What to fix (from Check, try 2 of 3)\nadd the dates" in second and "## Your last answer\nDraft one." in second
    assert "## From Write\nDraft two." in model.prompts("Check")[1]
    system = model.seen["Check"][0]["messages"][0]["content"]
    assert "it goes back to Write to be redone" in system and "decision: one of: accept, again" in system
    states = steps_of(run)
    assert states["write"]["tries"] == 2 and states["check"]["tries"] == 2
    assert json.loads(run.result_json)["notes"] == []

    model = StepModel({"Write": [[("text", "Draft.")]], "Check": [[("text", "Still wrong.\nNEXT: again: more detail")]], "Send": [[("text", "Sent.")]]})
    run = run_to_end(db, made.id, "Write it again", model)
    assert run.status == "done"
    assert len(model.prompts("Write")) == 3 and len(model.prompts("Check")) == 3
    assert json.loads(run.result_json)["notes"] == ["Check did not accept the work after 3 tries: more detail"]
    assert steps_of(run)["check"]["note"] == "Not accepted after the last try"


def test_pick_one_runs_only_the_step_it_picks(db, vault) -> None:
    a = agent(db, "Router")
    made = flow(db, {"nodes": [step("route", a, label="Route"), step("sales", a, label="Sales"), step("support", a, label="Support")],
                     "edges": [{"from": "route", "to": "sales"}, {"from": "route", "to": "support"}],
                     "picks": [{"by": "route", "nodes": ["sales", "support"]}]})
    model = StepModel({"Route": [[("text", 'A refund question.\n```json\n{"pick": "Support"}\n```')]], "Sales": [[("text", "x")]], "Support": [[("text", "Refunded.")]]})
    run = run_to_end(db, made.id, "A customer wants a refund", model)
    states = steps_of(run)
    assert states["support"]["status"] == "done" and states["sales"]["status"] == "skipped" and states["sales"]["note"] == "Not picked"
    assert states["route"]["note"] == "Picked Support"
    assert "pick: one of: Sales, Support" in model.seen["Route"][0]["messages"][0]["content"]
    model = StepModel({"Route": [[("text", "No idea.")]], "Sales": [[("text", "Sold.")]], "Support": [[("text", "x")]]})
    run = run_to_end(db, made.id, "Something", model)
    assert steps_of(run)["sales"]["status"] == "done"
    assert json.loads(run.result_json)["notes"] == ["Route gave no clear pick, so it went on with Sales."]


def test_for_each_task_runs_the_box_once_per_task(db, vault) -> None:
    doer = agent(db, "Doer")
    made = flow(db, {"nodes": [py("list", "import json\nprint(json.dumps({'tasks': ['North', 'South', {'title': 'East', 'brief': 'Only Q3'}]}))", label="List"),
                               step("do", doer, label="Do", prompt="Report on {{item}}."), step("sum", doer, label="Sum up", prompt="Sum up.")],
                     "edges": [{"from": "list", "to": "do"}, {"from": "do", "to": "sum"}],
                     "forEach": {"list": "list", "nodes": ["do"], "most": 5}})
    model = StepModel({"Do": [[("text", "North is up.")], [("text", "South is flat.")], [("text", "East is down.")]], "Sum up": [[("text", "Mixed.")]]})
    run = run_to_end(db, made.id, "Regions", model)
    assert run.status == "done", run.error
    asked = model.prompts("Do")
    assert asked[0] == "Report on North.\n\n## From List\nNorth" and asked[2] == "Report on East.\n\n## From List\nEast\n\nOnly Q3"
    tasks = json.loads(run.tasks_json)
    assert [(t["title"], t["status"]) for t in tasks] == [("North", "done"), ("South", "done"), ("East", "done")]
    assert tasks[1]["answers"] == {"do": "South is flat."}
    summed = model.prompts("Sum up")[0]
    assert "## Task 1: North\nNorth is up." in summed and "## Task 3: East\nEast is down." in summed
    states = steps_of(run)
    assert states["do"]["note"] == "Ran for 3 of 3 tasks" and "task" not in states["do"] and len(states["do"]["runs"]) == 3

    empty = flow(db, {"nodes": [py("list", "print('nothing to do')", label="List"), step("do", doer, label="Do"), step("sum", doer, label="Sum up")],
                      "edges": [{"from": "list", "to": "do"}, {"from": "do", "to": "sum"}], "forEach": {"list": "list", "nodes": ["do"]}}, name="Empty")
    run = run_to_end(db, empty.id, "Nothing", StepModel({"Do": [[("text", "x")]], "Sum up": [[("text", "Nothing done.")]]}))
    states = steps_of(run)
    assert states["do"]["note"] == "The list had no tasks" and states["sum"]["status"] == "done"


def test_an_ok_pauses_the_workflow_under_needs_you_until_answered(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    writer = agent(db, "Writer", abilities={"vault_write": True})
    made = flow(db, {"nodes": [step("save", writer, label="Save it"), step("after", writer, label="After")], "edges": [{"from": "save", "to": "after"}]})
    model = StepModel({"Save it": [[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Saved.")]], "After": [[("text", "Done.")]]})
    run = workflowrun.start(db, made.id, "Save outside", transport=model.transport)
    waiting = wait_for(db, run.id, "needs_you")
    state = steps_of(waiting)["save"]
    assert state["status"] == "needs_you" and state["ask"] == "Change files outside your Vault?"
    need = next(n for n in agents.needs(db) if n.get("workflowRunId") == run.id)
    assert need["kind"] == "ok" and need["workflowName"] == "Weekly report" and need["step"] == "Save it" and need["runId"] == state["runId"]
    agentrun.answer(db, state["runId"], True)
    assert workflowrun.wait(run.id, 20)
    db.expire_all()
    done = db.get(WorkflowRun, run.id)
    assert done.status == "done" and (outside / "x.md").read_text() == "x"
    assert steps_of(done)["after"]["status"] == "done"
    assert agents.needs(db) == []


def test_stop_while_a_step_waits_for_an_ok(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    writer = agent(db, "Writer", abilities={"vault_write": True})
    made = flow(db, {"nodes": [step("save", writer, label="Save it"), step("after", writer, label="After")], "edges": [{"from": "save", "to": "after"}]})
    model = StepModel({"Save it": [[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})]], "After": [[("text", "x")]]})
    run = workflowrun.start(db, made.id, "Save outside", transport=model.transport)
    wait_for(db, run.id, "needs_you")
    workflowrun.stop(db, run.id)
    assert workflowrun.wait(run.id, 15)
    db.expire_all()
    stopped = db.get(WorkflowRun, run.id)
    states = steps_of(stopped)
    assert stopped.status == "stopped" and states["save"]["status"] == "stopped" and states["after"]["status"] == "waiting"
    assert db.get(AgentRun, states["save"]["runId"]).status == "stopped"
    assert not (outside / "x.md").exists() and agents.needs(db) == []
    assert workflowrun.stop(db, run.id).status == "stopped"


def test_stop_ends_a_python_step_and_several_runs_go_at_once(db, vault) -> None:
    made = flow(db, {"nodes": [py("slow", "import time\ntime.sleep(20)", label="Slow")], "edges": []})
    first = workflowrun.start(db, made.id, "One")
    second = workflowrun.start(db, made.id, "Two")
    assert first.folder != second.folder
    time.sleep(0.5)
    assert workflowrun.is_live(first.id) and workflowrun.is_live(second.id)
    assert workflows.listing(db)[0]["running"] is True
    started = time.monotonic()
    workflowrun.stop(db, first.id)
    workflowrun.stop(db, second.id)
    assert workflowrun.wait(first.id, 10) and workflowrun.wait(second.id, 10)
    assert time.monotonic() - started < 8
    db.expire_all()
    assert db.get(WorkflowRun, first.id).status == "stopped" and db.get(WorkflowRun, second.id).status == "stopped"


def test_the_run_folder_gets_a_number_when_the_minute_is_taken(tmp_path) -> None:
    import datetime as dt

    when = dt.datetime(2026, 11, 27, 9, 5)
    first = workflowrun.run_folder(tmp_path, "Weekly: report?", when)
    assert first == tmp_path / "Workflows" / "Weekly report" / "2026-11-27 09.05"
    first.mkdir(parents=True)
    assert workflowrun.run_folder(tmp_path, "Weekly: report?", when).name == "2026-11-27 09.05 2"


def test_runs_that_were_working_when_the_app_closed_are_interrupted(db, vault) -> None:
    a = agent(db, "Reader")
    made = flow(db, {"nodes": [step("a", a, label="Read")], "edges": []})
    old = WorkflowRun(id="oldrun", workflow_id=made.id, workflow_name=made.name, request="Old request", status="working", created_at=int(time.time() * 1000),
                      steps_json=json.dumps({"a": {"status": "working", "label": "Read"}}))
    db.add(old)
    stray = AgentRun(agent_id=a, agent_name="Reader", task="Step", status="working", workflow_run_id=old.id, workflow_step="a", created_at=int(time.time() * 1000))
    db.add(stray)
    db.commit()
    import app

    app._startup()
    db.expire_all()
    run = db.get(WorkflowRun, old.id)
    assert run.status == "interrupted" and steps_of(run)["a"]["status"] == "stopped" and "closed" in run.error
    needs = agents.needs(db)
    assert [(n["kind"], n.get("workflowRunId"), n["task"]) for n in needs] == [("interrupted", old.id, "Old request")]
    again = workflowrun.again(db, old.id, transport=StepModel({"Read": [[("text", "Read it.")]]}).transport)
    assert workflowrun.wait(again.id, 20)
    db.expire_all()
    assert db.get(WorkflowRun, again.id).status == "done" and db.get(WorkflowRun, again.id).request == "Old request"
    assert agents.needs(db) == []


# Library, examples, import and export.


def test_the_library_lists_starred_first_then_the_last_run(db) -> None:
    old = flow(db, workflows.empty_graph(), name="Old")
    recent = flow(db, workflows.empty_graph(), name="Recent")
    star = workflows.create(db, {"name": "Starred", "starred": True})
    old.last_run_at, recent.last_run_at = 1000, 5000
    db.commit()
    assert [f["name"] for f in workflows.listing(db)] == [star.name, recent.name, old.name]
    copy = workflows.duplicate(db, recent)
    assert copy.name == "Recent copy" and copy.graph_json == recent.graph_json
    assert workflows.create(db).name == "New workflow"
    assert workflows.create(db).name == "New workflow 2"


def test_the_example_makes_its_agents_once(db, vault) -> None:
    offered = {e["slug"]: e for e in workflows.examples(db)}
    assert offered["notes-to-report"]["ready"] is True
    first = workflows.from_example(db, "notes-to-report")
    second = workflows.from_example(db, "notes-to-report")
    data = workflows.to_dict(first, known=workflows.agents_by_id(db))
    assert data["name"] == "Notes to report" and data["problems"] == [] and data["template"] == "notes-to-report"
    assert second.name == "Notes to report 2"
    assert sorted(a["name"] for a in agents.listing(db)) == ["Note reader", "Report checker", "Report writer"]
    assert data["graph"]["sendBack"] == [{"node": "check", "to": "write", "times": 2}]


@pytest.mark.parametrize("slug", [e["slug"] for e in workflows.EXAMPLES])
def test_every_template_builds_without_things_to_fix_and_makes_its_agents_once(db, vault, monkeypatch, slug) -> None:
    monkeypatch.setattr(agents, "services", lambda db: {"vault": True, "mail": True, "calendar": True})
    template = next(e for e in workflows.EXAMPLES if e["slug"] == slug)
    first = workflows.from_example(db, slug)
    made = sorted(a["name"] for a in agents.listing(db))
    second = workflows.from_example(db, slug)
    assert sorted(a["name"] for a in agents.listing(db)) == made
    data = workflows.to_dict(first, known=workflows.agents_by_id(db))
    graph = data["graph"]
    assert data["problems"] == [] and data["template"] == slug and second.name == f"{template['name']} 2"
    assert len(graph["nodes"]) == len(template["steps"]) and set(graph["layout"]) == {n["id"] for n in graph["nodes"]}
    assert all(n["kind"] == "agent" and n["agentId"] for n in graph["nodes"])
    assert set(template["needs"]) <= {"vault", "mail", "calendar", "web"} and "vault" in template["needs"]
    known = workflows.agents_by_id(db)
    for node in graph["nodes"]:
        tools = agents.tools_for(agents.abilities_of(known[node["agentId"]]))
        named = set(re.findall(r"\b(?:vault_search|list_files|calendar_agenda|calendar_search|mail_search|mail_read|mail_draft|web_search|web_fetch)\b",
                               known[node["agentId"]].instructions))
        assert named <= set(tools), f"{node['label']} names tools it does not have: {named - set(tools)}"
        assert "mail_send" not in tools
    for back in graph.get("sendBack") or []:
        check = next(n for n in graph["nodes"] if n["id"] == back["node"])
        assert check["answer"]["fields"]["decision"] == ["accept", "again"] and back["times"] == 2


def test_the_templates_and_what_each_needs(db, vault, monkeypatch) -> None:
    offered = {e["slug"]: e for e in workflows.examples(db)}
    assert list(offered) == ["notes-to-report", "meeting-prep", "inbox-digest", "draft-replies", "research-brief", "daily-plan"]
    assert offered["notes-to-report"]["steps"] == ["Read", "Write", "Check"]
    assert [n["key"] for n in offered["meeting-prep"]["needs"]] == ["calendar", "vault"]
    assert offered["notes-to-report"]["ready"] is True and offered["research-brief"]["ready"] is True
    assert offered["inbox-digest"] == {**offered["inbox-digest"], "ready": False, "setup": "Add a mail account in Settings, Mail."}
    assert offered["inbox-digest"]["needs"] == [{"key": "mail", "label": "Mail", "ready": False}, {"key": "vault", "label": "Vault", "ready": True}]
    assert offered["daily-plan"]["setup"] == "Add a calendar in Settings, Calendar."
    with pytest.raises(BadRequest, match="Add a mail account in Settings, Mail."):
        workflows.from_example(db, "draft-replies")
    meeting = next(e for e in workflows.EXAMPLES if e["slug"] == "meeting-prep")["graph"]
    assert meeting["forEach"] == {"list": "list", "nodes": ["find", "write"], "most": 10}
    drafts = next(e for e in workflows.EXAMPLES if e["slug"] == "draft-replies")["graph"]
    assert drafts["forEach"]["list"] == "find" and "mail_draft" in drafts["nodes"][1]["prompt"]
    # The web: off when Web is off in the chat, or the network is this computer only (unless SearXNG is on this computer).
    set_pref(db, "chatWeb", False)
    db.commit()
    assert workflows.services(db)["web"] is False
    assert {e["slug"]: e for e in workflows.examples(db)}["research-brief"]["setup"] == "Turn on Web in a chat."
    set_pref(db, "chatWeb", True)
    set_pref(db, "networkPolicy", "loopback")
    db.commit()
    assert workflows.web_reason(db) == "Turn off This computer only in Settings, Privacy."
    with pytest.raises(BadRequest, match="This computer only"):
        workflows.from_example(db, "research-brief")
    set_pref(db, "searchEngine", "searxng")
    set_pref(db, "searxngUrl", "http://127.0.0.1:8888")
    db.commit()
    assert workflows.services(db)["web"] is True
    with pytest.raises(NotFound):
        workflows.from_example(db, "nothing")


def test_export_and_import_bring_the_agents_along(db, vault) -> None:
    reader = agent(db, "Reader", instructions="Read carefully.", abilities={"web": True})
    made = flow(db, {"nodes": [step("a", reader, label="Read"), py("b", "print(1)", label="Count")], "edges": [{"from": "a", "to": "b"}],
                     "layout": {"a": {"x": 1, "y": 2}}}, name="Shared")
    data = json.loads(json.dumps(workflows.export(db, made)))
    assert data["format"] == "project-athena-workflow" and data["version"] == 2
    assert "agentId" not in data["graph"]["nodes"][0] and data["graph"]["nodes"][0]["agentName"] == "Reader"
    assert [a["name"] for a in data["agents"]] == ["Reader"] and "folders" not in data["agents"][0]
    same = workflows.import_workflow(db, data)
    assert workflows.graph_of(same)["nodes"][0]["agentId"] == reader and same.name == "Shared 2"
    agents.delete(db, agents.get(db, reader))
    fresh = workflows.import_workflow(db, data)
    made_agent = agents.get(db, workflows.graph_of(fresh)["nodes"][0]["agentId"])
    assert made_agent.name == "Reader" and made_agent.instructions == "Read carefully."
    assert workflows.graph_of(fresh)["layout"] == {"a": {"x": 1, "y": 2}}
    with pytest.raises(BadRequest):
        workflows.import_workflow(db, {"name": "x"})
    with pytest.raises(BadRequest):
        workflows.import_workflow(db, {**data, "version": 9})


def test_delete_keeps_what_runs_made(db, vault) -> None:
    a = agent(db, "Reader")
    made = flow(db, {"nodes": [step("a", a, label="Read")], "edges": []})
    run = run_to_end(db, made.id, "Go", StepModel({"Read": [[("text", "Read.")]]}))
    workflows.delete(db, made)
    db.expire_all()
    assert db.get(WorkflowRun, run.id) is None
    assert (vault / run.folder / "Answer.md").exists()
    assert db.query(AgentRun).filter(AgentRun.workflow_run_id == run.id).count() == 1


# The routes.


def test_the_routes(client, vault, monkeypatch) -> None:
    model = StepModel({"Read": [[("text", "All read.")]]})
    real = agentrun.start

    def with_model(*args: Any, **kwargs: Any):
        kwargs["transport"] = model.transport
        return real(*args, **kwargs)

    monkeypatch.setattr(workflowrun.agentrun, "start", with_model)
    reader = client.post("/api/agents", json={"name": "Reader"}).json()["agent"]
    made = client.post("/api/workflows", json={}).json()["workflow"]
    assert made["name"] == "New workflow" and made["problems"] == [{"id": "", "text": "Add a first step with +."}]
    graph = {"nodes": [step("a", reader["id"], label="Read")], "edges": [], "layout": {"a": {"x": 100, "y": 80}}}
    saved = client.patch(f"/api/workflows/{made['id']}", json={"name": "Reading", "graph": graph}).json()["workflow"]
    assert saved["name"] == "Reading" and saved["problems"] == [] and saved["graph"]["layout"] == {"a": {"x": 100, "y": 80}}
    bad = client.patch(f"/api/workflows/{made['id']}", json={"graph": {"nodes": [step("a")], "edges": [{"from": "a", "to": "a"}]}})
    assert bad.status_code == 400
    library = client.get("/api/workflows").json()
    assert [f["name"] for f in library["workflows"]] == ["Reading"] and library["needs"] == []
    assert library["examples"][0]["slug"] == "notes-to-report" and library["inserts"]["request"] == "The request"
    assert library["examples"][0]["steps"] == ["Read", "Write", "Check"] and library["services"]["web"] is True
    assert len(library["examples"]) == 6 and library["examples"][2]["ready"] is False
    started = client.post(f"/api/workflows/{made['id']}/run", json={"request": "Read the plan"}).json()["run"]
    assert started["status"] == "working" and started["steps"]["a"]["status"] == "waiting"
    assert workflowrun.wait(started["id"], 20)
    detail = client.get(f"/api/workflows/runs/{started['id']}").json()
    assert detail["run"]["status"] == "done" and detail["live"] is False and detail["run"]["result"]["text"] == "All read."
    assert detail["stepRuns"][0]["step"] == "a" and detail["stepRuns"][0]["status"] == "done"
    assert client.get(f"/api/workflows/{made['id']}").json()["runs"][0]["id"] == started["id"]
    assert client.post(f"/api/workflows/{made['id']}/run", json={"request": ""}).status_code == 400
    exported = client.get(f"/api/workflows/{made['id']}/export")
    assert "attachment" in exported.headers["content-disposition"] and exported.json()["name"] == "Reading"
    imported = client.post("/api/workflows/import", json={"workflow": exported.json()}).json()["workflow"]
    assert imported["name"] == "Reading 2"
    assert client.post(f"/api/workflows/{imported['id']}/duplicate").json()["workflow"]["name"] == "Reading 2 copy"
    assert client.post("/api/workflows", json={"example": "notes-to-report"}).json()["workflow"]["name"] == "Notes to report"
    assert client.post(f"/api/workflows/runs/{started['id']}/stop").json()["run"]["status"] == "done"
    again = client.post(f"/api/workflows/runs/{started['id']}/again").json()["run"]
    assert workflowrun.wait(again["id"], 20)
    assert client.post(f"/api/workflows/runs/{again['id']}/dismiss").json() == {"ok": True}
    assert client.delete(f"/api/workflows/{made['id']}").json() == {"ok": True}
    assert client.get(f"/api/workflows/{made['id']}").status_code == 404
    assert client.get("/api/workflows/runs/nothing").status_code == 404
