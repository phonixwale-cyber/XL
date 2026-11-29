from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo


def utcnow() -> datetime:
    return datetime.now(UTC)


def fmt_dt(dt: datetime | None, tz: ZoneInfo, *, with_tz: bool = False) -> str:
    if dt is None:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    local = dt.astimezone(tz)
    text = local.strftime("%d %b %Y %H:%M")
    return f"{text} {local.tzname()}" if with_tz else text


def fmt_age(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return f"{max(seconds, 0)}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 48:
        return f"{hours}h {minutes % 60}m"
    return f"{hours // 24}d {hours % 24}h"


def local_day_bounds(tz: ZoneInfo, day_offset: int = 0, now: datetime | None = None) -> tuple[datetime, datetime]:
    """UTC start/end of a local calendar day (0 = today, -1 = yesterday)."""
    now = now or utcnow()
    local = now.astimezone(tz)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=day_offset)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)
