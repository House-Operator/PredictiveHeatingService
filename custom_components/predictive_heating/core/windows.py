"""Turns a stream of samples into learning windows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .models import Window


@dataclass(frozen=True)
class Sample:
    """One reading of the whole system.

    ``heating`` is the state of the units *at* ``ts``, i.e. what is applied to
    the interval that follows it.
    """

    ts: datetime
    t_zone: float | None
    t_out: float | None
    heating: tuple[float, ...]

    @property
    def valid(self) -> bool:
        return self.t_zone is not None and self.t_out is not None


@dataclass
class WindowBuilder:
    """Groups consecutive samples with the same heating pattern.

    A window is closed (and emitted if it is long enough) when the heating
    pattern changes, when it has grown to ``max_window_min``, or when there is
    a gap in the data.  Invalid samples discard the open window instead of
    being treated as zero.

    ``settle_min`` skips the start of every new pattern: a split AC needs a few
    minutes before its output reaches the room, and the unit state changes
    somewhere between two samples, so the first minutes say little about the
    steady behaviour.
    """

    min_window_min: float = 15.0
    max_window_min: float = 45.0
    max_gap_min: float = 20.0
    settle_min: float = 0.0
    _pattern: tuple[float, ...] | None = None
    _pattern_ts: datetime | None = None
    _start: Sample | None = None
    _last: Sample | None = None
    _t_out: list[float] = field(default_factory=list[float])

    def reset(self) -> None:
        self._pattern = None
        self._pattern_ts = None
        self._start = None
        self._last = None
        self._t_out = []

    def add(self, sample: Sample) -> list[Window]:
        """Feed one sample, return the windows that were completed."""
        if not sample.valid:
            self.reset()
            return []

        if self._last is not None:
            gap = (sample.ts - self._last.ts).total_seconds() / 60.0
            if gap > self.max_gap_min or gap <= 0:
                self.reset()

        out: list[Window] = []
        if self._pattern is None or sample.heating != self._pattern:
            window = self._close(sample) if self._start is not None else None
            if window:
                out.append(window)
            self._pattern = sample.heating
            self._pattern_ts = sample.ts
            self._start = None
            self._t_out = []
            self._last = sample
            self._maybe_open(sample)
            return out

        self._last = sample
        if self._start is None:
            self._maybe_open(sample)
            return out

        self._t_out.append(sample.t_out)  # type: ignore[arg-type]
        elapsed = (sample.ts - self._start.ts).total_seconds() / 60.0
        if elapsed >= self.max_window_min:
            window = self._close(sample)
            if window:
                out.append(window)
            self._start = sample
            self._t_out = [sample.t_out]  # type: ignore[list-item]
        return out

    def _maybe_open(self, sample: Sample) -> None:
        assert self._pattern_ts is not None
        if (sample.ts - self._pattern_ts).total_seconds() / 60.0 >= self.settle_min:
            self._start = sample
            self._t_out = [sample.t_out]  # type: ignore[list-item]

    def _close(self, end: Sample) -> Window | None:
        start = self._start
        assert start is not None
        dt = (end.ts - start.ts).total_seconds() / 60.0
        if dt < self.min_window_min:
            return None
        t_out = sum(self._t_out) / len(self._t_out)
        return Window(
            dt_min=dt,
            t_start=start.t_zone,  # type: ignore[arg-type]
            t_end=end.t_zone,  # type: ignore[arg-type]
            t_out=t_out,
            heating=start.heating,
        )

    @property
    def open_minutes(self) -> float:
        if self._start is None or self._last is None:
            return 0.0
        return (self._last.ts - self._start.ts).total_seconds() / 60.0
