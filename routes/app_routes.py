"""Apps: the gallery, templates, the framed page, records, data files, versions and page errors.

Apps are made and changed by chat (src/apptools.py): the chat docked beside an
app, or any chat. "Describe your own" makes an empty app here, and the page
opens it with its chat and sends the description as the first message.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from core.database import get_db, get_pref
from core.exceptions import BadRequest
from src import appchat, apppage, apps

router = APIRouter(prefix="/apps", tags=["apps"])

TEMPLATES = [
    {"kind": "dashboard", "label": "Dashboard", "line": "Tiles and charts over your rows or a Vault file"},
    {"kind": "tasks", "label": "Tasks", "line": "A to-do list with due dates"},
    {"kind": "tracker", "label": "Tracker", "line": "Rows with your own fields and a chart"},
    {"kind": "docs", "label": "Docs", "line": "Documents with markdown pages"},
]


def _vault(db: Session) -> Path:
    return apps.vault_root(get_pref(db, "vaultPath"))


def _publish(app_id: str, change: str, client: Any = None) -> None:
    from src import live

    live.publish("apps", {"app": app_id, "change": change, "client": str(client or "")[:40]})


def _touch(rel: str) -> None:
    from src import vaultservice

    vaultservice.touch(rel)


def _retie(old: str, new: str) -> None:
    """A renamed app keeps its chats."""
    from sqlalchemy import update as sql_update

    from core import database as dbm
    from core.database import ChatSession

    dbm.engine()
    db = dbm.SessionLocal()
    try:
        db.execute(sql_update(ChatSession).where(ChatSession.app_id == old).values(app_id=new[:80]))
        db.commit()
    finally:
        db.close()
    appchat.rename(old, new)


@router.get("")
def list_apps(db: Session = Depends(get_db)) -> dict[str, Any]:
    raw = get_pref(db, "vaultPath")
    if not raw or not Path(raw).is_dir():
        return {"apps": [], "templates": TEMPLATES, "vault": False}
    vault = _vault(db)
    return {"apps": apps.list_apps(vault), "templates": TEMPLATES, "vault": True}


@router.post("")
def create(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """A new app from a template, or (kind "custom" with `describe`) an empty
    one, which its chat writes: the page sends the description as the chat's
    first message."""
    vault = _vault(db)
    kind = str(payload.get("kind") or "")
    name = str(payload.get("name") or "").strip() or next((t["label"] for t in TEMPLATES if t["kind"] == kind), "")
    if kind == "custom":
        describe = str(payload.get("describe") or "").strip()
        if not describe:
            raise BadRequest("Say what the app should do.")
        app = apps.create_app(vault, name or "New app", "custom", apppage.empty_page("Writing this app..."), description=describe[:apps.MAX_DESCRIPTION])
        _touch(f"{app['folder']}/{apps.PAGE}")
        _publish(app["id"], "created")
        return {"app": app}
    if kind not in {t["kind"] for t in TEMPLATES}:
        raise BadRequest("Pick a template.")
    source = str(payload.get("source") or "").strip() if kind == "dashboard" else ""
    app = apps.create_app(vault, name, kind, apppage.template(kind), description=str(payload.get("description") or ""), source=source)
    _touch(f"{app['folder']}/{apps.PAGE}")
    _publish(app["id"], "created")
    return {"app": app}


@router.get("/{app_id}")
def get_app(app_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    app = apps.get_app(_vault(db), app_id)
    return {"app": {**app, "dataFiles": apps.data_files(_vault(db), app["id"]), "errors": appchat.errors(app["id"])}}


@router.patch("/{app_id}")
def update(app_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    app = apps.update_app(_vault(db), app_id, {k: payload[k] for k in ("name", "description", "source") if k in payload})
    _publish(app["id"], "app")
    if app["id"] != app_id:
        _retie(app_id, app["id"])
        _publish(app_id, "renamed")
    return {"app": app}


@router.delete("/{app_id}")
def delete(app_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    result = apps.delete_app(_vault(db), app_id)
    appchat.set_errors(app_id, [])
    _publish(app_id, "deleted")
    return {"ok": True, **result}


@router.get("/{app_id}/page")
def page(app_id: str, theme: str = "light", db: Session = Depends(get_db)) -> HTMLResponse:
    """The page in its sandbox: inline script and style may run, nothing may be
    fetched, only Project Athena may frame it."""
    app = apps.get_app(_vault(db), app_id)
    html = app["html"] or apppage.empty_page("This app has no page yet. Describe it below.")
    return HTMLResponse(apppage.render(html, theme=theme, title=app["name"]), headers={
        "Content-Security-Policy": apppage.POLICY, "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "no-store",
    })


@router.get("/{app_id}/data")
def data(app_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return apps.data_for(_vault(db), app_id)


@router.get("/{app_id}/records/{collection}")
def records(app_id: str, collection: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"records": apps.list_records(_vault(db), app_id, collection)}


@router.post("/{app_id}/records/{collection}")
def save_record(app_id: str, collection: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    vault = _vault(db)
    record = payload.get("record")
    saved = apps.save_record(vault, app_id, collection, record)
    _touch(saved["path"])
    _publish(app_id, "records", payload.get("client"))
    return {"record": saved}


@router.post("/{app_id}/records/{collection}/{record_id}/rename")
def rename_record(app_id: str, collection: str, record_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The record's file named after its title (or `to`)."""
    vault = _vault(db)
    moved = apps.rename_record(vault, app_id, collection, record_id, str(payload.get("to") or "") or None)
    for rel in (moved.get("oldPath"), moved["path"]):
        if rel:
            _touch(rel)
    _publish(app_id, "records", payload.get("client"))
    return {"record": moved}


@router.delete("/{app_id}/records/{collection}/{record_id}")
def delete_record(app_id: str, collection: str, record_id: str, client: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    vault = _vault(db)
    result = apps.delete_record(vault, app_id, collection, record_id)
    for rel in result["paths"]:
        _touch(rel)
    _publish(app_id, "records", client)
    return result


@router.get("/{app_id}/versions")
def versions(app_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"versions": apps.versions(_vault(db), app_id)}


@router.post("/{app_id}/undo")
def undo(app_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    app = apps.undo(_vault(db), app_id)
    _touch(f"{app['folder']}/{apps.PAGE}")
    _publish(app["id"], "page")
    return {"app": app}


@router.post("/{app_id}/undo-change")
def undo_change(app_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Take back what one chat answer changed on the page (its key is the answer's)."""
    app = apps.undo_change(_vault(db), app_id, str(payload.get("key") or ""))
    _touch(f"{app['folder']}/{apps.PAGE}")
    _publish(app["id"], "page")
    return {"app": app}


@router.post("/{app_id}/versions/{version_id}/restore")
def restore(app_id: str, version_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    app = apps.restore(_vault(db), app_id, version_id)
    _touch(f"{app['folder']}/{apps.PAGE}")
    _publish(app["id"], "page")
    return {"app": app}


@router.post("/{app_id}/errors")
def page_errors(app_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """What the open page reported since it loaded, for the app's chat. Kept in memory only."""
    app = apps.get_app(_vault(db), app_id)
    return {"errors": appchat.set_errors(app["id"], payload.get("errors"))}
