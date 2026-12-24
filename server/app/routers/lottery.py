from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth import get_current_user
from app.db import get_db, utc_now_iso
from app.events import bus
from app.services.pdf_sheet import generate_printable_lottery_sheet_pdf
from app.services.tx_lottery_lookup import lookup_tx_lottery_game, save_game
from app.utils.dates import current_business_date

router = APIRouter(prefix="/api/lottery", tags=["lottery"])


class GameUpsertIn(BaseModel):
    game_no: int = Field(gt=0)
    name: str | None = None
    value: int = Field(gt=0)
    pack_size: int = Field(gt=0)
    guaranteed_prize_per_pack: float | None = None


class SlotUpdateIn(BaseModel):
    value: int = Field(ge=0)
    game_no: int | None = None
    notes: str | None = None
    reason: str = "manual_update"
    changed_date: str | None = None


class OverrideItem(BaseModel):
    slot_no: int = Field(ge=1, le=80)
    new_value: int = Field(gt=0)


class ApplyOverridesIn(BaseModel):
    overrides: list[OverrideItem]
    changed_date: str | None = None


@router.get("/games")
def list_games(_: dict = Depends(get_current_user)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM lottery_games ORDER BY value DESC, game_no ASC").fetchall()
    return [dict(r) for r in rows]


@router.post("/games")
def upsert_game(body: GameUpsertIn, _: dict = Depends(get_current_user)) -> dict:
    saved = save_game(
        game_no=body.game_no,
        name=body.name,
        value=body.value,
        pack_size=body.pack_size,
        guaranteed_prize_per_pack=body.guaranteed_prize_per_pack,
        lookup_source="manual",
    )
    bus.publish("lottery_game_updated", {"game_no": saved["game_no"]})
    return saved


@router.get("/games/{game_no}/lookup")
async def lookup_game(
    game_no: int,
    refresh: bool = Query(False),
    _: dict = Depends(get_current_user),
) -> dict:
    result = await lookup_tx_lottery_game(game_no, force_refresh=refresh)
    if not result:
        raise HTTPException(
            status_code=404,
            detail=f"Game #{game_no} not found online or in cache. Add it manually via POST /api/lottery/games.",
        )
    return result


@router.get("/slots")
def list_slots(_: dict = Depends(get_current_user)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            """SELECT s.slot_no, s.current_value, s.current_game_no, s.notes, s.updated_at,
                      g.name AS game_name, g.pack_size, g.guaranteed_prize_per_pack
               FROM lottery_slots s
               LEFT JOIN lottery_games g ON g.game_no = s.current_game_no
               ORDER BY s.slot_no ASC"""
        ).fetchall()
    return [dict(r) for r in rows]


@router.put("/slots/{slot_no}")
def update_slot(slot_no: int, body: SlotUpdateIn, user: dict = Depends(get_current_user)) -> dict:
    if not (1 <= slot_no <= 80):
        raise HTTPException(status_code=400, detail="slot_no must be between 1 and 80")
    now = utc_now_iso()
    changed_date = body.changed_date or current_business_date()
    with get_db() as conn:
        prev = conn.execute("SELECT * FROM lottery_slots WHERE slot_no = ?", (slot_no,)).fetchone()
        if not prev:
            raise HTTPException(status_code=404, detail="Slot not found")
        if body.game_no is not None:
            g = conn.execute("SELECT game_no FROM lottery_games WHERE game_no = ?", (body.game_no,)).fetchone()
            if not g:
                raise HTTPException(status_code=400, detail=f"Game #{body.game_no} not in lottery_games yet.")
        if prev["current_value"] != body.value or prev["current_game_no"] != body.game_no:
            conn.execute(
                """INSERT INTO lottery_slot_history
                   (slot_no, old_value, new_value, old_game_no, new_game_no, changed_date, reason, changed_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (slot_no, prev["current_value"], body.value, prev["current_game_no"], body.game_no, changed_date, body.reason, user["id"], now),
            )
        conn.execute(
            "UPDATE lottery_slots SET current_value=?, current_game_no=?, notes=?, updated_at=?, updated_by=? WHERE slot_no=?",
            (body.value, body.game_no, body.notes, now, user["id"], slot_no),
        )
        updated = dict(conn.execute("SELECT * FROM lottery_slots WHERE slot_no = ?", (slot_no,)).fetchone())
    bus.publish("lottery_slot_updated", {"slot_no": slot_no, "value": body.value, "game_no": body.game_no})
    return updated


@router.post("/slots/apply-overrides")
def apply_overrides(body: ApplyOverridesIn, user: dict = Depends(get_current_user)) -> dict:
    """Apply confirmed crossed-out Value overrides from a scanned sheet so the next printable PDF is clean."""
    now = utc_now_iso()
    changed_date = body.changed_date or current_business_date()
    applied = 0
    with get_db() as conn:
        for ov in body.overrides:
            prev = conn.execute("SELECT * FROM lottery_slots WHERE slot_no = ?", (ov.slot_no,)).fetchone()
            if not prev or int(prev["current_value"]) == ov.new_value:
                continue
            conn.execute(
                """INSERT INTO lottery_slot_history
                   (slot_no, old_value, new_value, old_game_no, new_game_no, changed_date, reason, changed_by, created_at)
                   VALUES (?, ?, ?, ?, NULL, ?, 'ocr_value_override', ?, ?)""",
                (ov.slot_no, prev["current_value"], ov.new_value, prev["current_game_no"], changed_date, user["id"], now),
            )
            conn.execute(
                "UPDATE lottery_slots SET current_value=?, current_game_no=NULL, updated_at=?, updated_by=? WHERE slot_no=?",
                (ov.new_value, now, user["id"], ov.slot_no),
            )
            applied += 1
    if applied:
        bus.publish("lottery_slot_updated", {"applied_overrides": applied})
    return {"applied": applied}


@router.get("/slots/{slot_no}/history")
def slot_history(slot_no: int, _: dict = Depends(get_current_user)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM lottery_slot_history WHERE slot_no = ? ORDER BY created_at DESC LIMIT 50",
            (slot_no,),
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/activations")
def list_activations(
    business_date: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    _: dict = Depends(get_current_user),
) -> list[dict]:
    with get_db() as conn:
        if business_date:
            rows = conn.execute(
                """SELECT a.*, g.name AS game_name, g.value AS game_value, g.pack_size
                   FROM lottery_pack_activations a
                   LEFT JOIN lottery_games g ON g.game_no = a.game_no
                   WHERE a.activated_date = ?
                   ORDER BY a.id DESC""",
                (business_date,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT a.*, g.name AS game_name, g.value AS game_value, g.pack_size
                   FROM lottery_pack_activations a
                   LEFT JOIN lottery_games g ON g.game_no = a.game_no
                   ORDER BY a.activated_date DESC, a.id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


@router.get("/inventory/latest")
def latest_inventory(_: dict = Depends(get_current_user)) -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM lottery_inventory_snapshots ORDER BY created_at DESC LIMIT 1").fetchone()
    if not row:
        return {"snapshot": None}
    d = dict(row)
    d["items"] = json.loads(d.pop("items_json") or "[]")
    d["pp_summary"] = json.loads(d.pop("pp_summary_json") or "{}")
    d["checksum_ok"] = bool(d["checksum_ok"])
    d["out_of_stock"] = [i for i in d["items"] if int(i.get("act") or 0) == 0 and int(i.get("con") or 0) == 0]
    d["low_stock"] = [
        i for i in d["items"] if int(i.get("wk3_set") or 0) >= 2 and (int(i.get("con") or 0) + int(i.get("ord") or 0)) <= 2
    ]
    return {"snapshot": d}


@router.get("/printable-sheet.pdf")
def printable_sheet(_: dict = Depends(get_current_user)) -> Response:
    pdf_bytes = generate_printable_lottery_sheet_pdf()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="mr4_daily_lottery_sheet.pdf"'},
    )
