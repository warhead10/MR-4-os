from __future__ import annotations

from typing import Any

from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import prepare_for_ocr

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "date": {"type": ["string", "null"]},
        "cigarettes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "brand": {"type": "string"},
                    "cartons": {"type": "integer"},
                },
                "required": ["brand", "cartons"],
            },
        },
        "lotto_activated": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "game_no": {"type": "integer"},
                    "slot_no": {"type": ["integer", "null"]},
                    "value": {"type": ["integer", "null"]},
                },
                "required": ["game_no"],
            },
        },
        "vendor_paid_outs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "amount": {"type": "number"},
                    "source": {"type": ["string", "null"]},
                },
                "required": ["vendor", "amount"],
            },
        },
    },
    "required": ["cigarettes", "lotto_activated", "vendor_paid_outs"],
}

_PROMPT = (
    "Handwritten convenience-store daily fill sheet (sealed cigarette cartons pulled from office room).\n"
    "There may be MULTIPLE sections on the page (even written later in different ink at the bottom!):\n"
    "1. cigarettes: EVERY cigarette brand/style line and carton count (e.g. 'Marlboro gold shorts - 1'). "
    "   Do NOT ignore lines added below subtotals or at the bottom!\n"
    "2. lotto_activated: handwritten notes like '#2749 - (29) - $20' -> {game_no: 2749, slot_no: 29, value: 20}.\n"
    "3. vendor_paid_outs: boxed notes like 'Fellfree Paid $432 from M2' -> {vendor: 'Fellfree', amount: 432, source: 'M2'}.\n"
    "Return strict JSON matching the schema."
)


class CigaretteFillHandler(BaseOCRHandler):
    doc_type = "cigarette_fill"
    description = "Handwritten daily cigarette carton fill sheet (+ lotto/paid-out notes)"
    supports_multi_photo = False

    async def process(self, *, job_id: int, photo_paths: list[str], business_date: str | None) -> OCRResult:
        b64 = prepare_for_ocr(photo_paths[0], max_side=1400)
        parsed, raw, model_used = await ollama_client.chat_json(
            prompt=_PROMPT, images_b64=[b64], schema=_SCHEMA, num_ctx=4096
        )

        # Combine duplicate brand mentions (e.g., 'Marlboro gold short' listed twice -> 2 cartons!)
        totals: dict[str, int] = {}
        for item in parsed.get("cigarettes", []):
            brand = str(item.get("brand") or "").strip()
            qty = int(item.get("cartons") or 0)
            if not brand or qty <= 0:
                continue
            key = brand.lower().replace("'", "")
            totals[key] = totals.get(key, 0) + qty

        parsed["total_cartons"] = sum(totals.values())
        warnings: list[str] = ["Review cigarette brand matches before deducting office-room cartons."]
        if parsed.get("vendor_paid_outs"):
            warnings.append("Vendor cash paid-out note found — confirm if it should deduct from Cash to Deposit.")
        return OCRResult(parsed=parsed, raw_response=raw, model_used=model_used, checksum_ok=None, warnings=warnings)
