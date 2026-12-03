"""The Vault: browse, read, edit, search and link the files in the Obsidian folder."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, File, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from core.database import get_db, get_pref, set_pref
from core.exceptions import BadRequest
from src import vault, vaultservice

router = APIRouter(prefix="/vault", tags=["vault"])

#: Shown inside the page. Everything else is a download, so a file in the
#: Vault can never run as a page inside the app (an .html or .svg file could).
INLINE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".bmp": "image/bmp", ".pdf": "application/pdf"}


def _root(db: Session) -> Path:
    raw = get_pref(db, "vaultPath")
    if not raw or not Path(raw).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    return Path(raw)


@router.get("/tree")
def tree(path: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    return {"path": path, "name": root.name, "entries": vault.tree(root, path)}


@router.get("/file")
def read(path: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    data = vault.read(root, path)
    data["obsidianUri"] = vault.obsidian_uri(root, path)
    return data


@router.get("/raw")
def raw(path: str, db: Session = Depends(get_db)) -> FileResponse:
    root = _root(db)
    target = vault.safe_path(root, path)
    if not target.is_file():
        raise BadRequest("That file does not exist.")
    suffix = target.suffix.lower()
    if suffix in INLINE_TYPES:
        return FileResponse(target, media_type=INLINE_TYPES[suffix], headers={"Cache-Control": "no-cache"})
    return FileResponse(target, media_type="application/octet-stream", filename=target.name,
                        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})


@router.put("/file")
def write(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    rel = str(payload.get("path") or "")
    result = vault.write(root, rel, str(payload.get("text") or ""), expected_mtime=payload.get("expectedMtime"))
    vaultservice.touch(rel)
    return result


@router.post("/note")
def create_note(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    rel = vault.create_note(root, str(payload.get("folder") or ""), str(payload.get("title") or "").strip() or "Untitled")
    vaultservice.touch(rel)
    return {"path": rel}


UPLOAD_LIMIT = 50 * 1024 * 1024


@router.post("/upload")
async def upload(folder: str = "", file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """A file from this device or a phone, into a folder of the Vault. A name that is
    taken gets a number, so nothing is replaced."""
    root, target_dir = vault._writable(_root(db), folder)
    if not target_dir.is_dir():
        raise BadRequest("That folder does not exist.")
    # The part after the last / or \, read the same on every system (Path on Windows takes "a:" for a drive).
    base = re.split(r"[/\\]", file.filename or "file")[-1]
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", base).strip(" .")[:150] or "file"
    target = target_dir / name
    stem, suffix = target.stem, target.suffix
    number = 2
    while target.exists():
        target = target_dir / f"{stem} {number}{suffix}"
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
    rel = target.relative_to(root).as_posix()
    vaultservice.touch(rel)
    return {"path": rel, "name": target.name, "size": size}


@router.post("/folder")
def create_folder(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise BadRequest("Name the folder.")
    return {"path": vault.create_folder(root, str(payload.get("parent") or ""), name)}


@router.post("/rename")
def rename(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    result = vault.rename(root, str(payload.get("path") or ""), str(payload.get("name") or "").strip())
    for rel in [result["path"], *result.get("updated", [])]:
        vaultservice.touch(rel)
    return result


@router.post("/move")
def move(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    result = vault.move(root, str(payload.get("path") or ""), str(payload.get("to") or ""))
    for rel in [result["path"], *result.get("updated", [])]:
        vaultservice.touch(rel)
    return result


@router.post("/trash")
def trash(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    rel = str(payload.get("path") or "")
    result = vault.trash(root, rel)
    vaultservice.touch(rel)
    return result


@router.get("/resolve")
def resolve(target: str, source: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    root = _root(db)
    return {"path": vault.resolve_link(root, target, source or None)}


@router.get("/search")
def search(q: str, limit: int = 30, db: Session = Depends(get_db)) -> dict[str, Any]:
    _root(db)
    idx = vaultservice.index()
    return {"results": idx.search(q, limit=max(1, min(limit, 100))) if idx and q.strip() else []}


@router.get("/links")
def links(path: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    _root(db)
    idx = vaultservice.index()
    if idx is None:
        return {"backlinks": [], "outlinks": []}
    return {"backlinks": idx.backlinks(path), "outlinks": idx.outlinks(path)}


@router.get("/graph")
def graph_view(path: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    """Notes linked to `path`, from the link index. Graphify's view of the
    same file is added when its graph is ready."""
    from src import graph

    root = _root(db)
    idx = vaultservice.index()
    links_graph = idx.graph(center=path or None, depth=1, limit=60) if idx else {"nodes": [], "edges": []}
    extra = None
    if path:
        try:
            extra = graph.neighbors(vaultservice.graph_out(root), path, limit=20)
        except Exception:  # noqa: BLE001  the graph is optional
            extra = None
    return {"links": links_graph, "graphify": extra}


def _data_dir() -> Path:
    from core import config

    return config.settings.data_dir


@router.get("/status")
def status(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {**vaultservice.status(), "graphModel": vaultservice.graph_setting(db)}


@router.post("/graph/rebuild")
async def rebuild() -> dict[str, Any]:
    worker = vaultservice.worker()
    if worker is None:
        raise BadRequest("The knowledge graph is not running.")
    asyncio.get_running_loop().create_task(worker.run_now())
    return {"ok": True}


@router.patch("/graph")
def graph_setting(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    value = payload.get("model")
    if value not in vaultservice.GRAPH_SETTINGS:
        raise BadRequest("The knowledge graph is links, ai or off.")
    set_pref(db, "graphModel", value)
    db.commit()
    worker = vaultservice.worker()
    if worker is not None:
        worker.request("setting")
    return {"graphModel": value}

