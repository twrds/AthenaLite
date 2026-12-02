"""Running workflows: the steps of src/workflows.py, one after another.

Steps run in stage order (src/workflows.py `order`), one at a time, so a
local model serves one step at a time and a run reads the same every time.
Several workflow runs go at once, each a task on the agent runner's loop
(src/agentrun.py), so no window is needed.

A step runs when nothing links into it (it is handed the request) or when
at least one link into it was taken; otherwise it is skipped. A link is
taken when its step is done and its case holds: always for Then, the answer
field's word for Only when, "otherwise" when no other case from that step
held, and for a Python step whether it succeeded or failed. A Python step
that fails goes on only along a "failed" link; any other failure ends the
run as failed.

An agent step is a 5a agent run (`agentrun.start(..., workflow=...)`): its
prompt is the step's "What to do" with the request, the previous answers,
feedback, the run folder, today's date and the current task filled in; it
may read and write in the run folder; and an OK it asks for pauses the
workflow under Needs you until it is answered. A Python step runs in the
contained sandbox with the run folder copied in and `workflow.json` beside
it, and the Vault folders and files it lists (`vaultFiles`) copied under
`vault/` with their Vault paths, to read or import; files it makes go back
into the run folder (never its copies under vault/), and a JSON object it
prints gives its answer fields.

Send back: when a checking step's `decision` is "again", the work goes back
to the step named, with what to fix, and every step between runs again; after
the last try the work goes on and the run says it was not accepted. Pick one:
the chooser's `pick` names the step that runs; the others are not picked. For
each task: the list step's `tasks` (or the lines of its answer) is the list,
and the steps in the box run once per task, one task at a time.

Each run has a folder in the Vault, `Workflows/<name>/<date time>/`, and its
final answer is saved there as Answer.md. Stop, Run again and interrupted
after a restart behave as for agents.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import config as appconfig
from core import database as dbm
from core.database import AgentRun, Workflow, WorkflowRun, new_id, now_ms
from core.exceptions import AthenaError, BadRequest
from src import agentrun, agents, chat, workflows

log = logging.getLogger("athena.workflowrun")

#: How much of one earlier answer a step is handed, and of all of them.
UPSTREAM_LIMIT = 6_000
#: Files of the run folder copied in for a Python step: each, and in all.
COPY_FILE_LIMIT = 20 * 1024 * 1024
COPY_TOTAL_LIMIT = 100 * 1024 * 1024
COPY_COUNT_LIMIT = 500
INPUT_FILE = "workflow.json"

_live: dict[str, _Walk] = {}
_ended: dict[str, threading.Event] = {}
_stopping: set[str] = set()


def _inside(path: Path, root: Path) -> bool:
    """Whether a path, links followed, is inside `root`."""
    real, top = path.resolve(), root.resolve()
    return real == top or top in real.parents


class _Failed(Exception):
    pass


class _Stopped(Exception):
    pass


def is_live(run_id: str) -> bool:
    return run_id in _live


def wait(run_id: str, timeout: float = 30.0) -> bool:
    """Block until a run ends. For tests and the command line."""
    ended = _ended.get(run_id)
    return True if ended is None else ended.wait(timeout)


# Answers: the fields a step reports.


def as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value if value is not None else "").strip().lower()
    if text in ("true", "yes", "y", "1", "on"):
        return True
    if text in ("false", "no", "n", "0", "off"):
        return False
    return None


def _coerce(kind: Any, value: Any) -> Any:
    if isinstance(kind, list):
        text = str(value if value is not None else "").strip().lower()
        exact = next((w for w in kind if w.lower() == text), None)
        if exact is not None:
            return exact
        inside = [w for w in kind if re.search(rf"\b{re.escape(w.lower())}\b", text)]
        return inside[0] if len(inside) == 1 else None
    if kind == "number":
        try:
            number = float(str(value).replace(",", "").strip())
        except (TypeError, ValueError):
            return None
        return int(number) if number.is_integer() else number
    if kind == "boolean":
        return as_bool(value)
    if kind == "list":
        if isinstance(value, list):
            return value
        return None
    return "" if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_NEXT = re.compile(r"^\W*NEXT\W*:\W*(done|accept|again)\b\W*(.*)$", re.I)


def _json_object(text: str) -> tuple[dict[str, Any] | None, str]:
    """The last JSON object in a text (fenced, or the whole text, or its last
    line), and the text without it."""
    fenced = list(_FENCE.finditer(text))
    for match in reversed(fenced):
        try:
            value = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(value, dict):
            return value, (text[: match.start()] + text[match.end():]).strip()
    body = text.strip()
    for candidate in (body, body.splitlines()[-1] if body else ""):
        if candidate.startswith("{") and candidate.endswith("}"):
            try:
                value = json.loads(candidate)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value, body[: len(body) - len(candidate)].strip() if candidate != body else ""
    return None, text.strip()


def read_answer(text: str, fields: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(the answer for the next step, the fields found). Fields come from a
    JSON block at the end, else from `name: value` lines; a `NEXT: again:
    reason` line counts as a decision."""
    text = text or ""
    found, rest = _json_object(text)
    raw: dict[str, Any] = dict(found or {})
    if found is None:
        rest = text.strip()
        for name in fields:
            pattern = re.compile(rf"^\W*{re.escape(name)}\W*[:=]\s*(.+)$", re.I | re.M)
            hits = pattern.findall(text)
            if hits:
                raw[name] = hits[-1].strip().strip("*_`\"' ")
    if workflows.DECISION in fields and not raw.get(workflows.DECISION):
        for line in reversed(text.strip().splitlines()[-8:]):
            match = _NEXT.match(line.strip())
            if match:
                raw[workflows.DECISION] = "again" if match.group(1).lower() == "again" else "accept"
                raw.setdefault("reason", match.group(2).strip(" :-"))
                break
    values: dict[str, Any] = {}
    for name, value in raw.items():
        kind = fields.get(name, "text")
        coerced = _coerce(kind, value)
        if coerced is not None:
            values[name] = coerced
    return (rest or text.strip()), values


