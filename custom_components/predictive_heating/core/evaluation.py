"""Continuous quality tracking of the models and of every morning."""

from __future__ import annotations

from collections import deque
from typing import Any, cast


class ErrorTracker:
    """Rolling out-of-sample error of one model.

    Every finished window is first *predicted* by the model (from the
    temperature at its start) and only then learned from, so these errors are
    honest: they show how well the model forecast something it had not seen.
    """

    def __init__(self, size: int = 200) -> None:
        self.errors: deque[float] = deque(maxlen=size)

    def add(self, predicted_minus_actual: float) -> None:
        self.errors.append(predicted_minus_actual)

    @property
    def count(self) -> int:
        return len(self.errors)

    @property
    def mae(self) -> float | None:
        if not self.errors:
            return None
        return sum(abs(e) for e in self.errors) / len(self.errors)

    @property
    def bias(self) -> float | None:
        if not self.errors:
            return None
        return sum(self.errors) / len(self.errors)

    def to_list(self) -> list[float]:
        return list(self.errors)

    @classmethod
    def from_list(cls, values: list[float], size: int = 200) -> ErrorTracker:
        tracker = cls(size)
        for v in values[-size:]:
            tracker.errors.append(float(v))
        return tracker


class OutcomeLog:
    """What happened on each heated morning (last ``size`` runs)."""

    def __init__(self, size: int = 60) -> None:
        self.items: deque[dict[str, Any]] = deque(maxlen=size)

    def add(self, item: dict[str, Any]) -> None:
        self.items.append(item)

    def to_list(self) -> list[dict[str, Any]]:
        return list(self.items)

    @classmethod
    def from_list(cls, values: list[Any], size: int = 60) -> OutcomeLog:
        log = cls(size)
        for v in values[-size:]:
            if isinstance(v, dict):
                log.items.append(cast("dict[str, Any]", v))
        return log

    @property
    def last(self) -> dict[str, Any] | None:
        return self.items[-1] if self.items else None
