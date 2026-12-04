"""What the phone's Home shows under "Pick up where you left off" (`GET /api/recent`):
the latest chat, the latest agent or workflow run that finished or waits for the
person, and the latest app that changed. Each with where it opens on a phone.

Only the person's own work, nothing suggested. A part with nothing in it is left
out, so a new install shows no cards.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import AgentRun, WorkflowRun, get_pref
from core.exceptions import AthenaError
from src import apps, chat

#: Run states shown: a run that ended, or one waiting for the person.
SHOWN = ("done", "failed", "needs_you")


def _href(*parts: str) -> str:
    return "#/" + "/".join(quote(p, safe="") for p in parts if p)


def _vault_href(folder: str) -> str:
    return "#/vault/" + "/".join(quote(p, safe="") for p in folder.split("/") if p)


def latest_chat(db: Session) -> dict[str, Any] | None:
    found = chat.list_sessions(db, limit=1)
    if not found:
        return None
    c = found[0]
    return {"kind": "chat", "title": c["title"], "at": c["updatedAt"], "running": bool(c.get("running")),
            "href": _href("chat", c["id"])}


def latest_run(db: Session, vault: Path | None) -> dict[str, Any] | None:
    """An agent run on its own (not a step of a workflow), or a workflow run."""
    agent = db.scalars(select(AgentRun).where(AgentRun.status.in_(SHOWN), AgentRun.workflow_run_id.is_(None))
                       .order_by(AgentRun.created_at.desc()).limit(1)).first()
    flow = db.scalars(select(WorkflowRun).where(WorkflowRun.status.in_(SHOWN))
                      .order_by(WorkflowRun.created_at.desc()).limit(1)).first()
    at = lambda run: run.ended_at or run.created_at  # noqa: E731
    pick = max((r for r in (agent, flow) if r is not None), key=at, default=None)
    if pick is None:
        return None
    if isinstance(pick, AgentRun):
        # The run's chat holds its steps and answer, and a chat opens on a phone.
        href = _href("chat", pick.session_id) if pick.session_id else ""
        return {"kind": "run", "runKind": "agent", "name": pick.agent_name or "Agent", "status": pick.status,
                "at": at(pick), "href": href}
    href = ""
    if pick.folder:
        answer = f"{pick.folder.rstrip('/')}/Answer.md"
        href = _vault_href(answer if vault and (vault / answer).is_file() else pick.folder)
    return {"kind": "run", "runKind": "workflow", "name": pick.workflow_name or "Workflow", "status": pick.status,
            "at": at(pick), "href": href}


def latest_app(vault: Path | None) -> dict[str, Any] | None:
    if vault is None:
        return None
    found = apps.list_apps(vault)
    if not found:
        return None
    a = found[0]
    return {"kind": "app", "title": a.get("name") or a["id"], "at": a.get("updatedAt") or 0, "href": _href("apps", a["id"])}


def build(db: Session) -> dict[str, Any]:
    try:
        vault: Path | None = apps.vault_root(get_pref(db, "vaultPath"))
    except AthenaError:
        vault = None
    items = [i for i in (latest_chat(db), latest_run(db, vault), latest_app(vault)) if i]
    items.sort(key=lambda i: i["at"] or 0, reverse=True)
    return {"items": items}