def task_items(fields: dict[str, Any], answer: str, most: int) -> tuple[list[dict[str, str]], bool]:
    """The tasks a list step wrote: its `tasks` field, else the list lines of its answer.
    Returns (tasks, whether the list was cut at `most`)."""
    raw = fields.get("tasks")
    items: list[dict[str, str]] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                title = str(entry.get("title") or entry.get("name") or entry.get("task") or "").strip()
                brief = str(entry.get("brief") or entry.get("detail") or "").strip()
            else:
                title, brief = str(entry or "").strip(), ""
            if title:
                items.append({"title": " ".join(title.split())[:200], "brief": brief[:2000]})
    else:
        for line in (answer or "").splitlines():
            match = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.+)$", line)
            if match and match.group(1).strip():
                items.append({"title": " ".join(match.group(1).split())[:200], "brief": ""})
    return items[:most], len(items) > most


# The prompt a step is given.


def fill(template: str, *, request: str, upstream: list[tuple[str, str]], feedback: str = "", folder: str = "",
         item: str = "", today: str = "") -> str:
    """What to do, with its inserts filled. The previous answers are handed
    over even when the text leaves them out, so is the request when nothing
    else is, and so are feedback and the current task."""
    sections = "\n\n".join(f"## From {label}\n{(answer or '').strip()[:UPSTREAM_LIMIT] or '(no answer)'}" for label, answer in upstream)
    text = template or "{{request}}"
    has = {name: bool(re.search(r"\{\{\s*" + name + r"\s*\}\}", text)) for name in workflows.INSERTS}
    values = {"request": request, "previous": sections, "feedback": feedback, "folder": folder, "date": today, "item": item}
    text = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: str(values.get(m.group(1), m.group(0))), text)
    if not has["request"] and not sections:
        text = f"{request}\n\n{text}" if text.strip() and text.strip() != request.strip() else request
    if item and not has["item"]:
        text = f"{text}\n\n## The current task\n{item}"
    if sections and not has["previous"]:
        text = f"{text}\n\n{sections}"
    if feedback and not has["feedback"]:
        text = f"{text}\n\n{feedback}"
    return text.strip()


def _example_value(kind: Any) -> Any:
    if isinstance(kind, list):
        return kind[0] if kind else ""
    return {"number": 0, "boolean": True, "list": ["First task", "Second task"]}.get(kind, "...")


def _kind_words(kind: Any) -> str:
    if isinstance(kind, list):
        return "one of: " + ", ".join(kind)
    return {"number": "a number", "boolean": "true or false", "list": "a list of short task titles"}.get(kind, "text")


def fields_note(fields: dict[str, Any]) -> str:
    if not fields:
        return ""
    example = json.dumps({name: _example_value(kind) for name, kind in fields.items()}, ensure_ascii=False, indent=2)
    lines = "\n".join(f"- {name}: {_kind_words(kind)}" for name, kind in fields.items())
    return f"When you are done, end your answer with a JSON block holding these fields:\n{lines}\n```json\n{example}\n```"


