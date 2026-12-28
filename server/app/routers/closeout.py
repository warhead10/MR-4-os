from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.auth import get_current_user, require_owner
from app.db import get_db, utc_now_iso
from app.events import bus
from app.services.rollover_check import verify_rollovers_for_date
from app.utils.calc import calc_closeout, r2
from app.utils.dates import validate_business_date

router = APIRouter(prefix="/api/closeout", tags=["closeout"])


class LotteryEntryIn(BaseModel):
    slot_no: int = Field(ge=1, le=80)
    game_no: int | None = None
    value: int = Field(ge=0)
    value_overridden: bool = False
    open_val: int | None = None
    shift1_val: int | None = None
    close_val: int | None = None
    raw_close: str | None = None
    slash_mode: str | None = None
    back_open_val: int | None = None
    back_close_val: int | None = None
    packs_activated: int = 0
    pack_size_used: int | None = None
    sold: int = 0
    total: float = 0.0
    flags: list[str] = Field(default_factory=list)


class CloseoutSaveIn(BaseModel):
    business_date: str
    status: Literal["draft", "saved"] = "saved"
    taxable_sales: float = 0.0
    non_tax_sales: float = 0.0
    lotto_net_sales: float = 0.0
    scratch_lottery_sales: float = 0.0
    gas_tank_sales: float = 0.0
    sales_tax: float = 0.0
    pos_credit_debit: float = 0.0
    offer_tenders_total: float = 0.0
    gas_outside_cc: float = 0.0
    lottery_payouts: float = 0.0
    vendor_cash_paid_out: float = 0.0
    vendor_paid_out_note: str | None = None
    notes: str | None = None
    entries: list[LotteryEntryIn] = Field(default_factory=list)


class LegacyRecordIn(BaseModel):
    records: list[dict[str, Any]]


