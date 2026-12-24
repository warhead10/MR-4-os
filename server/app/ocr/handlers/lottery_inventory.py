from __future__ import annotations

import json
from typing import Any

from app.db import get_db, utc_now_iso
from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import prepare_for_ocr
from app.services.tx_lottery_lookup import save_game
from app.utils.calc import DEFAULT_MAX_COUNTER

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "printed_at": {"type": ["string", "null"]},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "pending_flag": {"type": "boolean"},
                    "game_no": {"type": "integer"},
                    "pp": {"type": "integer"},
                    "wk3_set": {"type": "integer"},
                    "act": {"type": "integer"},
                    "con": {"type": "integer"},
                    "ord": {"type": "integer"},
                },
                "required": ["game_no", "pp", "wk3_set", "act", "con", "ord"],
            },
        },
        "total_3wk_set": {"type": "integer"},
        "total_act": {"type": "integer"},
        "total_con": {"type": "integer"},
        "total_ord": {"type": "integer"},
        "pp_summary": {"type": "object"},
    },
    "required": ["items", "total_3wk_set", "total_act", "total_con", "total_ord", "pp_summary"],
}

_PROMPT = (
    "Texas Lottery SCRATCH TICKET INVENTORY SUMMARY thermal receipt.\n"
    "Columns: optional leading 'P' (pending_flag=true), GAME (4-digit int), PP ($ price point int), "
    "3 WK SET (int), ACT (active packs int), CON (confirmed/backstock packs int), ORD (ordered packs int).\n"
    "Also extract the bottom TOTAL row (total_3wk_set, total_act, total_con, total_ord) "
    "and PP SUMMARY map (e.g. {\"100\": 9, \"50\": 22, ...}).\n"
    "Return strict JSON matching the schema."
)


class LotteryInventoryHandler(BaseOCRHandler):
    doc_type = "lottery_inventory"
    description = "Texas Lottery scratch ticket inventory summary (3WK SET / ACT / CON / ORD)"
    supports_multi_photo = False

    async def process(self, *, job_id: int, photo_paths: list[str], business_date: str | None) -> OCRResult:
        b64 = prepare_for_ocr(photo_paths[0], max_side=1600, strip_watermark=True)
        parsed, raw, model_used = await ollama_client.chat_json(
            prompt=_PROMPT, images_b64=[b64], schema=_SCHEMA, num_ctx=6144
        )

        items = parsed.get("items", [])
        s_wk3 = sum(int(i.get("wk3_set") or 0) for i in items)
        s_act = sum(int(i.get("act") or 0) for i in items)
        s_con = sum(int(i.get("con") or 0) for i in items)
        s_ord = sum(int(i.get("ord") or 0) for i in items)
        pp_sum_total = sum(int(v or 0) for v in (parsed.get("pp_summary") or {}).values())

        ok = (
            s_wk3 == int(parsed.get("total_3wk_set") or 0)
            and s_act == int(parsed.get("total_act") or 0)
            and s_con == int(parsed.get("total_con") or 0)
            and s_ord == int(parsed.get("total_ord") or 0)
            and (pp_sum_total == (s_act + s_con + s_ord) if pp_sum_total > 0 else True)
        )
        warnings: list[str] = []
        if not ok:
            warnings.append(
                f"Inventory checksum mismatch: rows=({s_wk3}/{s_act}/{s_con}/{s_ord}) "
                f"vs footer=({parsed.get('total_3wk_set')}/{parsed.get('total_act')}/{parsed.get('total_con')}/{parsed.get('total_ord')}), "
                f"pp_summary={pp_sum_total}."
            )

        # Save snapshot & seed any missing game's price point (preserving verified pack_size if present)
        with get_db() as conn:
            existing_games = {
                int(r["game_no"]): dict(r)
                for r in conn.execute("SELECT game_no, pack_size FROM lottery_games").fetchall()
            }
            conn.execute(
                """INSERT INTO lottery_inventory_snapshots
                   (business_date, printed_at, total_3wk_set, total_act, total_con, total_ord,
                    items_json, pp_summary_json, checksum_ok, source_job_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    business_date or "",
                    parsed.get("printed_at"),
                    parsed.get("total_3wk_set", s_wk3),
                    parsed.get("total_act", s_act),
                    parsed.get("total_con", s_con),
                    parsed.get("total_ord", s_ord),
                    json.dumps(items),
                    json.dumps(parsed.get("pp_summary") or {}),
                    int(ok),
                    job_id,
                    utc_now_iso(),
                ),
            )

        for i in items:
            gno = int(i["game_no"])
            pp = int(i["pp"])
            if gno not in existing_games and pp > 0:
                save_game(
                    game_no=gno,
                    name=None,
                    value=pp,
                    pack_size=DEFAULT_MAX_COUNTER.get(pp, 25),
                    lookup_source="inventory_report_seed",
                )

        # Out-of-stock / reorder alerts right in the parsed payload!
        parsed["out_of_stock_games"] = [i for i in items if int(i["act"]) == 0 and int(i["con"]) == 0]
        parsed["low_stock_games"] = [
            i for i in items if int(i["wk3_set"]) >= 2 and (int(i["con"]) + int(i["ord"])) <= 2
        ]
        return OCRResult(parsed=parsed, raw_response=raw, model_used=model_used, checksum_ok=ok, warnings=warnings)
