"""The chat beside an app: what it is told about the app before every turn.

A chat with `app_id` set (ChatSession.app_id) is about that app: the one
docked beside the app in Apps, or a chat that made or changed it. Before
each turn it is told the app's name and folder, its data files and record
collections, the size of its page, the errors the open page reported, and
how app pages are written (src/prompts/apps.md), so it can change the app
with the app tools (src/apptools.py) without being asked to look first.

Page errors are kept in memory only: an error is about the page on screen
now, and is gone once the page loads cleanly again.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from core.exceptions import AthenaError

#: Errors kept per app, newest last.
KEEP_ERRORS = 10

_lock = threading.Lock()
_errors: dict[str, list[dict[str, Any]]] = {}


def _key(app_id: str) -> str:
    return str(app_id or "").lower()


def set_errors(app_id: str, errors: Any) -> list[dict[str, Any]]:
    """What the open page reported since it last loaded (it sends them all each time)."""
    clean = []
    for item in errors if isinstance(errors, list) else []:
        text = str(item.get("message") if isinstance(item, dict) else item or "").strip()
        if text:
            clean.append({"message": text[:500], "at": int(item.get("at") or 0) if isinstance(item, dict) else int(time.time() * 1000)})
    with _lock:
        if clean:
            _errors[_key(app_id)] = clean[-KEEP_ERRORS:]
        else:
            _errors.pop(_key(app_id), None)
        return list(_errors.get(_key(app_id), []))


def errors(app_id: str) -> list[dict[str, Any]]:
    with _lock:
        return list(_errors.get(_key(app_id), []))


def rename(old: str, new: str) -> None:
    with _lock:
        if _key(old) in _errors:
            _errors[_key(new)] = _errors.pop(_key(old))


def context(vault: Path, app_id: str) -> str:
    """The block added to the system prompt, or "" when the app is gone."""
    from src import apppage, apps, apptools

    try:
        app = apps.get_app(vault.resolve(), app_id)
        data = apps.read_data(vault.resolve(), app["id"])
        records = apps.all_records(vault.resolve(), app["id"])
    except AthenaError:
        return ""
    lines = [f"# This chat is about the app \"{app['name']}\"",
             f"The person has this chat open beside the app {app['id']} ({app['kindLabel']}, folder Vault/{app['folder']}). "
             "\"The app\", \"the page\" and \"the dashboard\" mean it. Change it with app_page_edit (read the page with app_page_read "
             "first), save its data with app_data_write, and its records with app_write. Every change can be undone."]
    if app.get("description"):
        lines.append(f"What it is for: {app['description']}")
    empty = apppage.EMPTY_MARK in app["html"] or not app["html"].strip()
    lines.append("Its page is empty: write it with app_page_write." if empty else f"Its page is {len(app['html']):,} characters.")
    if data:
        lines.append("Data files: " + "; ".join(f"{n} ({d.get('total', 0)} rows: {', '.join((d.get('columns') or [])[:12])})" for n, d in data.items()))
    if app.get("source"):
        lines.append(f"Data source: Vault/{app['source']}")
    if records:
        lines.append("Record collections: " + ", ".join(f"{k} ({len(v)})" for k, v in records.items()))
    reported = errors(app["id"])
    if reported:
        lines.append("The open page reported these errors:\n" + "\n".join(f"- {e['message']}" for e in reported[-5:]))
    return "\n".join(lines) + "\n\n" + apptools.guide()
