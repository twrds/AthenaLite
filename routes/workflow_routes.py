"""Workflows: the library, the editor's saves, examples, import and export,
and runs (start, read, stop, run again, put away). A step's OK is answered
through its agent run (`POST /api/agents/runs/<id>/answer`)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.exceptions import BadRequest
from src import agents, workflowrun, workflows

router = APIRouter(prefix="/workflows", tags=["workflows"])

#: An exported workflow with its agents and scripts (at most 5 MB of them) fits in this.
IMPORT_LIMIT = 6_000_000


def _one(db: Session, flow) -> dict[str, Any]:
    return workflows.to_dict(flow, running=flow.id in workflows.running_ids(db), known=workflows.agents_by_id(db))


@router.get("")
def library(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"workflows": workflows.listing(db), "needs": agents.needs(db), "examples": workflows.examples(db),
            "services": workflows.services(db), "inserts": workflows.INSERTS}


@router.post("")
def create(payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    if payload.get("example"):
        flow = workflows.from_example(db, str(payload["example"]))
    else:
        flow = workflows.create(db, {k: v for k, v in payload.items() if k in ("name", "description", "graph")})
    return {"workflow": _one(db, flow)}


def _sized(payload: dict[str, Any]) -> Any:
    if len(json.dumps(payload, ensure_ascii=False)) > IMPORT_LIMIT:
        raise BadRequest("That file is too big to be a workflow.")
    return payload.get("workflow")


@router.post("/import/check")
def check_import(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """What an import would make, and the folders whose scripts are already there with other text."""
    return {"check": workflows.check_import(db, _sized(payload))}


@router.post("/import")
def import_workflow(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    choices = payload.get("choices") if isinstance(payload.get("choices"), dict) else {}
    flow, summary = workflows.import_with_summary(db, _sized(payload), {str(k): str(v) for k, v in choices.items()})
    return {"workflow": _one(db, flow), "summary": summary}


# Runs. Declared before /{flow_id} so "runs" is never read as a workflow id.


@router.get("/runs/{run_id}")
def read_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    run = workflows.get_run(db, run_id)
    return {"run": workflows.run_dict(run), "live": workflowrun.is_live(run_id), "stepRuns": workflows.step_runs(db, run_id)}


@router.post("/runs/{run_id}/stop")
def stop_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"run": workflows.run_dict(workflowrun.stop(db, run_id))}


@router.post("/runs/{run_id}/again")
def run_again(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"run": workflows.run_dict(workflowrun.again(db, run_id))}


@router.post("/runs/{run_id}/dismiss")
def dismiss_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    workflowrun.dismiss(db, run_id)
    return {"ok": True}


# One workflow.


@router.get("/{flow_id}")
def read(flow_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    flow = workflows.get(db, flow_id)
    return {"workflow": _one(db, flow), "runs": workflows.runs_of(db, flow.id)}


@router.patch("/{flow_id}")
def update(flow_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    flow = workflows.update(db, workflows.get(db, flow_id), payload)
    return {"workflow": _one(db, flow)}


@router.delete("/{flow_id}")
def delete(flow_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    workflows.delete(db, workflows.get(db, flow_id))
    return {"ok": True}


@router.post("/{flow_id}/duplicate")
def duplicate(flow_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"workflow": _one(db, workflows.duplicate(db, workflows.get(db, flow_id)))}


@router.get("/{flow_id}/export")
def export(flow_id: str, db: Session = Depends(get_db)) -> JSONResponse:
    flow = workflows.get(db, flow_id)
    name = agents.safe_name(flow.name, 60).encode("ascii", "ignore").decode() or "workflow"
    data, left_out = workflows.export_with_notes(db, flow)
    # The page's toast names what was left out; the header is ASCII, so the names travel as JSON with \u escapes.
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="{name}.workflow.json"',
                                       "X-Left-Out": json.dumps(left_out[:20])})


@router.post("/{flow_id}/run")
def run(flow_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"run": workflows.run_dict(workflowrun.start(db, flow_id, str(payload.get("request") or "")))}
