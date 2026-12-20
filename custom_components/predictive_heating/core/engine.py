"""The brain: models, learning windows, evaluation and planning in one place.

Pure Python, no Home Assistant imports, so everything here is unit-testable
and the same code can be driven from recorded history or from live updates.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, cast

from .evaluation import ErrorTracker, OutcomeLog
from .mixed import MixedModel
from .models import DEFAULT_MODEL, MODEL_REGISTRY, ThermalModel, Window, build_models
from .predictor import Plan
from .predictor import plan as make_plan
from .windows import Sample, WindowBuilder

_LOGGER = logging.getLogger(__name__)

AUTO = "auto"  # pick the model with the lowest rolling error
MIN_ERRORS_FOR_AUTO = 10
SETTLE_MIN = 4.0  # ignore the first minutes after a unit switches (compressor ramp-up)


class Engine:
    def __init__(self, n_units: int, selected: str = AUTO) -> None:
        self.n_units = n_units
        self.models: dict[str, ThermalModel] = build_models(n_units)
        self.errors: dict[str, ErrorTracker] = {k: ErrorTracker() for k in self.models}
        self.outcomes = OutcomeLog()
        self.builder = WindowBuilder(settle_min=SETTLE_MIN)
        self.selected = selected if selected == AUTO or selected in self.models else AUTO
        self.windows_seen = 0
        self.last_window: Window | None = None

    # -- registration of extra models (e.g. optional scikit-learn ones) -------
    def add_model(self, model: ThermalModel) -> None:
        if model.key not in self.models:
            self.models[model.key] = model
            self.errors[model.key] = ErrorTracker()

    # -- model choice -------------------------------------------------------------
    def best_key(self) -> str | None:
        """Model with the lowest rolling error, if any has enough evaluations."""
        scored = [
            (t.mae, k)
            for k, t in self.errors.items()
            if t.count >= MIN_ERRORS_FOR_AUTO and t.mae is not None
        ]
        return min(scored)[1] if scored else None

    @property
    def active_key(self) -> str:
        if self.selected != AUTO and self.selected in self.models:
            return self.selected
        return self.best_key() or DEFAULT_MODEL

    @property
    def active(self) -> ThermalModel:
        return self.models.get(self.active_key) or self.models[DEFAULT_MODEL]

    def resolve(self, key: str | None) -> str:
        """Turn "default"/"auto"/None/unknown into a real model key."""
        if key in self.models:
            return key  # type: ignore[return-value]
        if key == AUTO:
            return self.best_key() or DEFAULT_MODEL
        return self.active_key

    def mixed(self, unit_keys: list[str | None], active: list[int]) -> MixedModel:
        """Zone model whose units may each use their own model."""
        return MixedModel(
            self.active,
            [self.models[self.resolve(k)] for k in unit_keys],
            active,
        )

    def select(self, key: str) -> None:
        if key == AUTO or key in self.models:
            self.selected = key

    # -- learning -------------------------------------------------------------------
    def ingest(self, sample: Sample) -> list[Window]:
        windows = self.builder.add(sample)
        for window in windows:
            self._learn(window)
        return windows

    def _learn(self, window: Window) -> None:
        for key, model in self.models.items():
            try:
                predicted = model.predict_end(
                    window.t_start, window.t_out, window.heating, window.dt_min
                )
                self.errors[key].add(predicted - window.t_end)
                model.observe(window)
            except Exception:  # noqa: BLE001 - one broken model must not stop the others
                _LOGGER.debug("Model %s failed on a window", key, exc_info=True)
        self.windows_seen += 1
        self.last_window = window

    def ingest_many(self, samples: list[Sample]) -> int:
        """Replay history; returns the number of windows learned."""
        before = self.windows_seen
        for s in samples:
            self.ingest(s)
        self.builder.reset()  # history must not bleed into the live stream
        return self.windows_seen - before

    # -- planning ---------------------------------------------------------------------
    def plan(
        self,
        available: list[int],
        t_zone: float,
        t_out: float,
        target: float,
        minutes_to_deadline: float,
        margin_min: float,
        unit_keys: list[str | None] | None = None,
        floor: float | None = None,
    ) -> Plan:
        model: ThermalModel = self.active
        if unit_keys is not None:
            model = self.mixed(unit_keys, available)
        return make_plan(
            model,
            self.n_units,
            available,
            t_zone,
            t_out,
            target,
            minutes_to_deadline,
            margin_min,
            floor,
        )

    # -- reporting ----------------------------------------------------------------------
    def comparison(self) -> dict[str, dict[str, Any]]:
        return {
            key: {
                "label": model.label,
                "observations": model.n_obs,
                "evaluated": self.errors[key].count,
                "mae": _round(self.errors[key].mae, 4),
                "bias": _round(self.errors[key].bias, 4),
                "params": model.params(),
            }
            for key, model in self.models.items()
        }

    # -- persistence ----------------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "n_units": self.n_units,
            "selected": self.selected,
            "windows_seen": self.windows_seen,
            "models": {k: m.to_dict() for k, m in self.models.items()},
            "errors": {k: t.to_list() for k, t in self.errors.items()},
            "outcomes": self.outcomes.to_list(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, n_units: int, selected: str = AUTO) -> Engine:
        engine = cls(n_units, selected)
        if not isinstance(data, dict) or data.get("n_units") != n_units:
            return engine
        try:
            engine.windows_seen = int(data.get("windows_seen", 0))
            model_states: dict[str, Any] = data.get("models") or {}
            for key, state in model_states.items():
                if key in engine.models and isinstance(state, dict):
                    engine.models[key].load_dict(cast("dict[str, Any]", state))
            error_lists: dict[str, Any] = data.get("errors") or {}
            for key, values in error_lists.items():
                if key in engine.errors and isinstance(values, list):
                    engine.errors[key] = ErrorTracker.from_list(cast("list[Any]", values))
            outcomes: list[Any] = data.get("outcomes") or []
            engine.outcomes = OutcomeLog.from_list(outcomes)
        except (TypeError, ValueError, AttributeError):
            return cls(n_units, selected)
        return engine


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


__all__ = ["AUTO", "MODEL_REGISTRY", "Engine", "datetime"]
