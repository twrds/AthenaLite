"""Updates: what is running here, whether GitHub has newer code, and updating."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from src import updates

router = APIRouter(tags=["updates"])


@router.get("/updates")
def read_updates() -> dict[str, Any]:
    return updates.view()


@router.post("/updates/check")
async def check_now() -> dict[str, Any]:
    await updates.check()
    return updates.view()


@router.post("/updates/apply")
async def apply_update() -> dict[str, Any]:
    result = await updates.apply()
    return {**updates.view(), "restarting": result.get("restarting", False)}
