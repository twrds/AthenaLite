"""Notes: the notes in Vault/Notes, their folders, search, and where a [[link]] leads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from core.database import get_db, get_pref
from core.exceptions import BadRequest
from src import notes

router = APIRouter(prefix="/notes", tags=["notes"])


def _root(db: Session) -> Path:
    return notes.vault_root(get_pref(db, "vaultPath"))


def _has_vault(db: Session) -> bool:
    raw = get_pref(db, "vaultPath")
    return bool(raw) and Path(raw).is_dir()


def _text(payload: dict[str, Any], key: str, *, needed: bool = True) -> str:
    value = payload.get(key)
    if value is None or value == "":
        if needed:
            raise BadRequest(f"That needs {key}.")
        return ""
    if not isinstance(value, str):
        raise BadRequest(f"{key} must be text.")
    return value


@router.get("")
def list_notes(db: Session = Depends(get_db)) -> dict[str, Any]:
    if not _has_vault(db):
        return {"vault": False, "notes": [], "folders": [], "total": 0, "pinned": 0}
    return {"vault": True, **notes.list_notes(_root(db))}


@router.get("/note")
def read(path: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"note": notes.read_note(_root(db), path)}


@router.post("")
def create(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    note = notes.create_note(_root(db), _text(payload, "title", needed=False), _text(payload, "folder", needed=False),
                             _text(payload, "body", needed=False))
    notes.announce(note["path"], "created", mtime=note["mtime"])
    return {"note": note}


@router.put("/note")
def save(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    expected = payload.get("expectedMtime")
    if expected is not None and not isinstance(expected, (int, float)):
        raise BadRequest("expectedMtime must be a number.")
    body = payload.get("body")
    if not isinstance(body, str):
        raise BadRequest("body must be text.")
    saved = notes.save_note(_root(db), _text(payload, "path"), body, expected_mtime=expected)
    if saved.pop("changed"):
        notes.announce(saved["path"], "saved", mtime=saved["mtime"])
    return {"note": saved}


@router.post("/pin")
def pin(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    note = notes.set_pinned(_root(db), _text(payload, "path"), bool(payload.get("pinned")))
    notes.announce(note["path"], "pinned", mtime=note["mtime"])
    return {"note": note}


@router.post("/rename")
def rename(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    old = notes.note_rel(_text(payload, "path"))
    note = notes.rename_note(_root(db), old, _text(payload, "title", needed=False))
    notes.announce([note["path"], old, *note["updated"]], "renamed", old=old, mtime=note["mtime"])
    return {"note": note}


@router.post("/move")
def move(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    old = notes.note_rel(_text(payload, "path"))
    note = notes.move_note(_root(db), old, _text(payload, "folder", needed=False))
    notes.announce([note["path"], old, *note["updated"]], "moved", old=old, mtime=note["mtime"])
    return {"note": note}


@router.post("/trash")
def trash(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    done = notes.trash_note(_root(db), _text(payload, "path"))
    notes.announce(done["path"], "trashed")
    return done


@router.get("/search")
def search(q: str = "", limit: int = notes.SEARCH_LIMIT, db: Session = Depends(get_db)) -> dict[str, Any]:
    if not _has_vault(db):
        return {"results": []}
    return {"results": notes.search(_root(db), q, limit=max(1, min(limit, 200)))}


@router.get("/resolve")
def resolve(target: str, source: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    return notes.resolve_link(_root(db), target, source)


@router.post("/folders")
def create_folder(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    folder = notes.create_folder(_root(db), _text(payload, "name"))
    notes.announce([], "folder")
    return {"folder": folder}


@router.post("/folders/rename")
def rename_folder(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    folder = notes.rename_folder(_root(db), _text(payload, "folder"), _text(payload, "name"))
    notes.announce(folder["updated"], "folder")
    return {"folder": folder}


@router.post("/folders/delete")
def delete_folder(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    done = notes.delete_folder(_root(db), _text(payload, "folder"))
    notes.announce([], "folder")
    return done
