from __future__ import annotations

from datetime import datetime
from typing import Any

from app.db import get_db, utc_now_iso
from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import prepare_for_ocr
from app.services.tx_lottery_lookup import lookup_tx_lottery_game

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "week_ending": {"type": ["string", "null"]},
        "retailer_id": {"type": ["string", "null"]},
        "activations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "game_pack": {"type": "string"},
                    "date": {"type": "string"},
                    "type": {"type": ["string", "null"]},
                },
                "required": ["game_pack", "date"],
            },
        },
    },
    "required": ["activations"],
}

_PROMPT = (
    "Texas Lottery SCRATCH TICKET ACTIVATED PACK REPORT (weekly thermal tape).\n"
    "Extract EVERY row with columns: GAME-PACK # (exact format like '2613-0037813'), "
    "DATE (like 'SAT DEC19 26' or 'MON DEC21 26'), TYPE (like 'RTLR').\n"
    "Do not skip duplicate game numbers — each pack has its own pack #.\n"
    "Return strict JSON matching the schema."
)


def _normalize_tx_date(raw_date: str) -> str:
    """Convert 'MON DEC21 26' / 'SAT DEC19 2026' -> 'YYYY-MM-DD'."""
    parts = raw_date.upper().replace(",", " ").split()
    # Drop weekday prefix if present
    cleaned = " ".join(parts[1:]) if len(parts) >= 4 else " ".join(parts)
    for fmt in ("%b%d %y", "%b %d %y", "%b%d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw_date.strip()


class ActivatedPacksHandler(BaseOCRHandler):
    doc_type = "activated_packs"
    description = "Texas Lottery weekly scratch ticket activated pack report"
    supports_multi_photo = False

    async def process(self, *, job_id: int, photo_paths: list[str], business_date: str | None) -> OCRResult:
        b64 = prepare_for_ocr(photo_paths[0], max_side=1400, strip_watermark=True)
        parsed, raw, model_used = await ollama_client.chat_json(
            prompt=_PROMPT, images_b64=[b64], schema=_SCHEMA, num_ctx=5120
        )

        now = utc_now_iso()
        warnings: list[str] = []
        unique_games: set[int] = set()
        stored: list[dict[str, Any]] = []

        for row in parsed.get("activations", []):
            gp = str(row.get("game_pack") or "").strip()
            if "-" not in gp:
                warnings.append(f"Skipped malformed game-pack '{gp}'.")
                continue
            g_str, pack_no = gp.split("-", 1)
            if not g_str.isdigit():
                continue
            game_no = int(g_str)
            act_date = _normalize_tx_date(str(row.get("date") or ""))
            atype = str(row.get("type") or "RTLR").strip()
            unique_games.add(game_no)
            stored.append(
                {
                    "game_no": game_no,
                    "pack_no": pack_no.strip(),
                    "game_pack_key": f"{game_no}-{pack_no.strip()}",
                    "activated_date": act_date,
                    "type": atype,
                }
            )

        with get_db() as conn:
            for item in stored:
                conn.execute(
                    """INSERT OR IGNORE INTO lottery_pack_activations
                       (game_no, pack_no, game_pack_key, activated_date, type, source_job_id, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        item["game_no"],
                        item["pack_no"],
                        item["game_pack_key"],
                        item["activated_date"],
                        item["type"],
                        job_id,
                        now,
                    ),
                )

        # Auto-enrich unknown Texas Lottery games (caches pack_size & price point!)
        enriched: list[int] = []
        for gno in sorted(unique_games):
            info = await lookup_tx_lottery_game(gno)
            if info:
                enriched.append(gno)

        day_matches = [s for s in stored if business_date and s["activated_date"] == business_date]
        parsed["normalized"] = stored
        parsed["for_business_date"] = day_matches
        parsed["enriched_games"] = enriched
        return OCRResult(parsed=parsed, raw_response=raw, model_used=model_used, checksum_ok=None, warnings=warnings)
