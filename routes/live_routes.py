"""The live stream: `GET /api/live`, one connection the page keeps open."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from src import devices, live

router = APIRouter(tags=["live"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.get("/live")
async def live_stream(request: Request) -> StreamingResponse:
    raw = request.headers.get("last-event-id") or request.query_params.get("after") or "0"
    try:
        last_id = int(raw)
    except ValueError:
        last_id = 0
    device = devices.of(request)
    if device is None:
        return StreamingResponse(live.subscribe(last_id=last_id), media_type="text/event-stream", headers=SSE_HEADERS)

    async def while_signed_in():  # type: ignore[no-untyped-def]
        # A device that was removed hears nothing more: its stream ends at the next event.
        async for frame in live.subscribe(last_id=last_id):
            if not devices.known(device["id"]):
                return
            yield frame

    return StreamingResponse(while_signed_in(), media_type="text/event-stream", headers=SSE_HEADERS)
