"""Running agents, with no window needed.

A run is one turn of the chat engine (`chat.run_turn`) on a chat of its own
(kind "agent", kept out of Recent chats and search), with the agent's
instructions added to the system prompt and its tools narrowed to its
abilities (src/agents.py). Runs work on one event loop in a thread of their
own, so they go on while no page is open, and several run at once.

A step that needs an OK pauses the run: the run shows under Needs you with the
chat's own OK card (title and detail from `chattools.decide`), and answering
it (`answer`, through `chat.answer_confirm`) lets the run go on. A run waits
for that answer as long as it takes, until it is answered or stopped.

The page watches a run live through `Feed`: every event the chat engine gave
so far, then each new one. When the app starts, runs that were working or
waiting are marked interrupted (`recover`), and can be run again.

When a run ends well, its answer goes where the agent says: a note in the
Vault, or an email draft (a draft is never sent).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import database as dbm
from core.database import Agent, AgentRun, ChatSession, get_pref, new_id, now_ms
from core.exceptions import AthenaError, BadRequest
from src import agents, chat

log = logging.getLogger("athena.agentrun")

#: Seconds a stopped run gets to stop by itself before its task is cancelled.
STOP_GRACE = 3.0


class Feed:
    """What one live run has said, for the pages watching it. Thread-safe:
    the run publishes from its loop, pages read on the server's loop."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.closed = False
        self._lock = threading.Lock()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            last = self.events[-1] if self.events else None
            # Text arrives in small pieces; keep it as one event for a late watcher.
            if event.get("type") == "text" and last is not None and last.get("type") == "text":
                self.events[-1] = {"type": "text", "text": last["text"] + event["text"]}
            else:
                self.events.append(dict(event))
            targets = list(self._subscribers)
        for loop, queue in targets:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(queue.put_nowait, event)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            targets = list(self._subscribers)
        for loop, queue in targets:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(queue.put_nowait, None)

    async def follow(self) -> AsyncIterator[dict[str, Any]]:
        """Everything so far, then each new event, until the run ends."""
        queue: asyncio.Queue = asyncio.Queue()
        key = (asyncio.get_running_loop(), queue)
        with self._lock:
            backlog = list(self.events)
            closed = self.closed
            if not closed:
                self._subscribers.add(key)
        try:
            for event in backlog:
                yield event
            if closed:
                return
            while True:
                event = await queue.get()
                if event is None:
                    return
                yield event
        finally:
            with self._lock:
                self._subscribers.discard(key)


_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_feeds: dict[str, Feed] = {}
_tasks: dict[str, asyncio.Task] = {}
_ended: dict[str, threading.Event] = {}
_stopping: set[str] = set()


def _runner_loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _lock:
        if _loop is None or _loop.is_closed():
            loop = asyncio.new_event_loop()
            thread = threading.Thread(target=loop.run_forever, name="agent-runs", daemon=True)
            thread.start()
            _loop = loop
        return _loop


def feed(run_id: str) -> Feed | None:
    return _feeds.get(run_id)


def is_live(run_id: str) -> bool:
    return run_id in _feeds


def wait(run_id: str, timeout: float = 30.0) -> bool:
    """Block until a run ends. For tests and the command line."""
    ended = _ended.get(run_id)
    return True if ended is None else ended.wait(timeout)


# Starting, stopping, answering.


