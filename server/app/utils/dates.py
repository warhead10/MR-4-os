from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import settings

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def store_now() -> datetime:
    return datetime.now(ZoneInfo(settings.timezone))


def current_business_date(dt: datetime | None = None) -> str:
    """Return YYYY-MM-DD in store timezone. Times before cutoff hour belong to prior day."""
    tz = ZoneInfo(settings.timezone)
    local_dt = (dt or datetime.now(tz)).astimezone(tz)
    if local_dt.hour < settings.business_day_cutoff_hour:
        local_dt = local_dt - timedelta(days=1)
    return local_dt.strftime("%Y-%m-%d")


def validate_business_date(raw: str) -> str:
    """Strictly validate YYYY-MM-DD calendar dates (blocks 'banana', '../', '2026-13-99')."""
    s = (raw or "").strip()
    if not _DATE_RE.match(s):
        raise ValueError(f"Invalid business_date '{raw}'. Expected YYYY-MM-DD.")
    try:
        parsed = datetime.strptime(s, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date '{raw}'. Expected YYYY-MM-DD.") from exc
    return parsed.strftime("%Y-%m-%d")
