"""Home of Agents: what needs you, what is working now, what finished today,
and the schedule, in one read (`GET /api/home`).

Agent runs that are steps of a workflow show as their workflow. A workflow
run lists its steps in stage order with each one's state, and the step it is
on; an agent run says what it is doing now, from its live feed
(src/agentrun.py).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import Agent, AgentRun, Workflow, WorkflowRun, now_ms
from src import agentrun, agents, scheduler, workflows

#: Rows under Finished today.
FINISHED_LIMIT = 20


def doing_now(run: AgentRun) -> str:
    """"Reading plan.md", "Waiting for you", or "Working"."""
    if run.status == "needs_you":
        return "Waiting for you"
    live = agentrun.feed(run.id)
    if live is None:
        return "Working"
    for event in reversed(live.events):
        if event.get("type") == "step":
            return str(event.get("label") or "Working") if event.get("status") == "running" else "Working"
        if event.get("type") == "text":
            return "Writing the answer"
    return "Working"


def _agent_row(run: AgentRun) -> dict[str, Any]:
    return {"kind": "agent", "id": run.id, "agentId": run.agent_id, "name": run.agent_name or "Agent", "task": run.task,
            "status": run.status, "createdAt": run.created_at, "startedBy": run.started_by or "person", "now": doing_now(run)}


def _workflow_row(db: Session, run: WorkflowRun) -> dict[str, Any]:
    graph = WorkflowRun.loads(run.graph_json, workflows.empty_graph())
    states = WorkflowRun.loads(run.steps_json, {})
    try:
        ids = workflows.order(graph)
    except Exception:  # noqa: BLE001  an odd old graph still shows its steps
        ids = list(states)
    steps = [{"id": i, "label": (states.get(i) or {}).get("label") or i, "status": (states.get(i) or {}).get("status") or "waiting"}
             for i in ids if i in states]
    current = None
    for index, step in enumerate(steps, start=1):
        if step["status"] in workflows.LIVE:
            state = states.get(step["id"]) or {}
            doing = "Waiting for you" if step["status"] == "needs_you" else ""
            if not doing and state.get("runId"):
                sub = db.get(AgentRun, state["runId"])
                doing = doing_now(sub) if sub is not None and sub.status in agents.LIVE else ""
            current = {"index": index, "id": step["id"], "label": step["label"], "now": doing or ("Running Python" if state.get("kind") == "python" else "")}
            break
    return {"kind": "workflow", "id": run.id, "workflowId": run.workflow_id, "name": run.workflow_name or "Workflow", "task": run.request,
            "status": run.status, "createdAt": run.created_at, "startedBy": run.started_by or "person", "steps": steps, "current": current}


def _made(kind: str, result: dict[str, Any]) -> dict[str, Any] | None:
    note = result.get("note")
    if note and note.get("rel"):
        return {"kind": "note", "rel": note["rel"], "display": note.get("display") or "", "label": "Open the note"}
    if kind == "agent" and result.get("draft"):
        return {"kind": "mail", "label": "Open Mail"}
    answer = result.get("answer")
    if answer and answer.get("rel"):
        return {"kind": "note", "rel": answer["rel"], "display": answer.get("display") or "", "label": "Open the answer"}
    return None


def _start_of_day(now: int) -> int:
    today = dt.datetime.fromtimestamp(now / 1000).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(today.timestamp() * 1000)


def working(db: Session) -> list[dict[str, Any]]:
    rows = [_agent_row(r) for r in db.scalars(select(AgentRun).where(AgentRun.status.in_(agents.LIVE), AgentRun.workflow_run_id.is_(None)))]
    rows += [_workflow_row(db, r) for r in db.scalars(select(WorkflowRun).where(WorkflowRun.status.in_(workflows.LIVE)))]
    rows.sort(key=lambda r: r["createdAt"] or 0)
    return rows


def finished(db: Session, *, now: int | None = None) -> list[dict[str, Any]]:
    since = _start_of_day(now or now_ms())
    rows: list[dict[str, Any]] = []
    for r in db.scalars(select(AgentRun).where(AgentRun.ended_at >= since, AgentRun.workflow_run_id.is_(None),
                                               AgentRun.status.not_in(agents.LIVE))):
        rows.append({"kind": "agent", "id": r.id, "agentId": r.agent_id, "name": r.agent_name or "Agent", "task": r.task, "status": r.status,
                     "endedAt": r.ended_at, "startedBy": r.started_by or "person", "error": r.error or "",
                     "made": _made("agent", AgentRun.loads(r.result_json, {}))})
    for r in db.scalars(select(WorkflowRun).where(WorkflowRun.ended_at >= since, WorkflowRun.status.not_in(workflows.LIVE))):
        rows.append({"kind": "workflow", "id": r.id, "workflowId": r.workflow_id, "name": r.workflow_name or "Workflow", "task": r.request,
                     "status": r.status, "endedAt": r.ended_at, "startedBy": r.started_by or "person", "error": r.error or "",
                     "made": _made("workflow", WorkflowRun.loads(r.result_json, {}))})
    rows.sort(key=lambda r: -(r["endedAt"] or 0))
    return rows[:FINISHED_LIMIT]


def targets(db: Session) -> dict[str, list[dict[str, Any]]]:
    """What a schedule can run, for its form."""
    people = sorted(db.scalars(select(Agent)), key=lambda a: a.name.lower())
    flows = sorted(db.scalars(select(Workflow)), key=lambda f: f.name.lower())
    return {
        "agents": [{"id": a.id, "name": a.name, "enabled": a.enabled is not False, "results": agents.result_words(a)} for a in people],
        "workflows": [{"id": f.id, "name": f.name, "enabled": f.enabled is not False, "results": "Answer.md in its run folder"} for f in flows],
    }


def build(db: Session, *, now: int | None = None) -> dict[str, Any]:
    from src import proposals

    now = now or now_ms()
    # Claude Desktop's proposals wait under Needs you beside the runs' OKs.
    return {"needs": agents.needs(db), "proposals": proposals.views(db), "working": working(db), "finished": finished(db, now=now),
            "schedule": scheduler.listing(db, now=now), "targets": targets(db), "mail": agents.services(db).get("mail", False)}
