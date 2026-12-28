from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.config import settings

SCHEMA_VERSION = "1"

# Default recurring vendors named by owner (Features 2 & 3)
SEED_VENDORS = [
    ("Andrews", "beer", 7, 1),
    ("Ben E. Keith", "beer", 7, 1),
    ("Dr Pepper", "drinks", 7, 1),
    ("Pepsi", "drinks", 7, 1),
    ("Coca-Cola", "drinks", 7, 1),
    ("Everfresh", "drinks", 14, 1),
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(settings.resolved_db_path),
        timeout=30.0,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    settings.ensure_dirs()
    schema_path = Path(__file__).parent / "schema.sql"
    schema_sql = schema_path.read_text(encoding="utf-8")

    now = utc_now_iso()
    with get_db() as conn:
        conn.executescript(schema_sql)
        # Idempotent migration for existing installs (preserves all users & data!)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "token_version" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1")
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('version', ?)",
            (SCHEMA_VERSION,),
        )
        # Seed slots 1-80 so the registry always exists
        conn.executemany(
            "INSERT OR IGNORE INTO lottery_slots(slot_no, current_value, updated_at) VALUES (?, 0, ?)",
            [(n, now) for n in range(1, 81)],
        )
        # Seed known beer & drink vendors
        conn.executemany(
            "INSERT OR IGNORE INTO vendors(name, category, order_cadence_days, lead_time_days, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [(name, cat, cadence, lead, now) for (name, cat, cadence, lead) in SEED_VENDORS],
        )
