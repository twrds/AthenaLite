"""Preferences the page may change. Each key has its own check; anything not
listed here cannot be written from the page."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from sqlalchemy.orm import Session

from core import netlog
from core.database import get_db, get_pref, set_pref
from core.exceptions import BadRequest, HostOnly
from src import devices

router = APIRouter(tags=["prefs"])

_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")

DEFAULTS: dict[str, Any] = {
    "theme": "system",
    "networkPolicy": "open",
    "allowedHosts": [],
    "egressLog": "public",
    "chatWeb": True,
    "permissionMode": "auto",
    "searchEngine": "duckduckgo",
    "searxngUrl": "",
    # Mail. Same names and meanings as the mail backend reads.
    "mailRender": "always",
    "mailKeepAttachments": "new",
    "mailAutoFetch": True,
    "mailPollSeconds": 300,
    "mailIdle": True,
    "mailSendMode": "undo",
    "mailSendDelay": 300,
    "mailMarkRead": True,
    "mailSyncLimit": 50,
    # Mail: save attachments of new mail into the Vault (src/mailsave.py): off, all or senders.
    "mailSaveAttachments": "off",
    "mailSaveSenders": [],
    "mailSaveFolder": "Attachments",
    # Calendar: how often calendar links and CalDAV calendars are read again.
    "calendarRefreshMinutes": 15,
    # Calendar: week and month leave out the weekend.
    "calendarWeekdays": False,
    # Ask GitHub once a day whether there is newer code (src/updates.py).
    "updateCheck": True,
    # Memory (src/memory.py): use it, learn from chats, and review every this many messages.
    "memoryUse": True,
    "memoryLearn": True,
    "memoryEvery": 6,
    # Python runs in Docker when it is ready (src/dockerbox.py), unless this is off.
    "pythonDocker": True,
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


def _bool(value: Any) -> bool:
    if not isinstance(value, bool):
        raise BadRequest("Use true or false.")
    return value


def _mode(value: Any) -> str:
    if value not in ("auto", "ask"):
        raise BadRequest("Permissions are auto or ask.")
    return value


def _engine(value: Any) -> str:
    if value not in ("duckduckgo", "searxng", "brave"):
        raise BadRequest("Web search is DuckDuckGo, SearXNG or Brave.")
    return value


def _url(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    if text and not re.match(r"^https?://[^\s/]+", text):
        raise BadRequest("Use a full address, such as http://127.0.0.1:8888.")
    return text


def _save_folder(value: Any) -> str:
    from src import mailsave

    return mailsave.clean_folder(value)


def _senders(value: Any) -> list[str]:
    from src import mailsave

    return mailsave.clean_senders(value)


def _choice(*allowed: str):
    def check(value: Any) -> str:
        if value not in allowed:
            raise BadRequest(f"Use one of: {', '.join(allowed)}.")
        return value

    return check


def _int_between(low: int, high: int):
    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise BadRequest(f"Use a whole number from {low} to {high}.")
        return value

    return check


CHECKS = {"theme": _theme, "networkPolicy": _policy, "allowedHosts": _hosts, "egressLog": _keep,
          "chatWeb": _bool, "permissionMode": _mode, "searchEngine": _engine, "searxngUrl": _url,
          "mailRender": _choice("always", "blocked", "text"), "mailKeepAttachments": _choice("new", "all", "off"),
          "mailAutoFetch": _bool, "mailPollSeconds": _int_between(60, 3600), "mailIdle": _bool,
          "mailSendMode": _choice("undo", "confirm", "immediate"), "mailSendDelay": _int_between(0, 600),
          "mailMarkRead": _bool, "mailSyncLimit": _int_between(10, 500), "updateCheck": _bool,
          "mailSaveAttachments": _choice("off", "all", "senders"), "mailSaveSenders": _senders, "mailSaveFolder": _save_folder,
          "calendarRefreshMinutes": _int_between(5, 1440), "calendarWeekdays": _bool,
          "memoryUse": _bool, "memoryLearn": _bool, "memoryEvery": _int_between(3, 30), "pythonDocker": _bool}


def public_prefs(db: Session) -> dict[str, Any]:
    return {key: get_pref(db, key, default) for key, default in DEFAULTS.items()}


@router.get("/prefs")
def read_prefs(db: Session = Depends(get_db)) -> dict[str, Any]:
    return public_prefs(db)


@router.post("/prefs/search-key")
def save_search_key(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The Brave Search key, stored encrypted. An empty key removes it."""
    from core.database import set_secret

    key = str(payload.get("key") or "").strip()
    if key and len(key) < 8:
        raise BadRequest("Paste the whole key.")
    set_secret(db, "search.braveKey", key)
    db.commit()
    return {"saved": bool(key)}


@router.get("/prefs/search-key")
def has_search_key(db: Session = Depends(get_db)) -> dict[str, Any]:
    from core.database import get_secret

    return {"saved": bool(get_secret(db, "search.braveKey"))}


#: Settings that change this computer: other devices see them but cannot change them.
HOST_ONLY = frozenset({"networkPolicy", "allowedHosts", "egressLog", "pythonDocker", "updateCheck", "searchEngine", "searxngUrl"})


@router.patch("/prefs")
def write_prefs(request: Request, changes: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    unknown = [key for key in changes if key not in CHECKS]
    if unknown:
        raise BadRequest(f"Cannot change: {', '.join(sorted(unknown))}.")
    if devices.is_remote(request) and HOST_ONLY.intersection(changes):
        raise HostOnly()
    checked = {key: CHECKS[key](value) for key, value in changes.items()}
    for key, value in checked.items():
        set_pref(db, key, value)
    db.commit()
    if "egressLog" in checked:
        netlog.configure(checked["egressLog"])
    return public_prefs(db)
