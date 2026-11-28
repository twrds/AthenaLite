"""Agents: the library, the editor's saves, templates, import and export,
and runs (start, watch live, answer an OK, stop, run again)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from core.database import get_db, get_pref
from core.exceptions import BadRequest
from routes.live_routes import SSE_HEADERS
from src import agentrun, agents, chat, connections, skills

router = APIRouter(prefix="/agents", tags=["agents"])

#: An exported agent is small; anything bigger is not one.
IMPORT_LIMIT = 200_000


@router.get("")
def library(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"agents": agents.listing(db), "needs": agents.needs(db), "templates": agents.templates(db),
            "abilities": [{k: a[k] for k in ("key", "label", "words") if k in a} | {"needs": a.get("needs", []), "service": a.get("service", "")}
                          for a in agents.ABILITIES],
            "services": {k: v for k, v in agents.services(db).items() if k != "connectionNames"},
            "skills": [{"name": s["name"], "title": s["title"], "description": s["description"]} for s in skills.enabled(db)],
            "connections": [{"id": c["id"], "name": c["name"], "kindLabel": c["kindLabel"], "enabled": c["enabled"], "toolCount": c["toolCount"]}
                            for c in connections.listing(db)]}


@router.post("")
def create(payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    if payload.get("template"):
        agent = agents.from_template(db, str(payload["template"]))
    elif payload.get("fromSkill"):
        agent = agents.from_skill(db, str(payload["fromSkill"]))
    else:
        agent = agents.create(db, {k: v for k, v in payload.items() if k not in ("template", "fromSkill")})
    return {"agent": agents.to_dict(agent, services=agents.services(db))}


@router.post("/import")
def import_agent(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    if len(json.dumps(payload, ensure_ascii=False)) > IMPORT_LIMIT:
        raise BadRequest("That file is too big to be an agent.")
    agent = agents.import_agent(db, payload.get("agent"))
    return {"agent": agents.to_dict(agent, services=agents.services(db))}


# Runs. Declared before /{agent_id} so "runs" is never read as an agent id.


@router.get("/runs/{run_id}")
def read_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    run = agents.get_run(db, run_id)
    messages = chat.transcript(db, run.session_id) if run.session_id else []
    # The task as given names the run folder in full; it is shown as Vault/... like the run itself.
    vault = get_pref(db, "vaultPath")
    messages = [{**m, "text": agents.shown_paths(m.get("text") or "", vault)} if m.get("role") == "user" else m for m in messages]
    return {"run": agents.run_dict(run), "messages": messages, "live": agentrun.is_live(run_id)}


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, db: Session = Depends(get_db)) -> StreamingResponse:
    """Everything the run has said so far, then each new event, ending with
    `{type: "end", status}`. A run that is not working ends at once."""
    agents.get_run(db, run_id)
    live = agentrun.feed(run_id)

    async def events():
        if live is not None:
            async for event in live.follow():
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event.get("type") == "end":
                    return
        yield f"data: {json.dumps({'type': 'end', 'status': ''})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/runs/{run_id}/stop")
def stop_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"run": agents.run_dict(agentrun.stop(db, run_id))}


@router.post("/runs/{run_id}/answer")
def answer_run(run_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    agentrun.answer(db, run_id, bool(payload.get("allow")))
    return {"ok": True}


@router.post("/runs/{run_id}/again")
def run_again(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"run": agents.run_dict(agentrun.again(db, run_id))}


@router.post("/runs/{run_id}/dismiss")
def dismiss_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    agentrun.dismiss(db, run_id)
    return {"ok": True}


# One agent.


@router.get("/{agent_id}")
def read(agent_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    agent = agents.get(db, agent_id)
    running = agent.id in agents.running_ids(db)
    return {"agent": agents.to_dict(agent, running=running, services=agents.services(db)), "runs": agents.runs_of(db, agent.id)}


@router.patch("/{agent_id}")
def update(agent_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    agent = agents.update(db, agents.get(db, agent_id), payload)
    return {"agent": agents.to_dict(agent, running=agent.id in agents.running_ids(db), services=agents.services(db))}


@router.delete("/{agent_id}")
def delete(agent_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    agents.delete(db, agents.get(db, agent_id))
    return {"ok": True}


@router.post("/{agent_id}/duplicate")
def duplicate(agent_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"agent": agents.to_dict(agents.duplicate(db, agents.get(db, agent_id)), services=agents.services(db))}


@router.get("/{agent_id}/export")
def export(agent_id: str, db: Session = Depends(get_db)) -> JSONResponse:
    agent = agents.get(db, agent_id)
    name = agents.safe_name(agent.name, 60) or "agent"
    return JSONResponse(agents.export(agent), headers={"Content-Disposition": f'attachment; filename="{name.encode("ascii", "ignore").decode() or "agent"}.agent.json"'})


@router.post("/{agent_id}/run")
def run(agent_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"run": agents.run_dict(agentrun.start(db, agent_id, str(payload.get("task") or "")))}
