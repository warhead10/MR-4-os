from __future__ import annotations

import json
from typing import Any

from app.db import get_db, utc_now_iso
from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import prepare_for_ocr
from app.utils.calc import calc_lottery_payouts, check_terminal_summary_checksum

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "printed_at": {"type": ["string", "null"]},
        "retailer_id": {"type": ["string", "null"]},
        "drw_gm_net_sales": {"type": "number"},
        "drw_gm_cashes": {"type": "number"},
        "scratch_cashes": {"type": "number"},
        "drw_gm_credit": {"type": "number"},
        "scratch_credit": {"type": "number"},
        "stolen_tkt_credit": {"type": "number"},
        "other_credits": {"type": "number"},
        "settlements": {"type": "number"},
        "commissions": {"type": "number"},
        "adjustments": {"type": "number"},
        "balance": {"type": "number"},
        "draw_breakdown": {"type": "object"},
    },
    "required": [
        "drw_gm_net_sales",
        "drw_gm_cashes",
        "scratch_cashes",
        "drw_gm_credit",
        "scratch_credit",
        "stolen_tkt_credit",
        "settlements",
        "commissions",
        "adjustments",
        "balance",
    ],
}

_PROMPT = (
    "Texas Lottery daily retailer SUMMARY thermal receipt.\n"
    "Extract EXACT dollar amounts (trailing minus '-' means negative — return balance signed, "
    "and return cashes/credits/commissions as positive magnitudes except balance which keeps its sign):\n"
    "- drw_gm_net_sales (line 'DRW GM NET SALES')\n"
    "- drw_gm_cashes ('DRW GM CASHES')\n"
    "- scratch_cashes ('SCRATCH CASHES')\n"
    "- drw_gm_credit ('DRW GM CREDIT')\n"
    "- scratch_credit ('SCRATCH CREDIT')\n"
    "- stolen_tkt_credit ('STOLEN TKT CREDIT')\n"
    "- other_credits (0 if none)\n"
    "- settlements ('SETTLEMENTS')\n"
    "- commissions ('COMMISSIONS')\n"
    "- adjustments ('ADJUSTMENTS')\n"
    "- balance ('BALANCE', negative if trailing '-')\n"
    "- draw_breakdown (MEGA, PWRB, LOTO, PCK3, DLY4, CSH5, TX2S, ALNO)\n"
    "Return strict JSON matching the schema."
)


class TerminalSummaryHandler(BaseOCRHandler):
    doc_type = "terminal_summary"
    description = "Texas Lottery daily terminal summary thermal tape"
    supports_multi_photo = False

    async def process(self, *, job_id: int, photo_paths: list[str], business_date: str | None) -> OCRResult:
        b64 = prepare_for_ocr(photo_paths[0], max_side=1280, strip_watermark=True)
        parsed, raw, model_used = await ollama_client.chat_json(
            prompt=_PROMPT, images_b64=[b64], schema=_SCHEMA, num_ctx=4096
        )
        ok, diff = check_terminal_summary_checksum(parsed)
        payouts = calc_lottery_payouts(
            drw_gm_cashes=parsed.get("drw_gm_cashes", 0),
            scratch_cashes=parsed.get("scratch_cashes", 0),
            drw_gm_credit=parsed.get("drw_gm_credit", 0),
            scratch_credit=parsed.get("scratch_credit", 0),
            stolen_tkt_credit=parsed.get("stolen_tkt_credit", 0),
            other_credits=parsed.get("other_credits", 0),
        )
        parsed["lottery_payouts"] = payouts
        parsed["checksum_diff"] = diff
        if business_date:
            with get_db() as conn:
                conn.execute(
                    """INSERT INTO terminal_summaries
                       (business_date, retailer_id, printed_at, drw_gm_net_sales, drw_gm_cashes, scratch_cashes,
                        drw_gm_credit, scratch_credit, stolen_tkt_credit, other_credits, settlements, commissions,
                        adjustments, balance, draw_breakdown_json, checksum_ok, source_job_id, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(business_date) DO UPDATE SET
                         retailer_id=excluded.retailer_id, printed_at=excluded.printed_at,
                         drw_gm_net_sales=excluded.drw_gm_net_sales, drw_gm_cashes=excluded.drw_gm_cashes,
                         scratch_cashes=excluded.scratch_cashes, drw_gm_credit=excluded.drw_gm_credit,
                         scratch_credit=excluded.scratch_credit, stolen_tkt_credit=excluded.stolen_tkt_credit,
                         other_credits=excluded.other_credits, settlements=excluded.settlements,
                         commissions=excluded.commissions, adjustments=excluded.adjustments,
                         balance=excluded.balance, draw_breakdown_json=excluded.draw_breakdown_json,
                         checksum_ok=excluded.checksum_ok, source_job_id=excluded.source_job_id""",
                    (
                        business_date, parsed.get("retailer_id"), parsed.get("printed_at"),
                        float(parsed.get("drw_gm_net_sales") or 0), float(parsed.get("drw_gm_cashes") or 0),
                        float(parsed.get("scratch_cashes") or 0), float(parsed.get("drw_gm_credit") or 0),
                        float(parsed.get("scratch_credit") or 0), float(parsed.get("stolen_tkt_credit") or 0),
                        float(parsed.get("other_credits") or 0), float(parsed.get("settlements") or 0),
                        float(parsed.get("commissions") or 0), float(parsed.get("adjustments") or 0),
                        float(parsed.get("balance") or 0), json.dumps(parsed.get("draw_breakdown") or {}),
                        int(ok), job_id, utc_now_iso(),
                    ),
                )
        warnings = [] if ok else [f"Terminal summary balance checksum off by ${diff:.2f} — verify digits."]
        return OCRResult(parsed=parsed, raw_response=raw, model_used=model_used, checksum_ok=ok, warnings=warnings)
