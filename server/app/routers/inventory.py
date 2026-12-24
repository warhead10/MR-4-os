from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.auth import get_current_user
from app.db import get_db, utc_now_iso
from app.events import bus

router = APIRouter(prefix="/api/inventory", tags=["inventory"])


class VendorIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=40)
    order_cadence_days: int | None = Field(default=None, ge=1)
    lead_time_days: int = Field(default=1, ge=0)
    contact_info: str | None = None


@router.get("/vendors")
def list_vendors(_: dict = Depends(get_current_user)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM vendors WHERE active = 1 ORDER BY category ASC, name ASC").fetchall()
    return [dict(r) for r in rows]


@router.post("/vendors", status_code=status.HTTP_201_CREATED)
def create_vendor(body: VendorIn, _: dict = Depends(get_current_user)) -> dict:
    now = utc_now_iso()
    try:
        with get_db() as conn:
            cur = conn.execute(
                """INSERT INTO vendors(name, category, order_cadence_days, lead_time_days, contact_info, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (body.name.strip(), body.category.strip(), body.order_cadence_days, body.lead_time_days, body.contact_info, now),
            )
            row = conn.execute("SELECT * FROM vendors WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not create vendor: {exc}") from exc
    bus.publish("vendor_updated", {"id": row["id"], "name": row["name"]})
    return dict(row)


@router.get("/products")
def list_products(category: str | None = None, _: dict = Depends(get_current_user)) -> list[dict]:
    with get_db() as conn:
        if category:
            rows = conn.execute(
                "SELECT * FROM products WHERE active = 1 AND category = ? ORDER BY name ASC",
                (category,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM products WHERE active = 1 ORDER BY category ASC, name ASC").fetchall()
    return [dict(r) for r in rows]
