"""Settings, Memory: the lines Athena keeps (About me, Terms, Notes, an agent's
own notes), adding, changing and taking out lines, Removed and restoring,
undoing a line saved in a chat or a run, and importing terms."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, File, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import AgentRun, ChatMessage, get_db, get_pref
from core.exceptions import BadRequest, NotFound
from src import agents, live, memory, memorylearn

router = APIRouter(prefix="/memory", tags=["memory"])

IMPORT_LIMIT = 5 * 1024 * 1024


def _settings(db: Session) -> dict[str, Any]:
    return {"use": get_pref(db, "memoryUse", True) is not False, "learn": get_pref(db, "memoryLearn", True) is not False,
            "every": int(get_pref(db, "memoryEvery", 6) or 6)}


def _agent_name(db: Session, agent_id: str) -> str:
    return agents.get(db, agent_id).name if agent_id else ""


def _kind(raw: str, agent: str) -> str:
    kind = "agent" if agent else raw
    if kind not in (*memory.KINDS, "agent"):
        raise BadRequest("Memory has About me, Terms and Notes.")
    return kind


@router.get("")
def listing(agent: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    return {**memory.listing(_agent_name(db, agent)), "settings": _settings(db)}


@router.post("/lines")
async def add(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    name = _agent_name(db, str(payload.get("agentId") or ""))
    kind = _kind(str(payload.get("kind") or ""), name)
    saved = await asyncio.to_thread(
        memory.save, kind, str(payload.get("text") or ""), term=str(payload.get("term") or ""), meaning=str(payload.get("meaning") or ""),
        also=[str(a) for a in payload.get("also") or []], agent=name, source={"source": "you"})
    return {"saved": saved}


@router.patch("/lines/{kind}/{line_id}")
async def change(kind: str, line_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    name = _agent_name(db, str(payload.get("agentId") or ""))
    kind = _kind(kind, name)
    also = payload.get("also")
    line = await asyncio.to_thread(
        memory.edit, kind, line_id, text=str(payload.get("text") or ""), term=str(payload.get("term") or ""),
        meaning=str(payload.get("meaning") or ""), also=[str(a) for a in also] if isinstance(also, list) else None, agent=name)
    return {"line": line}


@router.delete("/lines/{kind}/{line_id}")
async def remove(kind: str, line_id: str, agent: str = "", db: Session = Depends(get_db)) -> dict[str, Any]:
    name = _agent_name(db, agent)
    kind = _kind(kind, name)
    return {"removed": await asyncio.to_thread(memory.delete, kind, line_id, agent=name)}


@router.post("/removed/{removed_id}/restore")
async def restore(removed_id: str) -> dict[str, Any]:
    return {"saved": await asyncio.to_thread(memory.restore, removed_id)}


def _mark_undone(entries: list[dict[str, Any]], line_id: str) -> dict[str, Any] | None:
    for entry in entries:
        if entry.get("id") == line_id and not entry.get("undone"):
            entry["undone"] = True
            return entry
    return None


@router.post("/undo")
async def undo(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Take back a line saved in a chat (sessionId) or a run (runId)."""
    line_id = str(payload.get("id") or "")
    if payload.get("runId"):
        run = db.get(AgentRun, str(payload["runId"]))
        if run is None:
            raise NotFound("That run does not exist.")
        result = json.loads(run.result_json or "{}")
        entry = _mark_undone(result.get("memory") or [], line_id)
        if entry is None:
            raise BadRequest("That line was already taken back.")
        await asyncio.to_thread(memory.undo, entry)
        run.result_json = json.dumps(result, ensure_ascii=False)
        db.commit()
        live.publish("memory", {"run": run.id, "undone": line_id})
        return {"ok": True}
    session_id = str(payload.get("sessionId") or "")
    rows = db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant")
                      .order_by(ChatMessage.seq.desc()).limit(200))
    for row in rows:
        meta = json.loads(row.meta_json or "{}")
        entry = _mark_undone((meta.get("memory") or {}).get("saved") or [], line_id)
        if entry is None:
            continue
        await asyncio.to_thread(memory.undo, entry)
        row.meta_json = json.dumps(meta, ensure_ascii=False)
        db.commit()
        live.publish("memory", {"session": session_id, "undone": line_id})
        return {"ok": True}
    raise BadRequest("That line was already taken back.")


@router.post("/import/preview")
async def import_preview(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Terms read from pasted text. Nothing is saved."""
    return _preview(memory.parse_import(str(payload.get("text") or "")))


@router.post("/import/file")
async def import_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """Terms read from a CSV or Excel file. Nothing is saved."""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".csv", ".tsv", ".txt", ".xlsx", ".xlsm"):
        raise BadRequest("Pick a CSV or Excel file with the term in the first column and its meaning in the second.")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"terms{suffix}"
        size = 0
        with path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > IMPORT_LIMIT:
                    raise BadRequest("That file is over 5 MB. Keep the list to two or three columns.")
                out.write(chunk)
        try:
            rows = await asyncio.to_thread(memory.read_table, path)
        except (OSError, ValueError, KeyError) as exc:
            raise BadRequest("That file could not be read as a table.") from exc
    return _preview(memory.parse_import(rows=rows))


def _preview(items: list[dict[str, Any]]) -> dict[str, Any]:
    if not items:
        raise BadRequest("No terms found. Put each term and its meaning on one line, like PO: purchase order.")
    have = {line.term.lower() for line in memory.read("terms")}
    return {"terms": [{**t, "exists": t["term"].lower() in have} for t in items[: memory.LIMITS["terms"]]]}


@router.post("/import")
async def import_terms(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    items = [t for t in payload.get("terms") or [] if isinstance(t, dict)]
    if not items:
        raise BadRequest("There are no terms to add.")
    return {"result": await asyncio.to_thread(memory.import_terms, items)}


@router.post("/welcome")
async def welcome(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """The welcome page's "About your work": terms and facts it plainly states
    are filed by the word pass; any other sentence goes to About me as written."""
    text = str(payload.get("text") or "").strip()[:3000]
    if not text:
        return {"saved": []}
    items: list[dict[str, Any]] = []
    for sentence in memorylearn.sentences(text):
        found = memorylearn.patterns(sentence)
        if found:
            items += found
        elif not sentence.endswith("?"):
            items.append({"kind": "about", "text": memorylearn.tidy(sentence)})
    saved = await asyncio.to_thread(memorylearn.save_found, items, session_id="", limit=20, source="you")
    return {"saved": saved}
