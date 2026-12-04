"""Home of Agents (`GET /api/home`), the phone's recent work (`GET /api/recent`) and schedules: list, add, change, delete,
Run now, Pause all, and Python for scheduled runs (Docker or contained, and
fetching the Python image)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.database import get_db, now_ms
from core.exceptions import BadRequest
from src import dockerbox, home, recent, scheduler

router = APIRouter(tags=["home"])


@router.get("/home")
def read_home(db: Session = Depends(get_db)) -> dict[str, Any]:
    return home.build(db)


@router.get("/recent")
def read_recent(db: Session = Depends(get_db)) -> dict[str, Any]:
    """The phone's Home: the latest chat, run and app, newest first (src/recent.py)."""
    return recent.build(db)


@router.get("/schedules")
def listing(db: Session = Depends(get_db)) -> dict[str, Any]:
    return scheduler.listing(db)


@router.post("/schedules")
def create(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = scheduler.create(db, payload)
    return {"schedule": scheduler.to_dict(s, scheduler.known_targets(db), now=now_ms())}


@router.post("/schedules/pause")
def pause(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    scheduler.set_paused(db, bool(payload.get("paused")))
    return scheduler.listing(db)


# Docker and Python (Settings, General). Plain `def`: the checks ask the docker command.


@router.get("/schedules/python")
def python(refresh: bool = False) -> dict[str, Any]:
    return dockerbox.status(refresh=refresh)


@router.post("/schedules/python/fetch")
def fetch_image() -> dict[str, Any]:
    try:
        return dockerbox.fetch()
    except RuntimeError as exc:
        raise BadRequest(str(exc)) from None


@router.patch("/schedules/{schedule_id}")
def update(schedule_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = scheduler.update(db, scheduler.get(db, schedule_id), payload)
    return {"schedule": scheduler.to_dict(s, scheduler.known_targets(db), now=now_ms())}


@router.delete("/schedules/{schedule_id}")
def delete(schedule_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    scheduler.delete(db, scheduler.get(db, schedule_id))
    return {"ok": True}


@router.post("/schedules/{schedule_id}/run")
def run_now(schedule_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    s = scheduler.get(db, schedule_id)
    started = scheduler.fire(db, s, force=True)
    if started is None:
        raise BadRequest(s.last_status or "It did not start.")
    return {"run": started}
