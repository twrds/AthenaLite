"""Claude Desktop: the MCP endpoint (`/mcp`, outside /api) and Settings,
Claude Desktop (status, install, download, the config snippet, reset key, on
and off) and Claude's proposals under Needs you."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from core import database
from core.database import get_db
from core.exceptions import AthenaError, BadRequest
from src import claudeext, claudeserver, proposals

router = APIRouter(prefix="/claude", tags=["claude"])
mcp_router = APIRouter(tags=["mcp"])

_MARK = {claudeserver.MARK_HEADER: claudeserver.MARK_VALUE, "Cache-Control": "no-store"}


def _handle(raw: bytes, authorization: str | None) -> tuple[int, Any]:
    db = database.SessionLocal()
    try:
        return claudeserver.handle(db, raw, authorization)
    finally:
        db.close()


@mcp_router.post(claudeserver.PATH, include_in_schema=False)
async def mcp(request: Request) -> Response:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > claudeserver.MAX_BODY:
            break
    status, body = await asyncio.to_thread(_handle, raw, request.headers.get("authorization"))
    headers = dict(_MARK)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if body is None:
        return Response(status_code=status, headers=headers)
    return JSONResponse(status_code=status, content=body, headers=headers)


@mcp_router.get(claudeserver.PATH, include_in_schema=False)
@mcp_router.delete(claudeserver.PATH, include_in_schema=False)
def mcp_other() -> Response:
    """No server-sent stream and no sessions: every request stands alone."""
    return Response(status_code=405, headers={**_MARK, "Allow": "POST"})


# Settings, Claude Desktop.


def status(db: Session) -> dict[str, Any]:
    return {
        "enabled": claudeserver.is_on(db),
        "key": claudeserver.key_info(),
        "extension": claudeext.built(),
        "last": claudeserver.last_request(db),
        "url": claudeext.endpoint_url(),
        "configFile": claudeext.config_file_words(),
        "tools": claudeserver.tool_names(db),
        "runs": claudeserver.runs_on(db),
        "waiting": len(proposals.pending(db)),
    }


@router.get("")
def read(db: Session = Depends(get_db)) -> dict[str, Any]:
    return status(db)


@router.patch("")
def change(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    if "enabled" in payload:
        on = bool(payload["enabled"])
        if on:
            claudeserver.ensure_key()
        claudeserver.set_on(db, on)
    if "runs" in payload:
        if not isinstance(payload["runs"], bool):
            raise BadRequest("runs is true or false.")
        claudeserver.set_runs(db, payload["runs"])
    return status(db)


@router.post("/build")
def build(db: Session = Depends(get_db)) -> dict[str, Any]:
    claudeext.build()
    claudeserver.set_on(db, True)
    return status(db)


@router.post("/install")
def install(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Build the extension and open it, so Claude Desktop offers to install it."""
    path = claudeext.build()
    claudeserver.set_on(db, True)
    claudeext.open_bundle(path)
    return {**status(db), "opened": True}


@router.get("/extension")
def download(request: Request) -> Response:
    """The built file. A page on another site cannot fetch it."""
    site = (request.headers.get("sec-fetch-site") or "").lower()
    if site not in ("", "same-origin", "none"):
        return JSONResponse(status_code=403, content={"error": {"kind": "forbidden", "message": "That request came from another web page."}})
    path = claudeext.bundle_path()
    if not path.is_file():
        return JSONResponse(status_code=404, content={"error": {"kind": "not-found", "message": "Build the extension first."}})
    return FileResponse(path, media_type="application/zip", filename=claudeext.BUNDLE_NAME, headers={"Cache-Control": "no-store"})


@router.post("/config")
def config_file(db: Session = Depends(get_db)) -> dict[str, Any]:
    snippet = claudeext.config_snippet()
    claudeserver.set_on(db, True)
    return {**status(db), "config": snippet}


@router.post("/reset-key")
def reset_key(db: Session = Depends(get_db)) -> dict[str, Any]:
    """A new key: the old one stops working, and the built files that held it go."""
    claudeext.remove()
    claudeserver.reset_key()
    return status(db)


# Proposals.


@router.get("/proposals")
def list_proposals(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"proposals": proposals.views(db)}


@router.post("/proposals/{proposal_id}/apply")
def apply(proposal_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        done = proposals.apply(db, proposal_id)
    except AthenaError:
        db.rollback()
        raise
    return {"done": done, "proposals": proposals.views(db)}


@router.post("/proposals/{proposal_id}/discard")
def discard(proposal_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    done = proposals.discard(db, proposal_id)
    return {"done": done, "proposals": proposals.views(db)}
