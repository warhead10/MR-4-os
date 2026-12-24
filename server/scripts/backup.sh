#!/usr/bin/env bash
# Nightly safe SQLite online backup (run via cron, e.g. 03:30 AM CT)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="$(dirname "$SCRIPT_DIR")"
cd "$SERVER_DIR"

"$SERVER_DIR/.venv/bin/python" - <<'PY'
from app.services.backup import backup_database
dest = backup_database()
print(f"Backup created: {dest}")
PY
