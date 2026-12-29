"""Audit trail & offline-retry idempotency helpers."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.db import utc_now_iso


def log_audit(
    conn: sqlite3.Connection,
    *,
    user: dict[str, Any] | None,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO audit_log
           (user_id, username, action, entity_type, entity_id, before_json, after_json, reason, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            user["id"] if user else None,
            user.get("username") if user else None,
            action,
            entity_type,
            str(entity_id) if entity_id is not None else None,
            json.dumps(before, default=str) if before is not None else None,
            json.dumps(after, default=str) if after is not None else None,
            reason,
            utc_now_iso(),
        ),
    )


def get_idempotent_response(
    conn: sqlite3.Connection,
    idem_key: str | None,
    scope: str,
) -> tuple[int, dict[str, Any]] | None:
    key = (idem_key or "").strip()
    if not key:
        return None
    row = conn.execute(
        "SELECT status_code, response_json FROM idempotency_keys WHERE idem_key = ? AND scope = ?",
        (key[:128], scope),
    ).fetchone()
    if not row:
        return None
    return int(row["status_code"]), json.loads(row["response_json"])


def store_idempotent_response(
    conn: sqlite3.Connection,
    idem_key: str | None,
    scope: str,
    user_id: int | None,
    status_code: int,
    payload: dict[str, Any],
) -> None:
    key = (idem_key or "").strip()
    if not key:
        return
    conn.execute(
        """INSERT OR IGNORE INTO idempotency_keys
           (idem_key, scope, user_id, status_code, response_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (key[:128], scope, user_id, status_code, json.dumps(payload, default=str), utc_now_iso()),
    )
