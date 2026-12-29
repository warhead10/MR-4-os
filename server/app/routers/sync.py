from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.auth import get_current_user
from app.db import get_db, utc_now_iso
from app.events import bus
from app.ocr.queue import ocr_queue
from app.utils.dates import current_business_date

router = APIRouter(prefix="/api/sync", tags=["sync"])


@router.get("/state")
def sync_state(_: dict = Depends(get_current_user)) -> dict[str, object]:
    """Quick snapshot every device fetches on reconnect."""
    with get_db() as conn:
        pending_ocr = conn.execute(
            "SELECT COUNT(*) AS c FROM ocr_jobs WHERE status IN ('queued', 'processing')"
        ).fetchone()["c"]
        latest_record = conn.execute(
            "SELECT business_date, status, version, updated_at FROM daily_records ORDER BY business_date DESC LIMIT 1"
        ).fetchone()
    return {
        "server_time": utc_now_iso(),
        "business_date": current_business_date(),
        "connected_devices": bus.subscriber_count,
        "ocr_pending": pending_ocr,
        "ocr_queue_size": ocr_queue.pending_count,
        "latest_record": dict(latest_record) if latest_record else None,
    }


@router.get("/stream")
async def sync_stream(request: Request, user: dict = Depends(get_current_user)) -> StreamingResponse:
    """Server-Sent Events endpoint for real-time multi-device sync (HttpOnly cookie or Bearer)."""

    async def event_gen():
        hello = json.dumps({"event": "connected", "user": user["username"], "ts": utc_now_iso()})
        yield f"retry: 3000\nevent: connected\ndata: {hello}\n\n"
        q = bus.add_subscriber()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=20.0)
                    if ev is None:
                        # Overflow sentinel — close stream cleanly so client reconnects & refreshes
                        break
                    yield ev.to_sse()
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            bus.remove_subscriber(q)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
