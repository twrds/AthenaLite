"""Settings, Skills: list, look before installing (a GitHub link, a folder, a
zip), install what was shown, read, on and off, remove."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, File, UploadFile
from sqlalchemy.orm import Session

from core.database import get_db
from core.exceptions import BadRequest
from src import skills

router = APIRouter(prefix="/skills", tags=["skills"])


@router.get("")
def listing(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"skills": skills.listing(db)}


@router.post("/preview")
async def preview(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Read a skill from a GitHub link or a folder and hold it. Nothing is installed."""
    if payload.get("folder"):
        import asyncio

        bundle = await asyncio.to_thread(skills.from_folder, str(payload["folder"]))
    else:
        found = await skills.from_github(db, str(payload.get("link") or ""))
        if isinstance(found, dict):
            return found
        bundle = found
    return skills.stage(bundle)


@router.post("/preview-zip")
async def preview_zip(file: UploadFile = File(...)) -> dict[str, Any]:
    data = await file.read(skills.MAX_ZIP_BYTES + 1)
    if not data:
        raise BadRequest("That file is empty.")
    return skills.stage(skills.from_zip(data, file.filename or "skill.zip"))


@router.post("/install")
def install(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"skill": skills.install(db, str(payload.get("token") or ""), replace=payload.get("replace") is True)}


@router.get("/{name}")
def read(name: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return skills.read(db, name)


@router.patch("/{name}")
def change(name: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    if "enabled" not in payload:
        raise BadRequest("Say whether it is on.")
    return {"skill": skills.set_enabled(db, name, bool(payload["enabled"]))}


@router.delete("/{name}")
def remove(name: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    skills.remove(db, name)
    return {"ok": True}
