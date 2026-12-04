"""Chat: sessions, the answer stream, confirmations, attachments, models,
and opening the files an answer made."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, File, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from sqlalchemy.orm import Session

from core.database import get_db, get_pref, now_ms, set_pref
from core.exceptions import AthenaError, BadRequest
from routes.live_routes import SSE_HEADERS
from src import apppage, chat, chatindex, chatrefs, chattools, firstrun

router = APIRouter(prefix="/chat", tags=["chat"])

UPLOAD_LIMIT = 50 * 1024 * 1024
MODELS_CACHE_SECONDS = 30
_models_cache: dict[str, Any] = {"at": 0.0, "value": None}


@router.get("/sessions")
def sessions(app: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    """Recent chats; with `app`, the chats about that app, newest first."""
    return {"sessions": chat.list_sessions(db, app_id=app or None)}


@router.get("/search")
def search(q: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    """Every chat whose messages or answers match `q`, newest first."""
    return {"results": chatindex.search(db, q[:500])}


@router.get("/mentions")
def mentions(q: str = "", session: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    """What an @ in the composer can name: Vault files, mail and other chats."""
    return chatrefs.suggest(db, q[:500], session_id=session or None)


@router.post("/sessions")
def create(payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    """A new chat. With `app`, it is about that app (the chat beside it), and
    with `model`, it starts on that model."""
    app_id = str(payload.get("app") or "").strip() or None
    if app_id:
        from core.database import get_pref
        from src import apps

        app_id = apps.get_app(apps.vault_root(get_pref(db, "vaultPath")), app_id)["id"]
    session = chat.create_session(db, payload.get("title"), app_id=app_id)
    model = payload.get("model")
    if isinstance(model, dict) and model.get("provider") and model.get("model"):
        session.model_json = json.dumps(model)
        db.commit()
    return {"session": chat.session_summary(session)}


@router.post("/reasoning")
def reasoning(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """How much a model thinks: `{model, level}`, kept per model."""
    model = payload.get("model")
    return {"choices": chat.set_reasoning(db, model if isinstance(model, dict) else None, payload.get("level"))}


@router.get("/sessions/{session_id}")
def read(session_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    session = chat.get_session(db, session_id)
    return {"session": chat.session_summary(session), "messages": chat.transcript(db, session_id)}


@router.patch("/sessions/{session_id}")
def update(session_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    session = chat.get_session(db, session_id)
    if "title" in payload:
        title = str(payload["title"] or "").strip()
        if not title:
            raise BadRequest("Give the chat a name.")
        session.title = title[:200]
    if "model" in payload:
        model = payload["model"]
        if model is not None and not (isinstance(model, dict) and model.get("provider") and model.get("model")):
            raise BadRequest("Choose a model from the list.")
        session.model_json = json.dumps(model) if model else None
    if "memory" in payload:
        # "Don't use memory in this chat": nothing is read or learned here.
        session.memory_off = None if payload["memory"] else True
    session.updated_at = now_ms()
    db.commit()
    return {"session": chat.session_summary(session)}


@router.delete("/sessions/{session_id}")
def delete(session_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    if chat.is_running(session_id):
        chat.request_stop(session_id)
    chat.delete_session(db, session_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/messages")
async def send(session_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> StreamingResponse:
    chat.get_session(db, session_id)
    if chat.is_running(session_id):
        raise BadRequest("This chat is still answering. Stop it or wait.")
    attachments = _checked_attachments(db, payload.get("attachments") or [])
    references = chatrefs.checked(payload.get("references") or [])
    web = bool(payload.get("web", True))
    mode = "ask" if payload.get("mode") == "ask" else "auto"
    set_pref(db, "chatWeb", web)
    set_pref(db, "permissionMode", mode)
    db.commit()

    async def events():
        try:
            async for event in chat.run_turn(session_id, str(payload.get("text") or ""), attachments=attachments,
                                             references=references, web=web, mode=mode):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except AthenaError as exc:
            yield f"data: {json.dumps({'type': 'error', 'message': exc.message, 'kind': exc.kind})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/sessions/{session_id}/retry")
async def retry(session_id: str, payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> StreamingResponse:
    """Answer the chat's last message again, in place of a failed or stopped answer."""
    chat.get_session(db, session_id)
    if chat.is_running(session_id):
        raise BadRequest("This chat is still answering. Stop it or wait.")
    web = bool(payload.get("web", get_pref(db, "chatWeb", True)))
    mode = "ask" if payload.get("mode", get_pref(db, "permissionMode", "auto")) == "ask" else "auto"

    async def events():
        try:
            async for event in chat.run_turn(session_id, "", web=web, mode=mode, retry=True):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except AthenaError as exc:
            yield f"data: {json.dumps({'type': 'error', 'message': exc.message, 'kind': exc.kind})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/sessions/{session_id}/stop")
