from __future__ import annotations

import json
from typing import Any

from app.db import get_db, utc_now_iso
from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import prepare_for_ocr
from app.utils.calc import check_gas_report_checksum

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "register": {"type": ["string", "null"]},
        "opened_at": {"type": ["string", "null"]},
        "closed_at": {"type": ["string", "null"]},
        "tank_total_dollars": {"type": "number"},
        "tank_total_gallons": {"type": "number"},
        "tier_total_dollars": {"type": ["number", "null"]},
        "outside_cc": {"type": "number"},
        "cash": {"type": "number"},
        "tanks": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["tank_total_dollars", "outside_cc", "cash"],
}

_PROMPT = (
    "Gas station CLOSE DAY REPORT thermal receipt (may be 1-3 overlapping photos of the same tape).\n"
    "Extract exact numbers (deduplicating any overlapped lines):\n"
    "- register, opened_at, closed_at\n"
    "- outside_cc (from 'CARD BASED -> OUTSIDE CC')\n"
    "- cash (from 'CASH')\n"
    "- tank_total_dollars (from 'TANK REPORT -> TOTAL -> DOLLARS') — THIS IS GAS TOTAL SALES\n"
    "- tank_total_gallons (from 'TANK REPORT -> TOTAL -> VOLUME')\n"
    "- tier_total_dollars (from 'TIER/PR REPORT -> TOTAL -> AMOUNT', if visible)\n"
    "- tanks (list of {grade, gallons, dollars})\n"
    "Return strict JSON matching the schema."
)


class GasReportHandler(BaseOCRHandler):
    doc_type = "gas_report"
    description = "Gas close day report (supports overlapping multi-photo tapes)"
    supports_multi_photo = True

    async def process(self, *, job_id: int, photo_paths: list[str], business_date: str | None) -> OCRResult:
        imgs = [prepare_for_ocr(p, max_side=1280) for p in photo_paths[:3]]
        parsed, raw, model_used = await ollama_client.chat_json(
            prompt=_PROMPT, images_b64=imgs, schema=_SCHEMA, num_ctx=4096
        )
        ok, diffs = check_gas_report_checksum(parsed)
        parsed["checksum_diffs"] = diffs
        if business_date:
            with get_db() as conn:
                conn.execute(
                    """INSERT INTO gas_reports
                       (business_date, register, opened_at, closed_at, tank_total_dollars, tank_total_gallons,
                        outside_cc, cash, breakdown_json, checksum_ok, source_job_id, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(business_date) DO UPDATE SET
                         register=excluded.register, opened_at=excluded.opened_at, closed_at=excluded.closed_at,
                         tank_total_dollars=excluded.tank_total_dollars, tank_total_gallons=excluded.tank_total_gallons,
                         outside_cc=excluded.outside_cc, cash=excluded.cash, breakdown_json=excluded.breakdown_json,
                         checksum_ok=excluded.checksum_ok, source_job_id=excluded.source_job_id""",
                    (
                        business_date, parsed.get("register"), parsed.get("opened_at"), parsed.get("closed_at"),
                        float(parsed.get("tank_total_dollars") or 0), float(parsed.get("tank_total_gallons") or 0),
                        float(parsed.get("outside_cc") or 0), float(parsed.get("cash") or 0),
                        json.dumps({"tanks": parsed.get("tanks") or [], "tier_total_dollars": parsed.get("tier_total_dollars")}),
                        int(ok), job_id, utc_now_iso(),
                    ),
                )
        warnings = [] if ok else [f"Gas report checksum mismatch: {diffs} — verify Outside CC, Cash, and Tank Total."]
        return OCRResult(parsed=parsed, raw_response=raw, model_used=model_used, checksum_ok=ok, warnings=warnings)
