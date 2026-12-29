from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import get_current_user, require_owner
from app.db import get_db, utc_now_iso
from app.events import bus
from app.services.audit import get_idempotent_response, log_audit, store_idempotent_response
from app.services.rollover_check import verify_rollovers_for_date
from app.utils.calc import DEFAULT_MAX_COUNTER, calc_closeout, calc_sold, r2
from app.utils.dates import validate_business_date

router = APIRouter(prefix="/api/closeout", tags=["closeout"])

# Flags that describe user/OCR provenance rather than derived counter math
_PRESERVED_FLAGS = {"slash_needs_review", "dash_open_defaulted_to_1", "value_override", "out_of_stock"}


class LotteryEntryIn(BaseModel):
    slot_no: int = Field(ge=1, le=80)
    game_no: int | None = Field(default=None, gt=0)
    value: int = Field(ge=0, le=200)
    value_overridden: bool = False
    open_val: int | None = Field(default=None, ge=0, le=500)
    shift1_val: int | None = Field(default=None, ge=0, le=500)
    close_val: int | None = Field(default=None, ge=0, le=500)
    raw_close: str | None = Field(default=None, max_length=24)
    slash_mode: Literal["correction", "dual_pack"] | None = None
    back_open_val: int | None = Field(default=None, ge=0, le=500)
    back_close_val: int | None = Field(default=None, ge=0, le=500)
    packs_activated: int = Field(default=0, ge=0, le=20)
    # Accepted for compatibility with older clients, but IGNORED — backend recomputes authoritatively!
    pack_size_used: int | None = None
    sold: int = 0
    total: float = 0.0
    flags: list[str] = Field(default_factory=list)


class CloseoutSaveIn(BaseModel):
    business_date: str
    status: Literal["draft", "saved"] = "saved"
    expected_version: int | None = Field(default=None, ge=1)
    taxable_sales: float = Field(default=0.0, ge=0)
    non_tax_sales: float = Field(default=0.0, ge=0)
    lotto_net_sales: float = Field(default=0.0, ge=0)
    scratch_lottery_sales: float = Field(default=0.0, ge=0)
    gas_tank_sales: float = Field(default=0.0, ge=0)
    sales_tax: float = Field(default=0.0, ge=0)
    pos_credit_debit: float = Field(default=0.0, ge=0)
    offer_tenders_total: float = Field(default=0.0, ge=0)
    gas_outside_cc: float = Field(default=0.0, ge=0)
    lottery_payouts: float = Field(default=0.0, ge=0)
    vendor_cash_paid_out: float = Field(default=0.0, ge=0)
    vendor_paid_out_note: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=2000)
    # None = omitted (keep existing DB rows), [] = explicitly clear all rows, [...] = replace rows
    entries: list[LotteryEntryIn] | None = None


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


