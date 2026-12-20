"""Rebuild samples from recorded history, so the models start with real data."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .heating import infer_heating
from .windows import Sample
from .zone import valid_outdoor, zone_temperature

# (timestamp, value); value None marks an unavailable/unknown period
Series = list[tuple[datetime, float | None]]


@dataclass
class ClimateRow:
    ts: datetime
    mode: str | None
    setpoint: float | None
    hvac_action: str | None = None


@dataclass
class UnitHistory:
    climate: list[ClimateRow] = field(default_factory=list[ClimateRow])
    temperature: Series = field(default_factory=Series)  # the unit's own room/return sensor


def _at(times: list[datetime], ts: datetime, max_age: timedelta) -> int | None:
    """Index of the last entry at or before ts, if it is not older than max_age."""
    i = bisect_right(times, ts) - 1
    if i < 0 or ts - times[i] > max_age:
        return None
    return i


def build_samples(
    start: datetime,
    end: datetime,
    step_min: float,
    zone_series: list[Series],
    out_series: Series,
    units: list[UnitHistory],
    method: str = "mean",
    heating_gap: float = 0.5,
    max_age_min: float = 720.0,
) -> list[Sample]:
    """Resample the recorded values on a regular grid (forward fill).

    The recorder stores *changes*, so a sensor that stays flat for hours has no
    rows: a value is carried forward until the next row (``max_age_min`` is only
    a safety net).  Unavailable periods are rows with value ``None`` and make
    the samples inside them invalid.
    """
    max_age = timedelta(minutes=max_age_min)
    zone_times = [[t for t, _ in s] for s in zone_series]
    out_times = [t for t, _ in out_series]
    clim_times = [[r.ts for r in u.climate] for u in units]
    temp_times = [[t for t, _ in u.temperature] for u in units]

    samples: list[Sample] = []
    ts = start
    step = timedelta(minutes=step_min)
    while ts <= end:
        readings: list[float | None] = []
        for series, times in zip(zone_series, zone_times):
            i = _at(times, ts, max_age)
            readings.append(series[i][1] if i is not None else None)
        t_zone, _ = zone_temperature(readings, method)

        i = _at(out_times, ts, max_age)
        t_out = out_series[i][1] if i is not None else None
        if t_out is not None and not valid_outdoor(t_out):
            t_out = None

        heating: list[float] = []
        usable = True
        for unit, ctimes, ttimes in zip(units, clim_times, temp_times):
            ci = _at(ctimes, ts, timedelta(days=3650))  # a setpoint stays valid until changed
            ti = _at(ttimes, ts, max_age)
            if ci is None:
                usable = False
                break
            row = unit.climate[ci]
            temp = unit.temperature[ti][1] if ti is not None else None
            h = infer_heating(row.mode, row.setpoint, temp, row.hvac_action, heating_gap)
            if h is None:
                usable = False
                break
            heating.append(1.0 if h else 0.0)
        if usable:
            samples.append(Sample(ts, t_zone, t_out, tuple(heating)))
        else:
            samples.append(Sample(ts, None, None, tuple(0.0 for _ in units)))
        ts += step
    return samples