def _require_valid_date(raw: str) -> str:
    try:
        return validate_business_date(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _can_edit_record(rec: dict[str, Any], user: dict[str, Any]) -> bool:
    if user["role"] == "owner":
        return True
    if rec.get("status") == "draft":
        return True
    saved_at = rec.get("saved_at")
    if not saved_at:
        return True
    try:
        dt = datetime.fromisoformat(saved_at.replace("Z", "+00:00"))
        hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
        return hours < 24.0
    except Exception:
        return False


@router.get("/records")
def list_records(limit: int = 60, _: dict = Depends(get_current_user)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM daily_records ORDER BY business_date DESC LIMIT ?",
            (min(max(limit, 1), 365),),
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/records/{business_date}")
def get_record(business_date: str, user: dict = Depends(get_current_user)) -> dict:
    bdate = _require_valid_date(business_date)
    with get_db() as conn:
        rec = conn.execute("SELECT * FROM daily_records WHERE business_date = ?", (bdate,)).fetchone()
        if not rec:
            raise HTTPException(status_code=404, detail="No closeout record for that date")
        entries = conn.execute(
            "SELECT * FROM lottery_entries WHERE record_id = ? ORDER BY slot_no ASC",
            (rec["id"],),
        ).fetchall()
        terminal = conn.execute("SELECT * FROM terminal_summaries WHERE business_date = ?", (bdate,)).fetchone()
        gas = conn.execute("SELECT * FROM gas_reports WHERE business_date = ?", (bdate,)).fetchone()
        pos = conn.execute("SELECT * FROM pos_reports WHERE business_date = ?", (bdate,)).fetchone()
    rec_d = dict(rec)
    rec_d["can_edit"] = _can_edit_record(rec_d, user)
    parsed_entries = []
    for e in entries:
        ed = dict(e)
        ed["flags"] = json.loads(ed.pop("flags_json") or "[]")
        parsed_entries.append(ed)
    return {
        "record": rec_d,
        "lottery_entries": parsed_entries,
        "terminal_summary": dict(terminal) if terminal else None,
        "gas_report": dict(gas) if gas else None,
        "pos_report": dict(pos) if pos else None,
    }


@router.post("/save")
def save_closeout(body: CloseoutSaveIn, user: dict = Depends(get_current_user)) -> dict:
    bdate = _require_valid_date(body.business_date)
    now = utc_now_iso()
    scratch_total = (
        r2(sum(e.total for e in body.entries)) if body.entries else r2(body.scratch_lottery_sales)
    )
    computed = calc_closeout(
        taxable_sales=body.taxable_sales,
        non_tax_sales=body.non_tax_sales,
        lotto_net_sales=body.lotto_net_sales,
        scratch_lottery_sales=scratch_total,
        gas_tank_sales=body.gas_tank_sales,
        sales_tax=body.sales_tax,
        pos_credit_debit=body.pos_credit_debit,
        offer_tenders_total=body.offer_tenders_total,
        gas_outside_cc=body.gas_outside_cc,
        lottery_payouts=body.lottery_payouts,
        vendor_cash_paid_out=body.vendor_cash_paid_out,
    )

    with get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM daily_records WHERE business_date = ?", (bdate,)
        ).fetchone()
        if existing:
            ex_d = dict(existing)
            if not _can_edit_record(ex_d, user):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This record is locked (>24h old). Ask an Owner to edit it.",
                )
            # Staff CANNOT revert a saved record back to draft to bypass the 24h lock!
            if user["role"] != "owner" and ex_d["status"] == "saved" and body.status == "draft":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff cannot revert a saved record back to draft.",
                )
            final_status = body.status
            # Preserve original saved_at so editing NEVER resets the 24-hour staff lock!
            saved_at = ex_d["saved_at"] or (now if final_status == "saved" else None)

            rec_id = int(ex_d["id"])
            conn.execute(
                """UPDATE daily_records SET
                   status=?, taxable_sales=?, non_tax_sales=?, lotto_net_sales=?, scratch_lottery_sales=?,
                   gas_tank_sales=?, sales_tax=?, pos_credit_debit=?, offer_tenders_total=?, gas_outside_cc=?,
                   total_credit_card=?, lottery_payouts=?, vendor_cash_paid_out=?, vendor_paid_out_note=?,
                   total_business=?, cash_to_deposit=?, notes=?, saved_at=?, version=version+1, updated_at=?, updated_by=?
                   WHERE id=?""",
                (
                    final_status, r2(body.taxable_sales), r2(body.non_tax_sales), r2(body.lotto_net_sales),
                    scratch_total, r2(body.gas_tank_sales), r2(body.sales_tax), r2(body.pos_credit_debit),
                    r2(body.offer_tenders_total), r2(body.gas_outside_cc), computed["total_credit_card"],
                    r2(body.lottery_payouts), r2(body.vendor_cash_paid_out), body.vendor_paid_out_note,
                    computed["total_business"], computed["cash_to_deposit"], body.notes, saved_at, now, user["id"], rec_id,
                ),
            )
            if body.entries:
                conn.execute("DELETE FROM lottery_entries WHERE record_id = ?", (rec_id,))
        else:
            final_status = body.status
            saved_at = now if final_status == "saved" else None
            cur = conn.execute(
                """INSERT INTO daily_records
                   (business_date, status, taxable_sales, non_tax_sales, lotto_net_sales, scratch_lottery_sales,
                    gas_tank_sales, sales_tax, pos_credit_debit, offer_tenders_total, gas_outside_cc,
                    total_credit_card, lottery_payouts, vendor_cash_paid_out, vendor_paid_out_note,
                    total_business, cash_to_deposit, notes, saved_at, version, updated_at, updated_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (
                    bdate, final_status, r2(body.taxable_sales), r2(body.non_tax_sales),
                    r2(body.lotto_net_sales), scratch_total, r2(body.gas_tank_sales), r2(body.sales_tax),
                    r2(body.pos_credit_debit), r2(body.offer_tenders_total), r2(body.gas_outside_cc),
                    computed["total_credit_card"], r2(body.lottery_payouts), r2(body.vendor_cash_paid_out),
                    body.vendor_paid_out_note, computed["total_business"], computed["cash_to_deposit"],
                    body.notes, saved_at, now, user["id"],
                ),
            )
            rec_id = int(cur.lastrowid)

        for e in body.entries:
            conn.execute(
                """INSERT INTO lottery_entries
                   (record_id, slot_no, game_no, value, value_overridden, open_val, shift1_val, close_val,
                    raw_close, slash_mode, back_open_val, back_close_val, packs_activated, pack_size_used,
                    sold, total, flags_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rec_id, e.slot_no, e.game_no, e.value, int(e.value_overridden), e.open_val,
                    e.shift1_val, e.close_val, e.raw_close, e.slash_mode, e.back_open_val,
                    e.back_close_val, e.packs_activated, e.pack_size_used, e.sold, r2(e.total),
                    json.dumps(e.flags),
                ),
            )
        saved_rec = dict(conn.execute("SELECT * FROM daily_records WHERE id = ?", (rec_id,)).fetchone())
        saved_rec["can_edit"] = _can_edit_record(saved_rec, user)

    bus.publish("closeout_updated", {"business_date": bdate, "status": final_status, "by": user["username"]})
    return saved_rec


