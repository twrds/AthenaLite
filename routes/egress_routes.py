"""The egress log, for Settings, Privacy."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core import netlog
from core.database import get_db

router = APIRouter(prefix="/egress", tags=["egress"])


@router.get("/log")
def log(days: int = netlog.KEEP_DAYS, limit: int = 300, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"entries": netlog.entries(db, days=days, limit=limit), **netlog.summary(db)}


@router.get("/summary")
def summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    return netlog.summary(db)


@router.delete("/log")
def clear(db: Session = Depends(get_db)) -> dict[str, Any]:
    netlog.clear(db)
    return netlog.summary(db)