# Starting, stopping.


def _runner_loop() -> asyncio.AbstractEventLoop:
    return agentrun._runner_loop()


def run_folder(vault: Path, name: str, when: dt.datetime) -> Path:
    base = vault / "Workflows" / (agents.safe_name(name) or "Workflow")
    target = base / f"{when:%Y-%m-%d %H.%M}"
    number = 2
    while target.exists():
        target = base / f"{when:%Y-%m-%d %H.%M} {number}"
        number += 1
    return target


def start(db: Session, flow_id: str, request: str, *, transport: Any = None, started_by: str = "person",
          chat_id: str | None = None) -> WorkflowRun:
    """Start a run. `started_by` is "person" for Run; stage 5c passes its own
    word for schedules and event triggers. `chat_id` is the chat whose
    message named the workflow (src/chat.py)."""
    flow = workflows.get(db, flow_id)
    if flow.enabled is False:
        raise BadRequest("Turn this workflow on to run it.")
    request = str(request or "").strip()[: workflows.REQUEST_LIMIT]
    if not request:
        raise BadRequest("Say what it should work on.")
    graph = workflows.graph_of(flow)
    found = workflows.problems(graph, workflows.agents_by_id(db))
    if found:
        raise BadRequest(f"Fix this first: {found[0]['text']}")
    vault = workflows.vault_path(db)
    if vault is None:
        raise BadRequest("Choose a Vault in Settings, General. Each run keeps its files in a folder there.")
    folder = run_folder(vault, flow.name, dt.datetime.now())
    folder.mkdir(parents=True)
    names = {a.id: a.name for a in workflows.agents_by_id(db).values()}
    steps = {n["id"]: {"status": "waiting", "label": workflows.label_of(graph, n["id"], names), "kind": n["kind"], "tries": 0}
             for n in graph["nodes"]}
    run = WorkflowRun(id=new_id(), workflow_id=flow.id, workflow_name=flow.name, request=request, status="working", created_at=now_ms(),
                      folder=folder.relative_to(vault).as_posix(), graph_json=json.dumps(graph, ensure_ascii=False),
                      steps_json=json.dumps(steps, ensure_ascii=False), tasks_json="[]", result_json="{}", started_by=started_by,
                      chat_id=chat_id)
    flow.last_run_at = run.created_at
    db.add(run)
    db.commit()
    walk = _Walk(run.id, flow.name, graph, request, vault, folder, steps, names, transport, started_by=started_by)
    _ended[run.id] = threading.Event()
    _live[run.id] = walk
    asyncio.run_coroutine_threadsafe(walk.go(), _runner_loop())
    return run


def again(db: Session, run_id: str, *, transport: Any = None) -> WorkflowRun:
    old = workflows.get_run(db, run_id)
    if old.status in workflows.LIVE:
        raise BadRequest("This run is still going.")
    old.dismissed = True
    db.commit()
    return start(db, old.workflow_id, old.request, transport=transport)


def stop(db: Session, run_id: str) -> WorkflowRun:
    run = workflows.get_run(db, run_id)
    if run.status not in workflows.LIVE:
        return run
    walk = _live.get(run_id)
    if walk is not None:
        _stopping.add(run_id)
        _runner_loop().call_soon_threadsafe(walk.cancel)
    else:
        run.status = "stopped"
        run.ended_at = now_ms()
        db.commit()
    return run


def dismiss(db: Session, run_id: str) -> None:
    workflows.get_run(db, run_id).dismissed = True
    db.commit()


def recover(db: Session) -> int:
    """At start: runs that were working or waiting when the app closed are interrupted."""
    count = 0
    for run in db.scalars(select(WorkflowRun).where(WorkflowRun.status.in_(workflows.LIVE))):
        if run.id in _live:
            continue
        steps = WorkflowRun.loads(run.steps_json, {})
        for state in steps.values():
            if state.get("status") in workflows.LIVE:
                state["status"] = "stopped"
        run.steps_json = json.dumps(steps, ensure_ascii=False)
        run.status = "interrupted"
        run.ended_at = run.ended_at or now_ms()
        run.error = "Athena Lite was closed while this ran."
        count += 1
    if count:
        db.commit()
    return count


# The run itself.


def _save(run_id: str, **fields: Any) -> None:
    db = dbm.SessionLocal()
    try:
        run = db.get(WorkflowRun, run_id)
        if run is None:
            return
        for key, value in fields.items():
            setattr(run, key, value)
        db.commit()
    finally:
        db.close()


