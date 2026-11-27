"""First run: the Vault and the model."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.database import get_db, get_pref
from src import firstrun

router = APIRouter(prefix="/setup", tags=["setup"])


@router.get("/vaults")
def vaults(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {
        "vaults": firstrun.discover_vaults(),
        "current": firstrun.vault_info(get_pref(db, "vaultPath")),
        "suggested": firstrun.display_path(firstrun.default_new_vault()),
    }


@router.post("/vault")
def choose_vault(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    vault = firstrun.choose_vault(db, payload.get("path"), create=bool(payload.get("create")))
    return {"vault": vault}


@router.get("/models")
async def models() -> dict[str, Any]:
    return {
        "local": await firstrun.detect_models(),
        "cloud": [{"provider": key, **value} for key, value in firstrun.CLOUD_PROVIDERS.items()],
    }


@router.post("/model")
def choose_model(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"model": firstrun.save_model(db, payload)}


@router.post("/done")
def done(db: Session = Depends(get_db)) -> dict[str, Any]:
    firstrun.finish(db)
    return {"ok": True}
