"""Preferences the page may change. Each key has its own check; anything not
listed here cannot be written from the page."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core import netlog
from core.database import get_db, get_pref, set_pref
from core.exceptions import BadRequest

router = APIRouter(tags=["prefs"])

_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")

DEFAULTS: dict[str, Any] = {
    "theme": "system",
    "networkPolicy": "open",
    "allowedHosts": [],
    "egressLog": "public",
}


def _theme(value: Any) -> str:
    if value not in ("light", "dark", "system"):
        raise BadRequest("Theme is light, dark or system.")
    return value


def _policy(value: Any) -> str:
    if value not in ("open", "allowed", "loopback"):
        raise BadRequest("Unknown network setting.")
    return value


def _hosts(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 200:
        raise BadRequest("Allowed places is a list of up to 200 host names.")
    hosts: list[str] = []
    for item in value:
        host = str(item or "").strip().lower().rstrip(".")
        host = re.sub(r"^https?://", "", host).split("/", 1)[0].split(":", 1)[0]
        if not _HOST.match(host):
            raise BadRequest(f"'{item}' is not a host name.")
        if host not in hosts:
            hosts.append(host)
    return hosts


def _keep(value: Any) -> str:
    if value not in netlog.KEEP_VALUES:
        raise BadRequest("The log keeps public, all or off.")
    return value


CHECKS = {"theme": _theme, "networkPolicy": _policy, "allowedHosts": _hosts, "egressLog": _keep}


def public_prefs(db: Session) -> dict[str, Any]:
    return {key: get_pref(db, key, default) for key, default in DEFAULTS.items()}


@router.get("/prefs")
def read_prefs(db: Session = Depends(get_db)) -> dict[str, Any]:
    return public_prefs(db)


@router.patch("/prefs")
def write_prefs(changes: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    unknown = [key for key in changes if key not in CHECKS]
    if unknown:
        raise BadRequest(f"Cannot change: {', '.join(sorted(unknown))}.")
    checked = {key: CHECKS[key](value) for key, value in changes.items()}
    for key, value in checked.items():
        set_pref(db, key, value)
    db.commit()
    if "egressLog" in checked:
        netlog.configure(checked["egressLog"])
    return public_prefs(db)