def _recompute_entries(conn, raw_entries: list[LotteryEntryIn]) -> list[dict[str, Any]]:
    """Authoritative server-side lottery calculation (never trusts frontend sold/total/pack_size)."""
    seen_slots: set[int] = set()
    game_rows = conn.execute("SELECT game_no, pack_size FROM lottery_games").fetchall()
    game_pack_map = {int(r["game_no"]): int(r["pack_size"]) for r in game_rows}
    slot_rows = conn.execute("SELECT slot_no, current_game_no FROM lottery_slots").fetchall()
    slot_game_map = {int(r["slot_no"]): r["current_game_no"] for r in slot_rows}

    computed_entries: list[dict[str, Any]] = []
    for e in raw_entries:
        if e.slot_no in seen_slots:
            raise HTTPException(status_code=400, detail=f"Duplicate entry for lottery slot #{e.slot_no}.")
        seen_slots.add(e.slot_no)

        val = int(e.value)
        game_no = e.game_no if e.game_no is not None else slot_game_map.get(e.slot_no)
        pack_override = game_pack_map.get(int(game_no)) if game_no is not None else None
        max_c = pack_override or DEFAULT_MAX_COUNTER.get(val, 0)

        kept_flags = [f for f in e.flags if f in _PRESERVED_FLAGS]
        sold = 0
        pack_size_used: int | None = max_c or None

        if val <= 0:
            sold = 0
        elif e.raw_close and not e.slash_mode:
            # Unresolved slash value: do not fabricate a sale until user chooses Fix or Dual
            if "slash_needs_review" not in kept_flags:
                kept_flags.append("slash_needs_review")
        elif e.slash_mode == "dual_pack":
            front_end = e.close_val if e.close_val is not None else e.shift1_val
            front_sold = 0
            back_sold = 0
            if front_end is not None:
                front_sold, pack_size_used, f_flags = calc_sold(
                    open_val=e.open_val,
                    end_val=front_end,
                    face_value=val,
                    packs_activated=e.packs_activated,
                    pack_size_override=pack_override,
                )
                kept_flags.extend(f_flags)
            if e.back_close_val is not None:
                b_open = e.back_open_val if e.back_open_val is not None else 1
                back_sold, _, b_flags = calc_sold(
                    open_val=b_open,
                    end_val=e.back_close_val,
                    face_value=val,
                    packs_activated=0,
                    pack_size_override=pack_override,
                )
                kept_flags.extend(b_flags)
            sold = front_sold + back_sold
        else:
            end_val = e.close_val if e.close_val is not None else e.shift1_val
            if end_val is not None:
                sold, pack_size_used, c_flags = calc_sold(
                    open_val=e.open_val,
                    end_val=end_val,
                    face_value=val,
                    packs_activated=e.packs_activated,
                    pack_size_override=pack_override,
                )
                kept_flags.extend(c_flags)

        # Deduplicate flags while preserving order
        flags = list(dict.fromkeys(kept_flags))
        total = r2(sold * val)
        computed_entries.append(
            {
                "slot_no": e.slot_no,
                "game_no": int(game_no) if game_no is not None else None,
                "value": val,
                "value_overridden": int(e.value_overridden),
                "open_val": e.open_val,
                "shift1_val": e.shift1_val,
                "close_val": e.close_val,
                "raw_close": e.raw_close,
                "slash_mode": e.slash_mode,
                "back_open_val": e.back_open_val,
                "back_close_val": e.back_close_val,
                "packs_activated": e.packs_activated,
                "pack_size_used": pack_size_used,
                "sold": sold,
                "total": total,
                "flags": flags,
            }
        )
    return computed_entries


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
def save_closeout(
    body: CloseoutSaveIn,
    user: dict = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    bdate = _require_valid_date(body.business_date)
    now = utc_now_iso()

    with get_db() as conn:
        # Offline retry deduplication
        cached = get_idempotent_response(conn, idempotency_key, f"closeout_save:{bdate}")
        if cached:
            code, payload = cached
            return JSONResponse(status_code=code, content=payload)

        existing = conn.execute(
            "SELECT * FROM daily_records WHERE business_date = ?", (bdate,)
        ).fetchone()

        # Authoritatively compute lottery entries (or keep existing when entries is None)
        entries_to_write: list[dict[str, Any]] | None = None
        if body.entries is not None:
            entries_to_write = _recompute_entries(conn, body.entries)
            scratch_total = r2(sum(e["total"] for e in entries_to_write))
        elif existing:
            cur_sum = conn.execute(
                "SELECT COALESCE(SUM(total), 0) AS s, COUNT(*) AS c FROM lottery_entries WHERE record_id = ?",
                (existing["id"],),
            ).fetchone()
            scratch_total = r2(cur_sum["s"]) if cur_sum["c"] > 0 else r2(body.scratch_lottery_sales)
        else:
            scratch_total = r2(body.scratch_lottery_sales)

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

        if existing:
            ex_d = dict(existing)
            if not _can_edit_record(ex_d, user):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This record is locked (>24h old). Ask an Owner to edit it.",
                )
            if user["role"] != "owner" and ex_d["status"] == "saved" and body.status == "draft":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff cannot revert a saved record back to draft.",
                )
            # Optimistic concurrency control prevents multi-device lost updates
            if body.expected_version is not None and int(body.expected_version) != int(ex_d["version"]):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Conflict: {bdate} was updated on another device "
                        f"(your copy v{body.expected_version}, server v{ex_d['version']}). Reload before saving."
                    ),
                )

            final_status = body.status
            saved_at = ex_d["saved_at"] or (now if final_status == "saved" else None)
            rec_id = int(ex_d["id"])
            cur_upd = conn.execute(
                """UPDATE daily_records SET
                   status=?, taxable_sales=?, non_tax_sales=?, lotto_net_sales=?, scratch_lottery_sales=?,
                   gas_tank_sales=?, sales_tax=?, pos_credit_debit=?, offer_tenders_total=?, gas_outside_cc=?,
                   total_credit_card=?, lottery_payouts=?, vendor_cash_paid_out=?, vendor_paid_out_note=?,
                   total_business=?, cash_to_deposit=?, notes=?, saved_at=?, version=version+1, updated_at=?, updated_by=?
                   WHERE id=? AND version=?""",
                (
                    final_status, r2(body.taxable_sales), r2(body.non_tax_sales), r2(body.lotto_net_sales),
                    scratch_total, r2(body.gas_tank_sales), r2(body.sales_tax), r2(body.pos_credit_debit),
                    r2(body.offer_tenders_total), r2(body.gas_outside_cc), computed["total_credit_card"],
                    r2(body.lottery_payouts), r2(body.vendor_cash_paid_out), body.vendor_paid_out_note,
                    computed["total_business"], computed["cash_to_deposit"], body.notes, saved_at, now, user["id"],
                    rec_id, int(ex_d["version"]),
                ),
            )
            if cur_upd.rowcount == 0:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Conflict: {bdate} changed concurrently. Reload and try again.",
                )
            # Replace entries even when explicitly sent as [] (prevents stale orphan entries!)
            if entries_to_write is not None:
                conn.execute("DELETE FROM lottery_entries WHERE record_id = ?", (rec_id,))
            before_audit = {
                "status": ex_d["status"],
                "total_business": ex_d["total_business"],
                "cash_to_deposit": ex_d["cash_to_deposit"],
                "version": ex_d["version"],
            }
            audit_action = "update_closeout"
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
            before_audit = None
            audit_action = "create_closeout"

        if entries_to_write is not None:
            for e in entries_to_write:
                conn.execute(
                    """INSERT INTO lottery_entries
                       (record_id, slot_no, game_no, value, value_overridden, open_val, shift1_val, close_val,
                        raw_close, slash_mode, back_open_val, back_close_val, packs_activated, pack_size_used,
                        sold, total, flags_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rec_id, e["slot_no"], e["game_no"], e["value"], e["value_overridden"], e["open_val"],
                        e["shift1_val"], e["close_val"], e["raw_close"], e["slash_mode"], e["back_open_val"],
                        e["back_close_val"], e["packs_activated"], e["pack_size_used"], e["sold"], e["total"],
                        json.dumps(e["flags"]),
                    ),
                )

        saved_rec = dict(conn.execute("SELECT * FROM daily_records WHERE id = ?", (rec_id,)).fetchone())
        saved_rec["can_edit"] = _can_edit_record(saved_rec, user)
        log_audit(
            conn,
            user=user,
            action=audit_action,
            entity_type="daily_record",
            entity_id=bdate,
            before=before_audit,
            after={
                "status": saved_rec["status"],
                "total_business": saved_rec["total_business"],
                "cash_to_deposit": saved_rec["cash_to_deposit"],
                "scratch_lottery_sales": saved_rec["scratch_lottery_sales"],
                "version": saved_rec["version"],
            },
        )
        store_idempotent_response(conn, idempotency_key, f"closeout_save:{bdate}", user["id"], 200, saved_rec)

    bus.publish(
        "closeout_updated",
        {"business_date": bdate, "status": final_status, "version": saved_rec["version"], "by": user["username"]},
    )
    return saved_rec


@router.delete("/records/{business_date}")
def delete_record(business_date: str, owner: dict = Depends(require_owner)) -> dict:
    bdate = _require_valid_date(business_date)
    with get_db() as conn:
        existing = conn.execute("SELECT * FROM daily_records WHERE business_date = ?", (bdate,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Record not found")
        conn.execute("DELETE FROM daily_records WHERE business_date = ?", (bdate,))
        log_audit(
            conn,
            user=owner,
            action="delete_closeout",
            entity_type="daily_record",
            entity_id=bdate,
            before={"total_business": existing["total_business"], "cash_to_deposit": existing["cash_to_deposit"]},
        )
    bus.publish("closeout_deleted", {"business_date": bdate})
    return {"deleted": bdate}


@router.post("/reconcile/{business_date}")
def reconcile_rollovers(
    business_date: str,
    entries: list[LotteryEntryIn],
    _: dict = Depends(get_current_user),
) -> dict:
    bdate = _require_valid_date(business_date)
    with get_db() as conn:
        computed = _recompute_entries(conn, entries)
    return verify_rollovers_for_date(bdate, computed)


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
        log_audit(
            conn,
            user=user,
            action="import_legacy",
            entity_type="daily_record",
            after={"imported": imported, "skipped": skipped},
        )
    bus.publish("closeout_imported", {"imported": imported})
    return {"imported": imported, "skipped": skipped}
