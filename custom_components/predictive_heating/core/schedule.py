"""Deadline calculation in local time (DST safe)."""

from __future__ import annotations

from datetime import datetime, time, timedelta, tzinfo


def deadline_on(day: datetime, at: time, tz: tzinfo) -> datetime:
    """The deadline of the local calendar day of ``day``."""
    local = day.astimezone(tz)
    return datetime.combine(local.date(), at, tzinfo=tz)


def next_deadline(
    now: datetime,
    at: time,
    weekdays: set[int],
    tz: tzinfo,
    grace_min: float = 0.0,
) -> datetime | None:
    """The next deadline that is still ahead (or within ``grace_min`` behind).

    ``weekdays`` holds Monday=0 .. Sunday=6; an empty set means every day.
    Built from local date and time with the zone attached, never by adding 24h,
    so days with a daylight-saving change still end at the right wall time.
    """
    allowed = weekdays or set(range(7))
    local_now = now.astimezone(tz)
    for offset in range(0, 9):
        day = local_now.date() + timedelta(days=offset)
        if day.weekday() not in allowed:
            continue
        candidate = datetime.combine(day, at, tzinfo=tz)
        if candidate >= local_now - timedelta(minutes=grace_min):
            return candidate
    return None
