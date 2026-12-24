from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import settings


def store_now() -> datetime:
    return datetime.now(ZoneInfo(settings.timezone))


def current_business_date(dt: datetime | None = None) -> str:
    """Return YYYY-MM-DD in store timezone. Times before cutoff hour belong to prior day.

    Fixes the 12:02 AM gas/POS closeout rollover and the UTC TODAY bug from v9 App.js.
    """
    tz = ZoneInfo(settings.timezone)
    local_dt = (dt or datetime.now(tz)).astimezone(tz)
    if local_dt.hour < settings.business_day_cutoff_hour:
        local_dt = local_dt - timedelta(days=1)
    return local_dt.strftime("%Y-%m-%d")