def stop(session_id: str) -> dict[str, Any]:
    chat.request_stop(session_id)
    return {"ok": True}


@router.post("/confirm/{confirm_id}")
def confirm(confirm_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not chat.answer_confirm(confirm_id, bool(payload.get("allow"))):
        raise BadRequest("That question is no longer waiting.")
    return {"ok": True}


@router.post("/sessions/{session_id}/folders")
def attach_folder(session_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    session = chat.get_session(db, session_id)
    raw = str(payload.get("path") or "").strip()
    if not raw:
        raise BadRequest("Type the folder's path.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise BadRequest("Use a full folder path, such as ~/Documents/Project.")
    path = path.resolve()
    if not path.is_dir():
        raise BadRequest("That folder does not exist.")
    if firstrun._forbidden(path, Path.home().resolve()):
        raise BadRequest("That folder cannot be attached. Pick one inside your home folder.")
    folders = json.loads(session.folders_json or "[]")
    if str(path) not in folders:
        folders.append(str(path))
    session.folders_json = json.dumps(folders)
    db.commit()
    return {"session": chat.session_summary(session)}


@router.delete("/sessions/{session_id}/folders")
def detach_folder(session_id: str, path: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    session = chat.get_session(db, session_id)
    session.folders_json = json.dumps([p for p in json.loads(session.folders_json or "[]") if p != path])
    db.commit()
    return {"session": chat.session_summary(session)}


def _safe_name(name: str) -> str:
    base = Path(name or "file").name
    base = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", base).strip(" .") or "file"
    return base[:150]


@router.post("/upload")
async def upload(file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Save an uploaded file in the Vault's Attachments folder, where Obsidian
    keeps attachments too, and return it as an attachment for a message."""
    vault = get_pref(db, "vaultPath")
    if not vault or not Path(vault).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    folder = Path(vault) / "Attachments"
    folder.mkdir(exist_ok=True)
    name = _safe_name(file.filename or "file")
    target = folder / name
    stem, suffix = target.stem, target.suffix
    number = 2
    while target.exists():
        target = folder / f"{stem} {number}{suffix}"
        number += 1
    size = 0
    with target.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > UPLOAD_LIMIT:
                out.close()
                target.unlink(missing_ok=True)
                raise BadRequest("Files can be up to 50 MB.")
            out.write(chunk)
    return {"attachment": {"path": str(target), "name": target.name, "display": f"Vault/Attachments/{target.name}", "size": size}}


def _checked_attachments(db: Session, items: list[Any]) -> list[dict[str, Any]]:
    vault = get_pref(db, "vaultPath")
    ctx = chattools.ToolContext(vault=Path(vault) if vault else None)
    out = []
    for item in items[:10]:
        if not isinstance(item, dict):
            continue
        try:
            path = chattools.resolve(ctx, item.get("path"))
        except AthenaError:
            continue
        if path.is_file() and chattools.inside_roots(ctx, path):
            out.append({"path": str(path), "name": path.name, "display": chattools.display(ctx, path)})
    return out


# Models for the composer.


@router.get("/models")
async def models(refresh: bool = False, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Every model the composer can offer: models found on this computer, and
    the models of each saved model server."""
    from src import endpoints

    if not refresh and _models_cache["value"] is not None and time.monotonic() - _models_cache["at"] < MODELS_CACHE_SECONDS:
        value = _models_cache["value"]
    else:
        groups: list[dict[str, Any]] = []
        for server in await firstrun.detect_models():
            if server["models"]:
                groups.append({"label": server["label"], "kind": "local", "models": [
                    {"kind": "local", "provider": server["provider"], "baseUrl": server["baseUrl"], "label": server["label"],
                     "model": m["name"], "display": endpoints.short_name(m["name"])} for m in server["models"]]})
        rows = endpoints.all_endpoints(db)
        found = await asyncio.gather(*(endpoints.models_of(row) for row in rows))
        for row, names in zip(rows, found, strict=True):
            kind = endpoints.kind_of(row.provider, row.base_url)
            groups.append({"label": row.label, "kind": kind, "endpointId": row.id, "reachable": bool(names), "models": [
                {"kind": kind, "endpointId": row.id, "provider": row.provider, "baseUrl": row.base_url, "label": row.label,
                 "host": endpoints.host_of(row.base_url), "model": n, "display": endpoints.short_name(n)} for n in names]})
        value = {"groups": groups}
        _models_cache.update(at=time.monotonic(), value=value)
    return {**value, "default": firstrun.model_info(db)}


def forget_models() -> None:
    """Drop the cached list, after a server is added or removed."""
    _models_cache.update(at=0.0, value=None)


# Opening files an answer made. Only inside the Vault or attached folders.


def _checked_path(db: Session, raw: str, session_id: str | None) -> Path:
    vault = get_pref(db, "vaultPath")
    folders: list[Path] = []
    if session_id:
        folders = [Path(p) for p in json.loads(chat.get_session(db, session_id).folders_json or "[]")]
    ctx = chattools.ToolContext(vault=Path(vault) if vault else None, folders=folders)
    path = chattools.resolve(ctx, raw)
    if not chattools.inside_roots(ctx, path) or not path.exists():
        raise BadRequest("That file is not in your Vault or an attached folder.")
    return path


def _launch(args: list[str]) -> None:
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


@router.post("/files/open")
async def open_file(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    path = _checked_path(db, str(payload.get("path") or ""), payload.get("sessionId"))
    if sys.platform == "darwin":
        _launch(["open", str(path)])
    elif os.name == "nt":
        await asyncio.to_thread(os.startfile, str(path))  # type: ignore[attr-defined]
    else:
        _launch(["xdg-open", str(path)])
    return {"ok": True}


@router.get("/answer-frame")
def answer_frame(theme: str = "light") -> HTMLResponse:
    """The frame for a diagram or small app in an answer (static/js/chatui/answerframe.js): the app
    kit's sandbox, with no network. The block's HTML arrives by message, not in this page."""
    return HTMLResponse(apppage.widget_page(theme), headers={
        "Content-Security-Policy": apppage.POLICY, "X-Frame-Options": "SAMEORIGIN", "Cache-Control": "no-store",
    })


@router.get("/files/download")
def download_file(path: str, sessionId: str | None = None, db: Session = Depends(get_db)) -> FileResponse:  # noqa: N803
    """The file itself, for another device, where Open and Show in folder would act on this computer."""
    target = _checked_path(db, path, sessionId)
    if not target.is_file():
        raise BadRequest("That is a folder, not a file.")
    return FileResponse(target, media_type="application/octet-stream", filename=target.name,
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@router.post("/files/reveal")
async def reveal_file(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    path = _checked_path(db, str(payload.get("path") or ""), payload.get("sessionId"))
    if sys.platform == "darwin":
        _launch(["open", "-R", str(path)])
    elif os.name == "nt":
        _launch(["explorer", f"/select,{path}"])
    else:
        _launch(["xdg-open", str(path.parent)])
    return {"ok": True}
