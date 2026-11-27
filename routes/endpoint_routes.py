"""Model servers: list, add (with a check of the address), remove."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.database import get_db
from routes import chat_routes
from src import endpoints

router = APIRouter(prefix="/endpoints", tags=["endpoints"])


@router.get("")
def list_endpoints(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"endpoints": [endpoints.info(row) for row in endpoints.all_endpoints(db)]}


@router.post("")
async def add_endpoint(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    row, models = await endpoints.add(db, payload)
    chat_routes.forget_models()
    return {"endpoint": endpoints.info(row),
            "models": [{"model": m, "display": endpoints.short_name(m)} for m in models]}


@router.delete("/{endpoint_id}")
def remove_endpoint(endpoint_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    endpoints.remove(db, endpoint_id)
    chat_routes.forget_models()
    return {"ok": True}
