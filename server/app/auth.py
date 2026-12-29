from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.db import get_db

COOKIE_NAME = "mr4_session"
_PBKDF2_ITERS = 240_000
_bearer = HTTPBearer(auto_error=False)


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, _PBKDF2_ITERS)
    return f"pbkdf2_sha256${_PBKDF2_ITERS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        algo, iters_s, salt_b64, dk_b64 = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        actual = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, int(iters_s))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _rate_key(request: Request, username: str) -> str:
    # Do NOT trust spoofable X-Forwarded-For header; let uvicorn --proxy-headers handle trusted proxies.
    ip = request.client.host if request.client else "unknown"
    return f"{ip}::{username.strip().lower()}"


def check_login_rate_limit(request: Request, username: str) -> None:
    key = _rate_key(request, username)
    now = time.time()
    with get_db() as conn:
        row = conn.execute("SELECT locked_until FROM login_attempts WHERE rate_key = ?", (key,)).fetchone()
    if row and float(row["locked_until"]) > now:
        retry_after = max(1, int(round(float(row["locked_until"]) - now)))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed attempts. Try again in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )


def record_login_failure(request: Request, username: str) -> int:
    key = _rate_key(request, username)
    now = time.time()
    with get_db() as conn:
        row = conn.execute(
            "SELECT attempts, window_start FROM login_attempts WHERE rate_key = ?",
            (key,),
        ).fetchone()
        if row and (now - float(row["window_start"])) <= settings.auth_lockout_seconds:
            attempts = int(row["attempts"]) + 1
            win_start = float(row["window_start"])
        else:
            attempts = 1
            win_start = now

        if attempts >= settings.auth_max_attempts:
            locked_until = now + settings.auth_lockout_seconds
            conn.execute(
                """INSERT INTO login_attempts(rate_key, attempts, window_start, locked_until)
                   VALUES (?, 0, ?, ?)
                   ON CONFLICT(rate_key) DO UPDATE SET attempts=0, window_start=excluded.window_start, locked_until=excluded.locked_until""",
                (key, now, locked_until),
            )
            return 0

        conn.execute(
            """INSERT INTO login_attempts(rate_key, attempts, window_start, locked_until)
               VALUES (?, ?, ?, 0)
               ON CONFLICT(rate_key) DO UPDATE SET attempts=excluded.attempts, window_start=excluded.window_start, locked_until=0""",
            (key, attempts, win_start),
        )
        return settings.auth_max_attempts - attempts


def clear_login_failures(request: Request, username: str) -> None:
    key = _rate_key(request, username)
    with get_db() as conn:
        conn.execute("DELETE FROM login_attempts WHERE rate_key = ?", (key,))


def reset_rate_limiter() -> None:
    """Helper for tests."""
    with get_db() as conn:
        conn.execute("DELETE FROM login_attempts")


def create_token(
    user_id: int,
    username: str,
    role: str,
    *,
    remember: bool = False,
    token_version: int = 1,
) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    ttl_seconds = (
        settings.jwt_remember_days * 86400 if remember else settings.jwt_expire_hours * 3600
    )
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "tv": int(token_version),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256"), ttl_seconds


def set_session_cookie(response: Response, request: Request, token: str, max_age: int) -> None:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
    is_https = settings.cookie_secure or proto == "https"
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=COOKIE_NAME, path="/")


def _decode_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        ) from exc


def extract_token(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = None,
) -> str | None:
    # Prefer Authorization header, then HttpOnly session cookie (no query-string JWT leaks!)
    if creds and creds.credentials:
        return creds.credentials
    cookie_tok = request.cookies.get(COOKIE_NAME)
    if cookie_tok:
        return cookie_tok
    return None


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict[str, Any]:
    token = extract_token(request, creds)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    payload = _decode_token(token)
    user_id = int(payload["sub"])

    with get_db() as conn:
        row = conn.execute(
            "SELECT id, username, name, role, active, token_version FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if not row or not row["active"]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User inactive or not found")
    # Reject tokens issued before password change / reset / disable
    if int(payload.get("tv", 1)) != int(row["token_version"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session invalidated — please sign in again")
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "name": row["name"],
        "role": row["role"],
        "active": int(row["active"]),
        "token_version": int(row["token_version"]),
    }


def require_owner(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if user["role"] != "owner":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner permission required")
    return user
