"""Energy arithmetic and the estimated savings of a zone.

The consumption of a heating run is *measured* (the energy counters of the AC units).
The saving is not: it is the difference to a run that never happened, so it is always
an estimate and is labelled so.

The reference run ("fixed start") is what happens without the prediction: the ACs are
switched on a fixed number of minutes before the deadline, at the same power. Starting
at the predicted latest moment instead is what saves the difference.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# energy units that are converted to kWh
_TO_KWH = {"kwh": 1.0, "wh": 0.001, "mwh": 1000.0}
MIN_RUN_MINUTES = 1.0


def to_kwh(value: float, unit: object) -> float | None:
    """``value`` in kWh, or None when ``unit`` is not an energy unit."""
    factor = _TO_KWH.get(str(unit).strip().lower())
    return None if factor is None else value * factor


def energy_delta(previous: float | None, current: float | None) -> float:
    """Energy used between two readings of a cumulative counter, in the counter's unit.

    A counter that goes down was reset (a daily counter at midnight, a rebooted device),
    so the new reading is what was used since the reset. A missing reading adds nothing.
    """
    if current is None or not math.isfinite(current) or current < 0 or previous is None:
        return 0.0
    return current - previous if current >= previous else current


def reference_cost(kwh: float, minutes: float, lead_minutes: float, price: float) -> float:
    """What the same run would have cost when started ``lead_minutes`` before the deadline.

    The reference run uses the same average power as the real one, for the longer of the
    two durations (it can never be shorter than what was actually needed).
    """
    reference_minutes = max(lead_minutes, minutes)
    return kwh * reference_minutes / minutes * price


@dataclass
class Savings:
    """Running totals of the estimated savings of one zone."""

    saved: float = 0.0  # reference cost - actual cost, in the currency
    kwh: float = 0.0  # measured energy of the counted runs
    cost: float = 0.0  # measured cost of the counted runs
    reference: float = 0.0  # cost of the reference runs
    runs: int = 0

    def add(self, kwh: float, cost: float, reference: float) -> float:
        """Count one run and return its estimated saving."""
        saving = reference - cost
        self.saved += saving
        self.kwh += kwh
        self.cost += cost
        self.reference += reference
        self.runs += 1
        return saving

    def to_dict(self) -> dict[str, Any]:
        return {
            "saved": self.saved,
            "kwh": self.kwh,
            "cost": self.cost,
            "reference": self.reference,
            "runs": self.runs,
        }

    @classmethod
    def from_dict(cls, data: object) -> Savings:
        """Totals from the store; anything unreadable counts as zero."""
        savings = cls()
        if not isinstance(data, dict):
            return savings
        values: dict[str, Any] = {str(k): v for k, v in data.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]

        def number(key: str) -> float:
            try:
                value = float(values.get(key, 0.0))
            except (TypeError, ValueError):
                return 0.0
            return value if math.isfinite(value) else 0.0

        savings.saved, savings.kwh = number("saved"), number("kwh")
        savings.cost, savings.reference = number("cost"), number("reference")
        savings.runs = max(int(number("runs")), 0)
        return savings
