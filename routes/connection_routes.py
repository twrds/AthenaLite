"""Settings, Connections: list, detect what was pasted, add, change, check again, remove.

Keys are taken in and never given back: a connection says only whether it has one."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.database import get_db
from src import connections

router = APIRouter(prefix="/connections", tags=["connections"])


@router.get("")
def listing(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"connections": connections.listing(db)}


@router.post("/detect")
def detect(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """What a pasted text is, and for a command exactly what would run. Nothing is started."""
    return {"found": connections.detect(str(payload.get("text") or ""))}


@router.post("")
def add(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    row = connections.add(db, payload)
    return {"connection": connections.to_dict(row)}


@router.patch("/{connection_id}")
def change(connection_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    row = connections.update(db, connections.get(db, connection_id), payload)
    return {"connection": connections.to_dict(row)}


@router.post("/{connection_id}/refresh")
def refresh(connection_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    row = connections.refresh(db, connections.get(db, connection_id))
    return {"connection": connections.to_dict(row)}


@router.delete("/{connection_id}")
def remove(connection_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    connections.remove(db, connections.get(db, connection_id))
    return {"ok": True}