class _Walk:
    def __init__(self, run_id: str, name: str, graph: dict[str, Any], request: str, vault: Path, folder: Path,
                 steps: dict[str, dict[str, Any]], names: dict[str, str], transport: Any, *, started_by: str = "person") -> None:
        self.run_id = run_id
        #: A run nobody watches (a schedule) runs its Python in Docker when it is ready.
        self.started_by = started_by
        self.name = name
        self.graph = graph
        self.request = request
        self.vault = vault
        self.folder = folder
        self.state = steps
        self.names = names
        self.transport = transport
        self.by_id = {n["id"]: n for n in graph["nodes"]}
        self.status = "working"
        self.tasks: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.files: list[dict[str, Any]] = []
        self.feedback: dict[str, str] = {}
        self.current: str | None = None
        self.task: asyncio.Task | None = None
        self.cancelled = False
        self.finishing = False
        each = graph.get("forEach")
        self.group: list[str] = [n for n in workflows.order(graph) if each and n in each["nodes"]]
        self.today = f"{dt.date.today():%A, %B} {dt.date.today().day}, {dt.date.today().year}"

    # Bookkeeping.

    def label(self, node_id: str) -> str:
        return self.state[node_id]["label"]

    def save(self) -> None:
        _save(self.run_id, status=self.status, steps_json=json.dumps(self.state, ensure_ascii=False),
              tasks_json=json.dumps(self.tasks, ensure_ascii=False))

    def set(self, node_id: str, **fields: Any) -> None:
        self.state[node_id].update(fields)
        self.save()

    def folder_shown(self) -> str:
        return str(self.folder)

    # Links.

    def taken_from(self, source: str) -> set[str]:
        """The steps the links out of `source` lead to, of those taken."""
        st = self.state[source]
        out = [e for e in self.graph["edges"] if e["from"] == source]
        if st["status"] == "failed":
            return {e["to"] for e in out if (e.get("when") or {}).get("ok") is False}
        if st["status"] != "done":
            return set()
        fields = st.get("fields") or {}

        def holds(when: dict[str, Any]) -> bool:
            if "ok" in when:
                return when["ok"] is True
            value, wanted = fields.get(when.get("field")), when.get("is")
            if isinstance(wanted, bool) or isinstance(value, bool):
                return as_bool(value) == as_bool(wanted)
            if isinstance(wanted, (int, float)):
                try:
                    return float(value) == float(wanted)
                except (TypeError, ValueError):
                    return False
            return str(value if value is not None else "").strip().lower() == str(wanted).strip().lower()

        matched = {e["to"] for e in out if e.get("when") and not e["when"].get("otherwise") and holds(e["when"])}
        taken = set(matched)
        for e in out:
            if not e.get("when") or (e["when"].get("otherwise") and not matched):
                taken.add(e["to"])
        pick = next((p for p in self.graph.get("picks") or [] if p["by"] == source), None)
        if pick:
            taken -= {n for n in pick["nodes"] if n != st.get("picked")}
        return taken

    def fields_for(self, node_id: str) -> dict[str, Any]:
        """The answer fields a step reports, with the ones its links need."""
        node = self.by_id[node_id]
        fields = workflows.fields_of(node)
        if any(b["node"] == node_id for b in self.graph.get("sendBack") or []):
            fields.setdefault(workflows.DECISION, list(workflows.DECISION_WORDS))
            fields.setdefault("reason", "text")
        pick = next((p for p in self.graph.get("picks") or [] if p["by"] == node_id), None)
        if pick:
            fields["pick"] = [self.label(n) for n in pick["nodes"]]
        each = self.graph.get("forEach")
        if each and each["list"] == node_id:
            fields["tasks"] = "list"
        return fields

    def step_note(self, node_id: str, fields: dict[str, Any]) -> str:
        lines = [f'You are one step of the workflow "{self.name}": the step "{self.label(node_id)}". '
                 "Your answer is handed to the next step, so make it complete on its own."]
        back = next((b for b in self.graph.get("sendBack") or [] if b["node"] == node_id), None)
        if back:
            lines.append(f"Check the work. If it is not right, it goes back to {self.label(back['to'])} to be redone. "
                         "Say accept when it is right, or again with what to fix in reason.")
        pick = next((p for p in self.graph.get("picks") or [] if p["by"] == node_id), None)
        if pick:
            lines.append("Pick the one step that should go next, by its name in pick: " + ", ".join(self.label(n) for n in pick["nodes"]) + ".")
        each = self.graph.get("forEach")
        if each and each["list"] == node_id:
            lines.append(f"Write the list of tasks for the next steps in tasks, one short title per task, at most {each['most']}.")
        note = fields_note(fields)
        if note:
            lines.append(note)
        return "\n\n".join(lines)

    # Running.

    def cancel(self) -> None:
        """Stop: called on the runner loop. Before the run has begun, it never begins."""
        self.cancelled = True
        if self.task is not None and not self.task.done() and not self.finishing:
            self.task.cancel()

    async def go(self) -> None:
        self.task = asyncio.current_task()
        error = ""
        try:
            if self.cancelled:
                raise asyncio.CancelledError()
            await self.walk(workflows.order(self.graph))
            self.status = "done"
        except asyncio.CancelledError:
            self.status = "stopped"
            await self.stop_current()
        except _Stopped:
            self.status = "stopped"
        except _Failed as exc:
            self.status = "failed"
            error = str(exc)
        except AthenaError as exc:
            self.status = "failed"
            error = exc.message
        except Exception as exc:  # noqa: BLE001  a run never takes the runner down
            log.exception("workflow run %s failed", self.run_id)
            self.status = "failed"
            error = f"The run stopped on an error: {exc.__class__.__name__}."
        if self.run_id in _stopping:
            self.status = "stopped"
        for state in self.state.values():
            if state["status"] in workflows.LIVE:
                state["status"] = "stopped"
        self.finishing = True
        try:
            await asyncio.to_thread(self.finish, error)
        except Exception:  # noqa: BLE001
            log.exception("finishing workflow run %s failed", self.run_id)
            _save(self.run_id, status=self.status, error=error or None, ended_at=now_ms())
        finally:
            shutil.rmtree(appconfig.settings.data_dir / "work" / f"workflow-{self.run_id}", ignore_errors=True)
            _live.pop(self.run_id, None)
            _stopping.discard(self.run_id)
            ended = _ended.pop(self.run_id, None)
            if ended is not None:
                ended.set()

    async def stop_current(self) -> None:
        run_id = self.current
        if not run_id or not agentrun.is_live(run_id):
            return
        db = dbm.SessionLocal()
        try:
            agentrun.stop(db, run_id)
        finally:
            db.close()
        for _ in range(int((agentrun.STOP_GRACE + 3) / 0.05)):
            if not agentrun.is_live(run_id):
                return
            await asyncio.sleep(0.05)

    async def walk(self, ids: list[str], item: dict[str, str] | None = None) -> None:
        """Run these steps in order, sending work back where a step says so."""
        backs = {b["node"]: b for b in self.graph.get("sendBack") or [] if b["node"] in ids and b["to"] in ids}
        sent: dict[str, int] = {}
        group_done = False
        i = 0
        while i < len(ids):
            node_id = ids[i]
            if item is None and node_id in self.group:
                if not group_done:
                    await self.run_group()
                    group_done = True
                i += 1
                continue
            await self.step(node_id, item)
            st = self.state[node_id]
            back = backs.get(node_id)
            if back and st["status"] == "done":
                fields = st.get("fields") or {}
                if fields.get(workflows.DECISION) == "again":
                    reason = str(fields.get("reason") or "").strip()
                    count = sent.get(node_id, 0)
                    if count < back["times"]:
                        sent[node_id] = count + 1
                        start = ids.index(back["to"])
                        redo = [n for n in ids[start: i + 1] if n == back["to"] or workflows.reaches(self.graph, back["to"], n)]
                        last = self.state[back["to"]].get("answer") or ""
                        parts = [f"## What to fix (from {self.label(node_id)}, try {count + 2} of {back['times'] + 1})\n"
                                 f"{reason or 'It sent the work back without saying why.'}"]
                        if st.get("answer"):
                            parts.append(f"## {self.label(node_id)}'s answer\n{st['answer'][:4000]}")
                        if last:
                            parts.append(f"## Your last answer\n{last[:4000]}")
                        self.feedback[back["to"]] = "\n\n".join(parts)
                        for n in redo:
                            self.state[n]["status"] = "waiting"
                            if n in self.group:
                                group_done = False
                        self.state[back["to"]]["note"] = f"Sent back by {self.label(node_id)}: {reason}" if reason else f"Sent back by {self.label(node_id)}"
                        self.save()
                        i = start
                        continue
                    note = f"{self.label(node_id)} did not accept the work after {back['times'] + 1} tries" + (f": {reason}" if reason else ".")
                    self.notes.append(note)
                    self.set(node_id, note="Not accepted after the last try")
            i += 1

    async def run_group(self) -> None:
        each = self.graph["forEach"]
        owner = self.state[each["list"]]
        if owner["status"] != "done":
            for n in self.group:
                self.state[n].update(status="skipped", note="The list was not written")
            self.save()
            return
        items, cut = task_items(owner.get("fields") or {}, owner.get("answer") or "", each["most"])
        if cut:
            self.notes.append(f"The list had more than {each['most']} tasks. The first {each['most']} ran.")
        self.tasks = [{"title": t["title"], "status": "waiting", "answers": {}} for t in items]
        self.save()
        if not items:
            for n in self.group:
                self.state[n].update(status="done", answer="(no tasks)", fields={}, note="The list had no tasks")
            self.save()
            return
        results: dict[str, list[str]] = {n: [] for n in self.group}
        for index, task in enumerate(items):
            for n in self.group:
                self.state[n].update(status="waiting", task={"index": index + 1, "total": len(items), "title": task["title"]})
                self.feedback.pop(n, None)
            self.tasks[index]["status"] = "working"
            self.save()
            await self.walk(self.group, task)
            ran = [n for n in self.group if self.state[n]["status"] == "done"]
            self.tasks[index]["status"] = "done"
            self.tasks[index]["answers"] = {n: (self.state[n].get("answer") or "")[:2000] for n in ran}
            for n in self.group:
                if self.state[n]["status"] == "done":
                    results[n].append(f"## Task {index + 1}: {task['title']}\n{self.state[n].get('answer') or ''}")
        for n in self.group:
            st = self.state[n]
            st.pop("task", None)
            if results[n]:
                st.update(status="done", answer="\n\n".join(results[n]), note=f"Ran for {len(results[n])} of {len(items)} tasks")
            elif st["status"] != "failed":
                st.update(status="skipped", note="Not taken for any task")
        self.save()

    async def step(self, node_id: str, item: dict[str, str] | None) -> None:
        node = self.by_id[node_id]
        incoming = [e for e in self.graph["edges"] if e["to"] == node_id]
        each = self.graph.get("forEach")
        upstream: list[tuple[str, str]] = []
        any_taken = False
        not_picked = False
        for e in incoming:
            if item is not None and each and e["from"] == each["list"]:
                any_taken = True
                upstream.append((self.label(e["from"]), item["title"] + (f"\n\n{item['brief']}" if item.get("brief") else "")))
                continue
            if node_id in self.taken_from(e["from"]):
                any_taken = True
                upstream.append((self.label(e["from"]), self.state[e["from"]].get("answer") or ""))
            elif any(p["by"] == e["from"] and node_id in p["nodes"] for p in self.graph.get("picks") or []) and self.state[e["from"]]["status"] == "done":
                not_picked = True
        if incoming and not any_taken:
            self.set(node_id, status="skipped", note="Not picked" if not_picked else "Not taken")
            return
        fields = self.fields_for(node_id)
        tries = int(self.state[node_id].get("tries") or 0) + 1
        self.state[node_id].update(status="working", startedAt=now_ms(), endedAt=None, tries=tries, error="")
        self.state[node_id].pop("picked", None)
        if not self.feedback.get(node_id):
            self.state[node_id].pop("note", None)
        self.save()
        if node["kind"] == "python":
            await self.python_step(node, upstream, item, fields)
        else:
            await self.agent_step(node, upstream, item, fields)
        st = self.state[node_id]
        st["endedAt"] = now_ms()
        pick = next((p for p in self.graph.get("picks") or [] if p["by"] == node_id), None)
        if pick and st["status"] == "done":
            self.choose(node_id, pick)
        self.save()

    def choose(self, node_id: str, pick: dict[str, Any]) -> None:
        st = self.state[node_id]
        said = str((st.get("fields") or {}).get("pick") or "").strip().lower()
        labels = {n: self.label(n).lower() for n in pick["nodes"]}
        chosen = next((n for n, label in labels.items() if said and (said == label or said == n.lower())), None)
        if chosen is None:
            text = (st.get("answer") or "").lower()
            named = [n for n, label in labels.items() if label and label in text]
            chosen = named[0] if len(named) == 1 else None
        if chosen is None:
            chosen = pick["nodes"][0]
            self.notes.append(f"{self.label(node_id)} gave no clear pick, so it went on with {self.label(chosen)}.")
        st["picked"] = chosen
        st["note"] = f"Picked {self.label(chosen)}"

    async def agent_step(self, node: dict[str, Any], upstream: list[tuple[str, str]], item: dict[str, str] | None,
                         fields: dict[str, Any]) -> None:
        node_id = node["id"]
        prompt = fill(node.get("prompt") or "{{request}}", request=self.request, upstream=upstream, feedback=self.feedback.get(node_id, ""),
                      folder=self.folder_shown(), item=item["title"] if item else "", today=self.today)
        db = dbm.SessionLocal()
        try:
            run = agentrun.start(db, node["agentId"], prompt, transport=self.transport,
                                 workflow={"runId": self.run_id, "step": node_id, "prompt": self.step_note(node_id, fields), "folder": str(self.folder)})
            run_id = run.id
        except AthenaError as exc:
            raise _Failed(f"{self.label(node_id)} could not start: {exc.message}") from exc
        finally:
            db.close()
        self.current = run_id
        self.set(node_id, runId=run_id, runs=[*(self.state[node_id].get("runs") or []), run_id][-20:])
        live = agentrun.feed(run_id)
        if live is not None:
            async for event in live.follow():
                kind = event.get("type")
                if kind == "confirm":
                    self.status = "needs_you"
                    self.set(node_id, status="needs_you", ask=event.get("title") or "")
                elif kind == "confirmed":
                    self.status = "working"
                    self.state[node_id].pop("ask", None)
                    self.set(node_id, status="working")
                elif kind == "end":
                    break
        self.current = None
        db = dbm.SessionLocal()
        try:
            row = db.get(AgentRun, run_id)
            status = row.status if row is not None else "failed"
            error = (row.error if row is not None else "") or ""
            turns = chat.transcript(db, row.session_id) if row is not None else []
            made = AgentRun.loads(row.result_json, {}).get("files", []) if row is not None else []
        finally:
            db.close()
        if status == "stopped":
            self.set(node_id, status="stopped")
            raise _Stopped()
        if status != "done":
            self.set(node_id, status="failed", error=error or "The agent run failed.")
            raise _Failed(f"{self.label(node_id)} failed: {error or 'the agent run failed.'}")
        answer, values = read_answer(agentrun._answer_text(turns), fields)
        self.files += made
        self.state[node_id].update(status="done", answer=answer, fields=values, files=made)

    async def python_step(self, node: dict[str, Any], upstream: list[tuple[str, str]], item: dict[str, str] | None,
                          fields: dict[str, Any]) -> None:
        from src import sandbox

        node_id = node["id"]
        work_root = appconfig.settings.data_dir / "work" / f"workflow-{self.run_id}"
        given = {
            "request": self.request,
            "previous": "\n\n".join(answer for _label, answer in upstream),
            "answers": {self.label(n): (st.get("answer") or "") for n, st in self.state.items() if st["status"] == "done"},
            "fields": {self.label(n): (st.get("fields") or {}) for n, st in self.state.items() if st["status"] == "done"},
            "feedback": self.feedback.get(node_id, ""),
            "task": item["title"] if item else None,
            "date": dt.date.today().isoformat(),
        }
        folder = self.folder
        reads: list[tuple[str, Path]] = []
        for rel in node.get("vaultFiles") or []:
            source = (self.vault / rel).resolve()
            if not _inside(source, self.vault) or not source.exists():
                error = f"Vault/{rel} is not in the Vault"
                self.state[node_id].update(status="failed", answer="", fields={}, files=[], error=error)
                if not any(e["from"] == node_id and (e.get("when") or {}).get("ok") is False for e in self.graph["edges"]):
                    self.save()
                    raise _Failed(f"{self.label(node_id)} failed: {error}")
                return
            reads.append((rel, source))

        def prepare(work: Path) -> None:
            total = 0
            count = 0
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or any(part.startswith(".") for part in path.relative_to(folder).parts):
                    continue
                size = path.stat().st_size
                if size > COPY_FILE_LIMIT or total + size > COPY_TOTAL_LIMIT or count >= COPY_COUNT_LIMIT:
                    continue
                target = work / path.relative_to(folder)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                total += size
                count += 1
            # The Vault files the step reads, under vault/ with their Vault paths. Hidden files and
            # Obsidian's folders stay out; the same limits as the run folder apply to all of them.
            for rel, source in reads:
                paths = [source] if source.is_file() else sorted(p for p in source.rglob("*") if p.is_file())
                for path in paths:
                    inner = path.relative_to(source).parts if path != source else ()
                    if any(part.startswith(".") for part in inner) or not _inside(path, self.vault):
                        continue
                    size = path.stat().st_size
                    if size > COPY_FILE_LIMIT or total + size > COPY_TOTAL_LIMIT or count >= COPY_COUNT_LIMIT:
                        continue
                    target = work / workflows.VAULT_COPY / rel / Path(*inner) if inner else work / workflows.VAULT_COPY / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
                    total += size
                    count += 1
            (work / INPUT_FILE).write_text(json.dumps(given, ensure_ascii=False, indent=2), encoding="utf-8")

        if self.started_by == "person":
            runner = sandbox.run_python
        else:
            from src import dockerbox

            runner = dockerbox.run_unattended
        result = await runner(node.get("code") or "", work_root=work_root, timeout=float(node.get("timeout") or workflows.PYTHON_TIMEOUT),
                              prepare=prepare)
        made: list[dict[str, Any]] = []
        try:
            for path in result["files"]:
                rel = path.relative_to(result["work"])
                # The Vault files it read are copies: a change to one is not saved anywhere.
                if rel.as_posix() == INPUT_FILE or rel.parts[0] == workflows.VAULT_COPY:
                    continue
                target = folder / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                vault_rel = target.relative_to(self.vault).as_posix()
                made.append({"path": str(target), "rel": vault_rel, "name": target.name, "display": f"Vault/{vault_rel}"})
        finally:
            sandbox.cleanup(result["work"])
        if made:
            from src import vaultservice

            for f in made:
                vaultservice.touch(f["rel"])
        self.files += made
        out = (result["stdout"] or "").strip()
        found, _rest = _json_object(out)
        values = {name: v for name, v in ((k, _coerce(fields.get(k, "text"), v)) for k, v in (found or {}).items()) if v is not None}
        ok = result["exit"] == 0 and not result["timedOut"]
        shown = {"seconds": result["seconds"], "exit": result["exit"], "timedOut": result["timedOut"], "stderr": (result["stderr"] or "")[-4000:],
                 "box": result.get("box") or "contained"}
        if ok:
            self.state[node_id].update(status="done", answer=out or "(no output)", fields=values, files=made, python=shown)
            return
        why = f"timed out after {node.get('timeout')} s" if result["timedOut"] else f"exit code {result['exit']}"
        last = (result["stderr"] or "").strip().splitlines()[-1:] or [""]
        error = f"Python {why}" + (f": {last[0][:300]}" if last[0] else "")
        self.state[node_id].update(status="failed", answer=out, fields=values, files=made, python=shown, error=error)
        if not any(e["from"] == node_id and (e.get("when") or {}).get("ok") is False for e in self.graph["edges"]):
            self.save()
            raise _Failed(f"{self.label(node_id)} failed: {error}")

    # The end.

    def finish(self, error: str) -> None:
        result: dict[str, Any] = {"files": self.files, "notes": self.notes}
        if self.status == "done":
            ends = [n for n in workflows.order(self.graph)
                    if self.state[n]["status"] == "done" and not any(e["from"] == n for e in self.graph["edges"])]
            if len(ends) == 1:
                answer = self.state[ends[0]].get("answer") or ""
            else:
                answer = "\n\n".join(f"## {self.label(n)}\n{self.state[n].get('answer') or ''}" for n in ends)
            if answer.strip():
                try:
                    result["answer"] = self.save_answer(answer)
                except OSError as exc:
                    result["problem"] = f"Could not save the answer: {exc}"
            result["text"] = answer[:20_000]
        _save(self.run_id, status=self.status, error=error or None, ended_at=now_ms(), steps_json=json.dumps(self.state, ensure_ascii=False),
              tasks_json=json.dumps(self.tasks, ensure_ascii=False), result_json=json.dumps(result, ensure_ascii=False))
        db = dbm.SessionLocal()
        try:
            run = db.get(WorkflowRun, self.run_id)
            flow = db.get(Workflow, run.workflow_id) if run is not None else None
            if flow is not None:
                flow.last_run_at = run.ended_at
                db.commit()
        finally:
            db.close()

    def save_answer(self, text: str) -> dict[str, Any]:
        from src import vaultservice

        path = self.folder / "Answer.md"
        front = "\n".join(["---", f"workflow: {json.dumps(self.name, ensure_ascii=False)}",
                           f"request: {json.dumps(self.request.splitlines()[0][:200], ensure_ascii=False)}",
                           f"ran: {dt.datetime.now():%Y-%m-%d %H:%M}", "---"])
        # Text from several rounds (around tool calls) leaves runs of blank lines.
        body = re.sub(r"\n{3,}", "\n\n", text.strip())
        path.write_text(f"{front}\n\n{body}\n", encoding="utf-8", newline="")
        rel = path.relative_to(self.vault).as_posix()
        vaultservice.touch(rel)
        return {"path": str(path), "rel": rel, "name": path.name, "display": f"Vault/{rel}", "kind": "md"}
