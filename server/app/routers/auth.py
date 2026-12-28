from __future__ import annotations

import hmac
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.auth import (
    check_login_rate_limit,
    clear_login_failures,
    clear_session_cookie,
    create_token,
    get_current_user,
    hash_pin,
    record_login_failure,
    require_owner,
    set_session_cookie,
    verify_pin,
)
from app.config import settings
from app.db import get_db, utc_now_iso

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SetupOwnerIn(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=6, max_length=72)
    setup_token: str | None = None
    remember: bool = True


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=72)
    remember: bool = True


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=72)
    new_password: str = Field(min_length=6, max_length=72)


class CreateUserIn(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    role: Literal["owner", "staff"] = "staff"
    password: str = Field(min_length=6, max_length=72)


class ResetPasswordIn(BaseModel):
    new_password: str = Field(min_length=6, max_length=72)


class UpdateUserIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    role: Literal["owner", "staff"] | None = None
    active: bool | None = None


@router.get("/status")
def auth_status() -> dict[str, object]:
    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    return {
        "initialized": count > 0,
        "requires_setup_token": bool(settings.setup_token) and count == 0,
    }


@router.post("/setup-owner", status_code=status.HTTP_201_CREATED)
def setup_owner(body: SetupOwnerIn, request: Request, response: Response) -> dict[str, object]:
    """One-time bootstrap endpoint to create the first Owner account."""
    if settings.setup_token:
        supplied = (body.setup_token or "").strip()
        if not hmac.compare_digest(supplied, settings.setup_token):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid setup token")

    uname = body.username.strip()
    now = utc_now_iso()
    with get_db() as conn:
        existing = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if existing > 0:
            raise HTTPException(status_code=400, detail="System already initialized. Please sign in.")
        cur = conn.execute(
            "INSERT INTO users(username, name, role, pin_hash, active, created_at, updated_at) "
            "VALUES (?, ?, 'owner', ?, 1, ?, ?)",
            (uname, body.name.strip(), hash_pin(body.password), now, now),
        )
        user_id = int(cur.lastrowid)

    token, ttl = create_token(user_id, uname, "owner", remember=body.remember, token_version=1)
    set_session_cookie(response, request, token, ttl)
    return {
        "token": token,
        "user": {"id": user_id, "username": uname, "name": body.name.strip(), "role": "owner"},
    }


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict[str, object]:
    uname = body.username.strip()
    check_login_rate_limit(request, uname)

    with get_db() as conn:
        row = conn.execute(
            "SELECT id, username, name, role, pin_hash, active, token_version FROM users WHERE username = ?",
            (uname,),
        ).fetchone()

    if not row or not row["active"] or not verify_pin(body.password, row["pin_hash"]):
        remaining = record_login_failure(request, uname)
        detail = (
            f"Incorrect username or password ({remaining} attempt(s) left before 5-min lock)."
            if remaining > 0
            else "Account temporarily locked for 5 minutes due to too many failed attempts."
        )
        code = status.HTTP_429_TOO_MANY_REQUESTS if remaining == 0 else status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=code, detail=detail)

    clear_login_failures(request, uname)
    token, ttl = create_token(
        int(row["id"]), row["username"], row["role"],
        remember=body.remember, token_version=int(row["token_version"]),
    )
    set_session_cookie(response, request, token, ttl)
    return {
        "token": token,
        "user": {"id": int(row["id"]), "username": row["username"], "name": row["name"], "role": row["role"]},
    }


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/me")
def me(user: dict = Depends(get_current_user)) -> dict:
    return user


@router.post("/change-password")
def change_password(
    body: ChangePasswordIn,
    request: Request,
    response: Response,
    user: dict = Depends(get_current_user),
) -> dict[str, object]:
    with get_db() as conn:
        row = conn.execute("SELECT pin_hash, token_version FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not row or not verify_pin(body.current_password, row["pin_hash"]):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
        new_tv = int(row["token_version"]) + 1
        conn.execute(
            "UPDATE users SET pin_hash = ?, token_version = ?, updated_at = ? WHERE id = ?",
            (hash_pin(body.new_password), new_tv, utc_now_iso(), user["id"]),
        )
    # Reissue fresh cookie for THIS device while invalidating all old tokens/other devices
    new_token, ttl = create_token(user["id"], user["username"], user["role"], remember=True, token_version=new_tv)
    set_session_cookie(response, request, new_token, ttl)
    return {"ok": True, "token": new_token}


@router.get("/users")
def list_users(_: dict = Depends(require_owner)) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, username, name, role, active, created_at, updated_at FROM users ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(body: CreateUserIn, _: dict = Depends(require_owner)) -> dict:
    now = utc_now_iso()
    uname = body.username.strip()
    try:
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO users(username, name, role, pin_hash, active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (uname, body.name.strip(), body.role, hash_pin(body.password), now, now),
            )
            user_id = int(cur.lastrowid)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Username already exists or invalid: {exc}") from exc
    return {"id": user_id, "username": uname, "name": body.name.strip(), "role": body.role, "active": 1}


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UpdateUserIn, owner: dict = Depends(require_owner)) -> dict:
    if user_id == owner["id"] and body.active is False:
        raise HTTPException(status_code=400, detail="You cannot disable your own Owner account.")
    if user_id == owner["id"] and body.role == "staff":
        raise HTTPException(status_code=400, detail="You cannot demote your own Owner account.")
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="User not found")
        name = body.name.strip() if body.name is not None else row["name"]
        role = body.role if body.role is not None else row["role"]
        active = int(body.active) if body.active is not None else row["active"]
        bump_tv = 1 if (body.active is False or (body.role is not None and body.role != row["role"])) else 0
        conn.execute(
            "UPDATE users SET name=?, role=?, active=?, token_version=token_version+?, updated_at=? WHERE id=?",
            (name, role, active, bump_tv, utc_now_iso(), user_id),
        )
        updated = conn.execute(
            "SELECT id, username, name, role, active, created_at, updated_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(updated)


@router.post("/users/{user_id}/reset-password")
def reset_user_password(user_id: int, body: ResetPasswordIn, _: dict = Depends(require_owner)) -> dict[str, bool]:
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE users SET pin_hash=?, token_version=token_version+1, updated_at=? WHERE id=?",
            (hash_pin(body.new_password), utc_now_iso(), user_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="User not found")
    return {"ok": True}
