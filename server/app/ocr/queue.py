from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from app.db import get_db, utc_now_iso
from app.events import bus
from app.ocr.handlers import get_handler


class OCRQueue:
    """Single-worker async OCR queue tuned for RTX 3070 8 GB VRAM.

    Phones upload immediately -> job persists in SQLite -> worker processes one job at a
    time -> SSE notifies every connected device live when queued/processing/done/failed.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[int] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._stopping = False

    async def start(self) -> None:
        self._stopping = False
        # Re-enqueue any jobs left queued/processing across server restarts
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id FROM ocr_jobs WHERE status IN ('queued', 'processing') ORDER BY created_at ASC"
            ).fetchall()
            for r in rows:
                conn.execute("UPDATE ocr_jobs SET status = 'queued' WHERE id = ?", (r["id"],))
                self._queue.put_nowait(int(r["id"]))
        self._worker_task = asyncio.create_task(self._worker_loop(), name="ocr-worker")

    async def stop(self) -> None:
        self._stopping = True
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    def enqueue(self, job_id: int) -> None:
        self._queue.put_nowait(job_id)
        bus.publish("ocr_job_updated", {"id": job_id, "status": "queued"})

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    async def _worker_loop(self) -> None:
        while not self._stopping:
            job_id = await self._queue.get()
            try:
                await self._run_job(job_id)
            finally:
                self._queue.task_done()

    async def _run_job(self, job_id: int) -> None:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM ocr_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return
            doc_type = row["doc_type"]
            photo_paths = json.loads(row["photo_paths_json"])
            business_date = row["business_date"]

            handler = get_handler(doc_type)
            if handler is None:
                # Phase 1 skeleton: cleanly preserve uploaded photos without failing loudly
                now = utc_now_iso()
                msg = f"OCR handler for '{doc_type}' not registered yet (Phase 2/3 plugin)."
                conn.execute(
                    "UPDATE ocr_jobs SET status='needs_review', warnings_json=?, finished_at=? WHERE id=?",
                    (json.dumps([msg]), now, job_id),
                )
                bus.publish(
                    "ocr_job_updated",
                    {"id": job_id, "doc_type": doc_type, "status": "needs_review", "warnings": [msg]},
                )
                return

            conn.execute(
                "UPDATE ocr_jobs SET status='processing', started_at=?, attempts=attempts+1 WHERE id=?",
                (utc_now_iso(), job_id),
            )

        bus.publish("ocr_job_updated", {"id": job_id, "doc_type": doc_type, "status": "processing"})
        t0 = time.monotonic()
        try:
            result = await handler.process(
                job_id=job_id,
                photo_paths=photo_paths,
                business_date=business_date,
            )
            dur_ms = int((time.monotonic() - t0) * 1000)
            status = "needs_review" if (result.warnings or result.checksum_ok is False) else "completed"
            with get_db() as conn:
                conn.execute(
                    """UPDATE ocr_jobs
                       SET status=?, model_used=?, raw_response=?, parsed_json=?,
                           warnings_json=?, checksum_ok=?, duration_ms=?, finished_at=?
                       WHERE id=?""",
                    (
                        status,
                        result.model_used,
                        result.raw_response,
                        json.dumps(result.parsed),
                        json.dumps(result.warnings),
                        None if result.checksum_ok is None else int(result.checksum_ok),
                        dur_ms,
                        utc_now_iso(),
                        job_id,
                    ),
                )
            bus.publish(
                "ocr_job_updated",
                {
                    "id": job_id,
                    "doc_type": doc_type,
                    "status": status,
                    "checksum_ok": result.checksum_ok,
                    "warnings": result.warnings,
                    "duration_ms": dur_ms,
                },
            )
        except Exception as exc:
            dur_ms = int((time.monotonic() - t0) * 1000)
            with get_db() as conn:
                conn.execute(
                    "UPDATE ocr_jobs SET status='failed', error=?, duration_ms=?, finished_at=? WHERE id=?",
                    (str(exc), dur_ms, utc_now_iso(), job_id),
                )
            bus.publish(
                "ocr_job_updated",
                {"id": job_id, "doc_type": doc_type, "status": "failed", "error": str(exc)},
            )


ocr_queue = OCRQueue()
