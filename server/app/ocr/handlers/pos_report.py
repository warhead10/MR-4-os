from __future__ import annotations

import json
from typing import Any

from app.db import get_db, utc_now_iso
from app.ocr.handlers.base import BaseOCRHandler, OCRResult
from app.ocr.ollama_client import ollama_client
from app.ocr.preprocess import prepare_for_ocr
from app.utils.calc import check_pos_report_checksum

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "terminal_id": {"type": ["string", "null"]},
        "printed_at": {"type": ["string", "null"]},
        "taxable_sales": {"type": "number"},
        "taxable_other_sales": {"type": "number"},
        "sales_tax": {"type": "number"},
        "non_tax_product_line": {"type": "number"},
        "other_sales_general": {"type": "number"},
        "gross_sales": {"type": "number"},
        "cash": {"type": "number"},
        "check": {"type": "number"},
        "credit_debit": {"type": "number"},
        "coupon": {"type": "number"},
        "offer_tenders": {"type": "object"},
        "non_tax_dept_only": {"type": "number"},
        "lottery_redemption": {"type": "number"},
        "cancelled_baskets": {"type": "number"},
        "voided_items": {"type": "number"},
        "age_ver_total": {"type": "integer"},
        "age_ver_scanned": {"type": "integer"},
        "dept_sales": {"type": "object"},
    },
    "required": [
        "taxable_sales",
        "sales_tax",
        "non_tax_product_line",
        "gross_sales",
        "cash",
        "credit_debit",
        "offer_tenders",
        "non_tax_dept_only",
    ],
}

_PROMPT = (
    "Store POS Terminal Reports thermal receipt (may be 1 full photo or 2 overlapping photos).\n"
    "CRITICAL RULES:\n"
    "- taxable_sales = 'Taxable Product Sales' (top summary)\n"
    "- taxable_other_sales = 'Taxable Other Sales' (0 if 0.00)\n"
    "- sales_tax = 'Total Tax and Fees' / 'Sales Tax (Tax)'\n"
    "- non_tax_product_line = top-line 'Non-Taxable Product Sale' (for checksum ONLY — contains Gas/Lottery/Lotto!)\n"
    "- other_sales_general = 'Non-Taxable Other Sales'\n"
    "- gross_sales = 'Gross Sales'\n"
    "- cash, check, credit_debit, coupon\n"
    "- offer_tenders = ALL custom tender lines listed after Coupon and before Payout and Drops "
    "(e.g. {\"altri\": 32.25, \"loyal\": 10.40, \"alpvd\": 5.50}). Do NOT drop unknown tender names.\n"
    "- non_tax_dept_only = EXACT dollar amount of the 'Non-Taxable' row inside 'Net Product Sales' department list "
    "(NOT the top-line 'Non-Taxable Product Sale'!)\n"
    "- dept_sales = map of every row in 'Net Product Sales' to {qty, dollars} (Beer, Cigarettes, Drinks, etc.)\n"
    "- Also grab lottery_redemption, cancelled_baskets, voided_items, age_ver_total, age_ver_scanned, terminal_id, printed_at.\n"
    "Return strict JSON matching the schema."
)


class POSReportHandler(BaseOCRHandler):
    doc_type = "pos_report"
    description = "Store POS terminal report (1 full photo or 2 overlapping shots)"
    supports_multi_photo = True

    async def process(self, *, job_id: int, photo_paths: list[str], business_date: str | None) -> OCRResult:
        imgs = [prepare_for_ocr(p, max_side=1536) for p in photo_paths[:2]]
        parsed, raw, model_used = await ollama_client.chat_json(
            prompt=_PROMPT, images_b64=imgs, schema=_SCHEMA, num_ctx=5120
        )
        ok, diffs = check_pos_report_checksum(parsed)
        offer_total = round(sum(float(v or 0) for v in (parsed.get("offer_tenders") or {}).values()), 2)
        parsed["offer_tenders_total"] = offer_total
        parsed["checksum_diffs"] = diffs
        if business_date:
            with get_db() as conn:
                conn.execute(
                    """INSERT INTO pos_reports
                       (business_date, terminal_id, printed_at, taxable_sales, sales_tax, non_tax_product_line,
                        non_tax_dept_only, other_sales_general, gross_sales, cash, credit_debit, offer_tenders_json,
                        offer_tenders_total, lottery_redemption, cancelled_baskets, voided_items, age_ver_total,
                        age_ver_scanned, dept_sales_json, checksum_ok, source_job_id, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(business_date) DO UPDATE SET
                         terminal_id=excluded.terminal_id, printed_at=excluded.printed_at,
                         taxable_sales=excluded.taxable_sales, sales_tax=excluded.sales_tax,
                         non_tax_product_line=excluded.non_tax_product_line, non_tax_dept_only=excluded.non_tax_dept_only,
                         other_sales_general=excluded.other_sales_general, gross_sales=excluded.gross_sales,
                         cash=excluded.cash, credit_debit=excluded.credit_debit,
                         offer_tenders_json=excluded.offer_tenders_json, offer_tenders_total=excluded.offer_tenders_total,
                         lottery_redemption=excluded.lottery_redemption, cancelled_baskets=excluded.cancelled_baskets,
                         voided_items=excluded.voided_items, age_ver_total=excluded.age_ver_total,
                         age_ver_scanned=excluded.age_ver_scanned, dept_sales_json=excluded.dept_sales_json,
                         checksum_ok=excluded.checksum_ok, source_job_id=excluded.source_job_id""",
                    (
                        business_date, parsed.get("terminal_id"), parsed.get("printed_at"),
                        float(parsed.get("taxable_sales") or 0), float(parsed.get("sales_tax") or 0),
                        float(parsed.get("non_tax_product_line") or 0), float(parsed.get("non_tax_dept_only") or 0),
                        float(parsed.get("other_sales_general") or 0), float(parsed.get("gross_sales") or 0),
                        float(parsed.get("cash") or 0), float(parsed.get("credit_debit") or 0),
                        json.dumps(parsed.get("offer_tenders") or {}), offer_total,
                        float(parsed.get("lottery_redemption") or 0), float(parsed.get("cancelled_baskets") or 0),
                        float(parsed.get("voided_items") or 0), int(parsed.get("age_ver_total") or 0),
                        int(parsed.get("age_ver_scanned") or 0), json.dumps(parsed.get("dept_sales") or {}),
                        int(ok), job_id, utc_now_iso(),
                    ),
                )
        warnings = [] if ok else [f"POS checksum mismatch: {diffs} — verify Sales & Tenders totals."]
        return OCRResult(parsed=parsed, raw_response=raw, model_used=model_used, checksum_ok=ok, warnings=warnings)
