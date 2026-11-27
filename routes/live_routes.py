"""The live stream: `GET /api/live`, one connection the page keeps open."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from src import live

router = APIRouter(tags=["live"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.get("/live")
async def live_stream(request: Request) -> StreamingResponse:
    raw = request.headers.get("last-event-id") or request.query_params.get("after") or "0"
    try:
        last_id = int(raw)
    except ValueError:
        last_id = 0
    return StreamingResponse(live.subscribe(last_id=last_id), media_type="text/event-stream", headers=SSE_HEADERS)
