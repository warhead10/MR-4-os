from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict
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

# In-memory brute-force protection: key -> list of failed attempt timestamps + lockout_until
_failed_attempts: dict[str, list[float]] = defaultdict(list)
_locked_until: dict[str, float] = {}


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
    now = time.monotonic()
    until = _locked_until.get(key, 0.0)
    if until > now:
        retry_after = max(1, int(round(until - now)))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed attempts. Try again in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )


def record_login_failure(request: Request, username: str) -> int:
    key = _rate_key(request, username)
    now = time.monotonic()
    window_start = now - settings.auth_lockout_seconds
    attempts = [t for t in _failed_attempts[key] if t >= window_start]
    attempts.append(now)
    _failed_attempts[key] = attempts
    if len(attempts) >= settings.auth_max_attempts:
        _locked_until[key] = now + settings.auth_lockout_seconds
        _failed_attempts[key].clear()
        return 0
    return settings.auth_max_attempts - len(attempts)


def clear_login_failures(request: Request, username: str) -> None:
    key = _rate_key(request, username)
    _failed_attempts.pop(key, None)
    _locked_until.pop(key, None)


def reset_rate_limiter() -> None:
    """Helper for tests."""
    _failed_attempts.clear()
    _locked_until.clear()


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