def start(db: Session, agent_id: str, task: str, *, transport: Any = None, workflow: dict[str, Any] | None = None,
          started_by: str = "person", schedule_id: str | None = None, output: dict[str, Any] | None = None) -> AgentRun:
    """Start a run. With `workflow` it is one step of a workflow run
    (src/workflowrun.py): `{"runId", "step", "prompt", "folder"}`. Its answer
    is handed on to the next step instead of going where the agent says, its
    prompt gets the step's own lines, and it may read and write in the run
    folder (and nowhere it could not already).

    `started_by` is "person" or "schedule" (src/scheduler.py); a run nobody
    watches runs its Python in Docker when it is ready. A workflow step takes
    it from its workflow run. `output` replaces where the result goes, for a
    schedule that sends it to a note."""
    agent = agents.get(db, agent_id)
    if agent.enabled is False:
        raise BadRequest("Turn this agent on to run it.")
    task = str(task or "").strip()[: agents.TASK_LIMIT]
    if not task:
        raise BadRequest("Say what it should work on.")
    config = agents.snapshot(agent)
    folders = list(config["folders"]) if config["abilities"]["folders"] else []
    if workflow and workflow.get("runId"):
        from core.database import WorkflowRun

        parent = db.get(WorkflowRun, str(workflow["runId"]))
        started_by = (parent.started_by if parent is not None else None) or started_by
    if output and not workflow:
        config["output"] = {"kind": output.get("kind") or "none", "folder": str(output.get("folder") or ""), "to": list(output.get("to") or [])}
    config["unattended"] = started_by != "person"
    if workflow:
        config["output"] = {"kind": "none", "folder": "", "to": []}
        config["extra"] = str(workflow.get("prompt") or "")
        if workflow.get("folder"):
            config["runFolder"] = str(workflow["folder"])
            folders.append(config["runFolder"])
    session = ChatSession(id=new_id(), title=task.splitlines()[0][:60], kind="agent", model_json=agent.model_json,
                          folders_json=json.dumps(folders, ensure_ascii=False))
    run = AgentRun(id=new_id(), agent_id=agent.id, agent_name=agent.name, session_id=session.id, task=task, status="working",
                   created_at=now_ms(), result_json="{}", workflow_run_id=(workflow or {}).get("runId"),
                   workflow_step=(workflow or {}).get("step"), started_by=started_by, schedule_id=schedule_id)
    agent.last_run_at = run.created_at
    db.add_all([session, run])
    db.commit()
    _feeds[run.id] = Feed()
    _ended[run.id] = threading.Event()
    asyncio.run_coroutine_threadsafe(_drive(run.id, session.id, task, config, transport), _runner_loop())
    return run


def again(db: Session, run_id: str, *, transport: Any = None) -> AgentRun:
    """The same task once more, as a new run. The old run is put away from Needs you."""
    old = agents.get_run(db, run_id)
    if old.status in agents.LIVE:
        raise BadRequest("This run is still going.")
    old.dismissed = True
    db.commit()
    return start(db, old.agent_id, old.task, transport=transport)


def stop(db: Session, run_id: str) -> AgentRun:
    run = agents.get_run(db, run_id)
    if run.status not in agents.LIVE:
        return run
    _stopping.add(run_id)
    chat.request_stop(run.session_id)
    loop = _loop
    if run_id in _feeds and loop is not None and not loop.is_closed():
        loop.call_soon_threadsafe(lambda: loop.call_later(STOP_GRACE, _cancel, run_id))
    else:
        # Nothing is working on it any more: it can be marked at once.
        run.status = "stopped"
        run.pending_json = None
        run.ended_at = now_ms()
        db.commit()
    return run


def _cancel(run_id: str) -> None:
    task = _tasks.get(run_id)
    if task is not None and not task.done():
        task.cancel()


def answer(db: Session, run_id: str, allow: bool) -> None:
    run = agents.get_run(db, run_id)
    pending = AgentRun.loads(run.pending_json, None)
    if run.status != "needs_you" or not pending:
        raise BadRequest("This run is not waiting for you.")
    if not chat.answer_confirm(str(pending.get("id") or ""), bool(allow)):
        raise BadRequest("That question is no longer waiting.")


def dismiss(db: Session, run_id: str) -> None:
    run = agents.get_run(db, run_id)
    run.dismissed = True
    db.commit()


def recover(db: Session) -> int:
    """At start: runs that were working or waiting when the app closed are
    interrupted. Returns how many."""
    count = 0
    for run in db.scalars(select(AgentRun).where(AgentRun.status.in_(agents.LIVE))):
        if run.id in _feeds:
            continue
        run.status = "interrupted"
        run.pending_json = None
        run.ended_at = run.ended_at or now_ms()
        run.error = "Project Athena was closed while this ran."
        count += 1
    if count:
        db.commit()
    return count


# The run itself.


def _set(run_id: str, **fields: Any) -> None:
    db = dbm.SessionLocal()
    try:
        run = db.get(AgentRun, run_id)
        if run is None:
            return
        for key, value in fields.items():
            setattr(run, key, value)
        db.commit()
    finally:
        db.close()


