"""Deadline calculation in local time (DST safe)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, time, timedelta, tzinfo
from typing import Any, cast

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_days(value: object) -> list[str]:
    """Day keys ("mon".."sun", in week order) from a list or a comma/space separated text.

    Full names and the three-letter short forms are both accepted in any case
    ("Monday", "mon", "MON"). Anything else raises ValueError naming the bad entry.
    """
    if isinstance(value, str):
        items = [x for x in value.replace(",", " ").replace(";", " ").split() if x]
    elif isinstance(value, (list, tuple, set)):
        items = [str(x).strip() for x in cast("Iterable[Any]", value) if str(x).strip()]
    else:
        raise ValueError(f"expected a list of days, got {value!r}")
    found: set[str] = set()
    for item in items:
        word = item.lower().rstrip(".")
        if word in DAY_KEYS:
            found.add(word)
        elif word in _DAY_NAMES:
            found.add(DAY_KEYS[_DAY_NAMES.index(word)])
        else:
            raise ValueError(f"{item!r} is not a day (use Monday or Mon, Tuesday or Tue, ...)")
    return [d for d in DAY_KEYS if d in found]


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
    for offset in range(9):
        day = local_now.date() + timedelta(days=offset)
        if day.weekday() not in allowed:
            continue
        candidate = datetime.combine(day, at, tzinfo=tz)
        if candidate >= local_now - timedelta(minutes=grace_min):
            return candidate
    return None
