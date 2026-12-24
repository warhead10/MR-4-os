from __future__ import annotations

import re
from typing import Any

from app.db import get_db
from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import load_image, resize_max, split_horizontal_halves, to_jpeg_b64
from app.utils.calc import calc_sold

_LOTTERY_ROW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "date": {"type": ["string", "null"]},
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "no": {"type": "integer"},
                    "value": {"type": ["integer", "null"]},
                    "value_crossed_out": {"type": "boolean"},
                    "open": {"type": ["string", "integer", "null"]},
                    "shift1": {"type": ["string", "integer", "null"]},
                    "close": {"type": ["string", "integer", "null"]},
                },
                "required": ["no", "value", "value_crossed_out", "open", "shift1", "close"],
            },
        },
    },
    "required": ["date", "rows"],
}


def _clean_counter(val: Any) -> tuple[int | None, str | None]:
    """Parse counter value. Treats blank, '-', '.', null as None; preserves slash strings like '6/7'."""
    if val is None:
        return None, None
    s = str(val).strip()
    if s in {"", "-", "—", "–", ".", "null", "None"}:
        return None, None
    if "/" in s:
        return None, s
    m = re.search(r"\d+", s)
    if not m:
        return None, None
    return int(m.group(0)), None


def _build_prompt(start_no: int, end_no: int) -> str:
    return (
        f"Handwritten Texas Lottery daily sheet half showing ONLY rows {start_no} to {end_no}.\n"
        "Columns: No., Value, Open, Shift 1, Close, Sold, Total (ignore Sold and Total).\n"
        "STRICT RULES:\n"
        "- Crossed-out Value: use the FINAL handwritten override number and set value_crossed_out=true.\n"
        "- Blank, dash (-), or single dot (.) means null. Zero (0) IS real.\n"
        "- Strip leading zeros (09 -> 9, 02 -> 2).\n"
        "- Crossed-out Open/Shift1/Close: use the final rewritten value.\n"
        "- SLASH VALUES like 6/7 or 7/9 or 21/22: keep the EXACT string (e.g. \"6/7\") — do NOT pick one side.\n"
        "- Return EVERY row in this half that has a Value or data (even if Open/Shift1/Close are dashes).\n"
        "Return strict JSON matching the schema."
    )


class LotterySheetHandler(BaseOCRHandler):
    doc_type = "lottery_sheet"
    description = "Handwritten daily scratch-off sheet (slots 1-80, split-half OCR)"
    supports_multi_photo = False

    async def process(
        self,
        *,
        job_id: int,
        photo_paths: list[str],
        business_date: str | None,
    ) -> OCRResult:
        img = load_image(photo_paths[0])
        left, right = split_horizontal_halves(img, overlap_ratio=0.04)

        left_b64 = to_jpeg_b64(resize_max(left, 1440), quality=86)
        right_b64 = to_jpeg_b64(resize_max(right, 1440), quality=86)

        l_data, l_raw, model_used = await ollama_client.chat_json(
            prompt=_build_prompt(1, 40), images_b64=[left_b64], schema=_LOTTERY_ROW_SCHEMA, num_ctx=5120
        )
        r_data, r_raw, _ = await ollama_client.chat_json(
            prompt=_build_prompt(41, 80), images_b64=[right_b64], schema=_LOTTERY_ROW_SCHEMA, num_ctx=5120
        )

        # Load slot registry + cached game pack sizes
        with get_db() as conn:
            slot_rows = conn.execute(
                """SELECT s.slot_no, s.current_value, s.current_game_no, g.pack_size
                   FROM lottery_slots s
                   LEFT JOIN lottery_games g ON g.game_no = s.current_game_no"""
            ).fetchall()
            slot_map = {int(r["slot_no"]): dict(r) for r in slot_rows}

        merged: dict[int, dict[str, Any]] = {}
        for src in (l_data.get("rows", []), r_data.get("rows", [])):
            for row in src:
                no = int(row.get("no") or 0)
                if 1 <= no <= 80:
                    merged[no] = row

        warnings: list[str] = []
        overrides: list[dict[str, Any]] = []
        entries: list[dict[str, Any]] = []

        for no in range(1, 81):
            raw = merged.get(no)
            slot = slot_map.get(no, {})
            if not raw:
                continue

            val = int(raw["value"]) if raw.get("value") is not None else int(slot.get("current_value") or 0)
            if val <= 0:
                continue

            open_val, open_slash = _clean_counter(raw.get("open"))
            sh1_val, sh1_slash = _clean_counter(raw.get("shift1"))
            close_val, close_slash = _clean_counter(raw.get("close"))
            row_flags: list[str] = []

            raw_slash = close_slash or sh1_slash or open_slash
            if raw_slash:
                row_flags.append("slash_needs_review")
                warnings.append(f"Slot #{no}: slash value '{raw_slash}' — pick Correction or Dual Stacked Pack.")

            # Rule: Open is dash/blank + Close/Shift1 written => new pack started at Open = 1
            if open_val is None and (close_val is not None or sh1_val is not None):
                open_val = 1
                row_flags.append("dash_open_defaulted_to_1")
                warnings.append(f"Slot #{no}: dash Open with closing value — defaulted Open=1 (verify activation).")

            # Rule: All dashes => Out of Stock / empty slot
            if open_val is None and sh1_val is None and close_val is None:
                row_flags.append("out_of_stock")

            reg_val = int(slot.get("current_value") or 0)
            value_overridden = bool(raw.get("value_crossed_out")) or (reg_val > 0 and val != reg_val)
            if value_overridden:
                row_flags.append("value_override")
                overrides.append({"slot_no": no, "old_value": reg_val, "new_value": val})

            end_val = close_val if close_val is not None else sh1_val
            sold = 0
            pack_size_used = slot.get("pack_size")
            if end_val is not None and not raw_slash:
                sold, pack_size_used, calc_flags = calc_sold(
                    open_val=open_val,
                    end_val=end_val,
                    face_value=val,
                    packs_activated=0,
                    pack_size_override=slot.get("pack_size"),
                )
                row_flags.extend(calc_flags)
                if "confirm_3_dollar_pack_size_75_or_125" in calc_flags:
                    warnings.append(f"Slot #{no} ($3): link Game # to confirm pack size (75 vs 125).")

            entries.append(
                {
                    "slot_no": no,
                    "game_no": slot.get("current_game_no"),
                    "value": val,
                    "value_overridden": value_overridden,
                    "open_val": open_val,
                    "shift1_val": sh1_val,
                    "close_val": close_val,
                    "raw_close": raw_slash,
                    "slash_mode": None,
                    "packs_activated": 0,
                    "pack_size_used": pack_size_used,
                    "sold": sold,
                    "total": round(sold * val, 2),
                    "flags": row_flags,
                }
            )

        if overrides:
            warnings.append(f"{len(overrides)} crossed-out Value change(s) detected — confirm to update slots & generate clean printable PDF.")

        return OCRResult(
            parsed={
                "sheet_date": l_data.get("date") or r_data.get("date") or business_date,
                "entries": entries,
                "value_overrides": overrides,
                "scratch_total": round(sum(e["total"] for e in entries), 2),
            },
            raw_response=f"LEFT:\n{l_raw}\n\nRIGHT:\n{r_raw}",
            model_used=model_used,
            checksum_ok=None,
            warnings=warnings,
        )
