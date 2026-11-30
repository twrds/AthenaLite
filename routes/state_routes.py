"""What the page needs to start: version, whether first run is done, the
public preferences, the Vault, the model, today's egress count and the tokens generated."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core import config, netlog
from core.database import get_db, get_pref
from routes.prefs_routes import public_prefs
from src import firstrun, tokencount, updates

router = APIRouter(tags=["state"])


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "version": config.VERSION}


@router.get("/state")
def state(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {
        "version": config.VERSION,
        "setupDone": bool(get_pref(db, "setupDoneAt")),
        "prefs": public_prefs(db),
        "vault": firstrun.vault_info(get_pref(db, "vaultPath")),
        "model": firstrun.model_info(db),
        "egress": netlog.summary(db),
        "update": updates.summary(),
        "tokens": tokencount.summary(),
    }


@router.get("/tokens")
def tokens() -> dict[str, Any]:
    """Tokens the models wrote: `{total, today, week}` (week is the last 7 days)."""
    return tokencount.summary()
