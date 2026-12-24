from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.auth import create_token, get_current_user, hash_pin, require_owner, verify_pin
from app.db import get_db, utc_now_iso

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SetupOwnerIn(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    pin: str = Field(min_length=4, max_length=32)


class LoginIn(BaseModel):
    username: str
    pin: str


class CreateUserIn(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    role: Literal["owner", "staff"] = "staff"
    pin: str = Field(min_length=4, max_length=32)


@router.get("/status")
def auth_status() -> dict[str, object]:
    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    return {"initialized": count > 0, "user_count": count}


@router.post("/setup-owner", status_code=status.HTTP_201_CREATED)
def setup_owner(body: SetupOwnerIn) -> dict[str, object]:
    """One-time bootstrap endpoint to create the first Owner account."""
    now = utc_now_iso()
    with get_db() as conn:
        existing = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if existing > 0:
            raise HTTPException(status_code=400, detail="System already initialized. Please log in.")
        cur = conn.execute(
            "INSERT INTO users(username, name, role, pin_hash, active, created_at, updated_at) "
            "VALUES (?, ?, 'owner', ?, 1, ?, ?)",
            (body.username.strip(), body.name.strip(), hash_pin(body.pin), now, now),
        )
        user_id = int(cur.lastrowid)
    token = create_token(user_id, body.username.strip(), "owner")
    return {
        "token": token,
        "user": {"id": user_id, "username": body.username.strip(), "name": body.name.strip(), "role": "owner"},
    }


@router.post("/login")
def login(body: LoginIn) -> dict[str, object]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, username, name, role, pin_hash, active FROM users WHERE username = ?",
            (body.username.strip(),),
        ).fetchone()
    if not row or not row["active"] or not verify_pin(body.pin, row["pin_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or PIN")
    token = create_token(int(row["id"]), row["username"], row["role"])
    return {
        "token": token,
        "user": {"id": int(row["id"]), "username": row["username"], "name": row["name"], "role": row["role"]},
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)) -> dict:
    return user


@router.get("/users")
def list_users(_: dict = Depends(require_owner)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, username, name, role, active, created_at FROM users ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(body: CreateUserIn, _: dict = Depends(require_owner)) -> dict:
    now = utc_now_iso()
    try:
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO users(username, name, role, pin_hash, active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (body.username.strip(), body.name.strip(), body.role, hash_pin(body.pin), now, now),
            )
            user_id = int(cur.lastrowid)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not create user: {exc}") from exc
    return {"id": user_id, "username": body.username.strip(), "name": body.name.strip(), "role": body.role}