async def _drive(run_id: str, session_id: str, task: str, config: dict[str, Any], transport: Any) -> None:
    _tasks[run_id] = asyncio.current_task()  # type: ignore[assignment]
    live = _feeds[run_id]
    error: str | None = None
    cancelled = False
    try:
        async for event in chat.run_turn(session_id, task, web=config["abilities"]["web"], mode=config["mode"], transport=transport,
                                         system_extra=agents.prompt(config), shape=agents.shaper(config), confirm_timeout=None):
            live.publish(event)
            kind = event.get("type")
            if kind == "confirm":
                pending = {"id": event["id"], "title": event.get("title") or "", "detail": event.get("detail") or "", "tool": event.get("tool") or ""}
                _set(run_id, status="needs_you", pending_json=json.dumps(pending, ensure_ascii=False))
            elif kind == "confirmed":
                _set(run_id, status="working", pending_json=None)
            elif kind == "error":
                error = str(event.get("message") or "The run failed.")
    except asyncio.CancelledError:
        cancelled = True
    except AthenaError as exc:
        error = exc.message
    except Exception as exc:  # noqa: BLE001  a run never takes the runner down
        log.exception("agent run %s failed", run_id)
        error = f"The run stopped on an error: {exc.__class__.__name__}."
    # From here the run is only being put away: Stop can no longer cancel it.
    _tasks.pop(run_id, None)
    status = "stopped" if cancelled or run_id in _stopping else "failed" if error else "done"
    if status == "done" and config.get("learns") and config.get("usesMemory", True) is not False:
        from src import memorylearn

        # Up to three lines about the work, in the agent's own notes.
        config["learned"] = await memorylearn.reflect(config, session_id, run_id, transport=transport)
    try:
        await asyncio.to_thread(_finish, run_id, status, error, config)
    except Exception:  # noqa: BLE001
        log.exception("finishing agent run %s failed", run_id)
        _set(run_id, status=status, error=error, pending_json=None, ended_at=now_ms())
    finally:
        live.publish({"type": "end", "status": status})
        live.close()
        _feeds.pop(run_id, None)
        _tasks.pop(run_id, None)
        _stopping.discard(run_id)
        ended = _ended.pop(run_id, None)
        if ended is not None:
            ended.set()


def _answer_text(turns: list[dict[str, Any]]) -> str:
    answers = [t for t in turns if t.get("role") == "assistant"]
    return (answers[-1].get("text") or "").strip() if answers else ""


def _finish(run_id: str, status: str, error: str | None, config: dict[str, Any]) -> None:
    db = dbm.SessionLocal()
    try:
        run = db.get(AgentRun, run_id)
        if run is None:
            return
        turns = chat.transcript(db, run.session_id)
        result: dict[str, Any] = {"files": [f for t in turns if t.get("role") == "assistant" for f in t.get("files", [])]}
        if config.get("learned"):
            result["memory"] = config["learned"]
        if status == "done":
            kind = config["output"]["kind"]
            text = _answer_text(turns)
            if kind != "none" and not text:
                result["problem"] = "There was no answer to save."
            elif kind == "note":
                try:
                    result["note"] = save_note(db, config, run.task, text)
                except (AthenaError, OSError) as exc:
                    result["problem"] = f"Could not save the note: {getattr(exc, 'message', None) or exc}"
            elif kind == "draft":
                try:
                    result["draft"] = save_draft(db, config, run.task, text)
                except AthenaError as exc:
                    result["problem"] = f"Could not save the draft: {exc.message}"
        run = db.get(AgentRun, run_id)
        run.status = status
        run.error = error
        run.pending_json = None
        run.ended_at = now_ms()
        run.result_json = json.dumps(result, ensure_ascii=False)
        agent = db.get(Agent, run.agent_id)
        if agent is not None:
            agent.last_run_at = run.ended_at
        db.commit()
    finally:
        db.close()


# Where results go.


def save_note(db: Session, config: dict[str, Any], task: str, text: str) -> dict[str, Any]:
    from src import vaultservice

    raw = get_pref(db, "vaultPath")
    if not raw or not Path(raw).is_dir():
        raise BadRequest("There is no Vault to save it in. Choose one in Settings, General.")
    vault = Path(raw).resolve()
    when = dt.datetime.now()
    path = agents.note_path(vault, config, task, when).resolve()
    if vault not in path.parents:
        raise BadRequest("The note's folder must be inside the Vault.")
    path.parent.mkdir(parents=True, exist_ok=True)
    front = "\n".join([
        "---",
        f"agent: {json.dumps(config['name'], ensure_ascii=False)}",
        f"task: {json.dumps(task.splitlines()[0][:200] if task else '', ensure_ascii=False)}",
        f"ran: {when:%Y-%m-%d %H:%M}",
        "---",
    ])
    path.write_text(f"{front}\n\n{text.strip()}\n", encoding="utf-8", newline="")
    rel = path.relative_to(vault).as_posix()
    vaultservice.touch(rel)
    return {"path": str(path), "rel": rel, "name": path.name, "display": f"Vault/{rel}", "kind": "md"}


def save_draft(db: Session, config: dict[str, Any], task: str, text: str) -> dict[str, Any]:
    from src import mailservice

    subject = (task.splitlines()[0] if task else config["name"])[:150]
    draft = mailservice.save_new_draft(db, {"to": config["output"]["to"], "subject": subject, "body": text, "source": "chat"})
    return {"id": draft.get("id"), "subject": subject, "to": config["output"]["to"]}
