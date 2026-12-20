"""Shared-zone temperature estimation."""

from __future__ import annotations

from collections.abc import Sequence
from statistics import median
from typing import TypeIs

# physically sensible indoor range; anything else is a sensor fault
INDOOR_MIN = 5.0
INDOOR_MAX = 40.0
OUTDOOR_MIN = -40.0
OUTDOOR_MAX = 50.0

ZONE_METHODS = ("mean", "median", "first")


def valid_indoor(value: float | None) -> TypeIs[float]:
    return value is not None and INDOOR_MIN <= value <= INDOOR_MAX


def valid_outdoor(value: float | None) -> TypeIs[float]:
    return value is not None and OUTDOOR_MIN <= value <= OUTDOOR_MAX


def zone_temperature(
    readings: list[float | None],
    method: str = "mean",
    offsets: list[float] | None = None,
) -> tuple[float | None, int]:
    """Combine indoor sensors into one zone temperature.

    ``readings`` holds one value per configured sensor, ``None`` for an
    unavailable or non-numeric one.  Implausible values are dropped.  Returns
    the estimate and how many sensors contributed.  ``first`` uses the first
    valid sensor in configured order (useful when one sensor is known to be the
    most representative).
    """
    offsets = offsets or [0.0] * len(readings)
    valid = [
        r + offsets[i]
        for i, r in enumerate(readings)
        if valid_indoor(r)
    ]
    if not valid:
        return None, 0
    return combine(valid, method), len(valid)


def combine(values: Sequence[float], method: str = "mean") -> float:
    """One value from several valid readings: ``mean``, ``median`` or ``first`` (configured order)."""
    if method == "median":
        return float(median(values))
    if method == "first":
        return values[0]
    return sum(values) / len(values)


def outdoor_temperature(readings: list[float | None], method: str = "mean") -> tuple[float | None, int]:
    """Combine outdoor sources the same way as the indoor sensors."""
    valid = [r for r in readings if valid_outdoor(r)]
    if not valid:
        return None, 0
    return combine(valid, method), len(valid)