@router.delete("/records/{business_date}")
def delete_record(business_date: str, _: dict = Depends(require_owner)) -> dict:
    bdate = _require_valid_date(business_date)
    with get_db() as conn:
        cur = conn.execute("DELETE FROM daily_records WHERE business_date = ?", (bdate,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Record not found")
    bus.publish("closeout_deleted", {"business_date": bdate})
    return {"deleted": bdate}


@router.post("/reconcile/{business_date}")
def reconcile_rollovers(
    business_date: str,
    entries: list[LotteryEntryIn],
    _: dict = Depends(get_current_user),
) -> dict:
    bdate = _require_valid_date(business_date)
    return verify_rollovers_for_date(bdate, [e.model_dump() for e in entries])


@router.post("/import-legacy")
def import_legacy_records(body: LegacyRecordIn, user: dict = Depends(require_owner)) -> dict:
    """1-tap import of old mr4-foodmart localStorage `mr4_records` JSON array."""
    imported = 0
    skipped = 0
    now = utc_now_iso()
    with get_db() as conn:
        for r in body.records:
            try:
                bdate = validate_business_date(str(r.get("date") or ""))
            except ValueError:
                skipped += 1
                continue
            exists = conn.execute("SELECT id FROM daily_records WHERE business_date = ?", (bdate,)).fetchone()
            if exists:
                skipped += 1
                continue
            saved_ms = r.get("savedAt")
            saved_iso = (
                datetime.fromtimestamp(float(saved_ms) / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
                if saved_ms
                else now
            )
            cur = conn.execute(
                """INSERT INTO daily_records
                   (business_date, status, taxable_sales, non_tax_sales, lotto_net_sales, scratch_lottery_sales,
                    gas_tank_sales, sales_tax, pos_credit_debit, offer_tenders_total, gas_outside_cc,
                    total_credit_card, lottery_payouts, total_business, cash_to_deposit, notes, saved_at,
                    version, updated_at, updated_by)
                   VALUES (?, 'saved', ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, 'Imported from legacy v9', ?, 1, ?, ?)""",
                (
                    bdate,
                    r2(r.get("taxable")), r2(r.get("nontax")), r2(r.get("lotto")), r2(r.get("lotteryTotal")),
                    r2(r.get("gas")), r2(r.get("tax")), r2(r.get("creditDebit")), r2(r.get("creditDebit")),
                    r2(r.get("lotteryPayouts")), r2(r.get("totalBusiness")), r2(r.get("cashToDeposit")),
                    saved_iso, now, user["id"],
                ),
            )
            rec_id = int(cur.lastrowid)
            for t in (r.get("tickets") or []):
                val = int(t.get("value") or 0)
                if val <= 0:
                    continue
                conn.execute(
                    """INSERT OR IGNORE INTO lottery_entries
                       (record_id, slot_no, value, open_val, shift1_val, close_val, sold, total, flags_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]')""",
                    (
                        rec_id, int(t["no"]), val,
                        t.get("open"), t.get("shift1"), t.get("close"),
                        int(t.get("sold") or 0), r2(t.get("total")),
                    ),
                )
            imported += 1
    bus.publish("closeout_imported", {"imported": imported})
    return {"imported": imported, "skipped": skipped}
