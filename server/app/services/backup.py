from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import settings


def backup_database() -> Path:
    """Create a crash-safe online SQLite backup (safe while WAL server is running)."""
    settings.ensure_dirs()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = settings.resolved_backup_dir / f"mr4_mart_{stamp}.db"

    src_conn = sqlite3.connect(str(settings.resolved_db_path))
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    prune_old_backups()
    return dest


def prune_old_backups() -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.backup_keep_days)
    removed = 0
    for f in settings.resolved_backup_dir.glob("mr4_mart_*.db"):
        mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
        if mtime < cutoff:
            f.unlink(missing_ok=True)
            removed += 1
    return removed
