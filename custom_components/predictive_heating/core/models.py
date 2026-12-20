"""Thermal models.

Every model answers one question: *how fast does the zone temperature change
(degrees C per minute) for a given inside temperature, outside temperature and
set of heating units?*  Everything else (simulation, start-time search, error
tracking) is built on that single ``rate`` method, so a new model only has to
implement ``rate``, ``observe`` and (de)serialisation.

Models learn from :class:`Window` observations: a stretch of time in which the
set of heating units did not change.  Learning from windows of 15+ minutes
instead of single samples keeps the 0.25 degree sensor resolution from
dominating the data.

Adding a model: subclass :class:`ThermalModel`, give it a ``key`` and ``label``
and add it to :data:`MODEL_REGISTRY`.  It is then selectable in Home Assistant
and compared with the others automatically.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from .linalg import nnls_normal

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Window:
    """A stretch of time with a constant set of heating units."""

    dt_min: float
    t_start: float
    t_end: float
    t_out: float
    heating: tuple[float, ...]

    @property
    def rate(self) -> float:
        """Observed temperature change in degrees C per minute."""
        return (self.t_end - self.t_start) / self.dt_min

    @property
    def t_mid(self) -> float:
        return (self.t_start + self.t_end) / 2.0


class ThermalModel(ABC):
    """Base class of all models."""

    key: str = ""
    label: str = ""
    description: str = ""
    min_observations: int = 8
    # True when the model has a separate heating coefficient per unit
    per_unit: bool = False

    def __init__(self, n_units: int) -> None:
        self.n_units = n_units
        self.n_obs = 0

    # -- the model --------------------------------------------------------
    @abstractmethod
    def rate(self, t_in: float, t_out: float, heating: tuple[float, ...]) -> float:
        """Temperature change in degrees C per minute."""

    @abstractmethod
    def observe(self, window: Window) -> None:
        """Learn from one finished window."""

    @abstractmethod
    def params(self) -> dict[str, Any]:
        """Human readable parameters (for sensors and diagnostics)."""

    @abstractmethod
    def _state(self) -> dict[str, Any]:
        """Serialisable learned state."""

    @abstractmethod
    def _load(self, state: dict[str, Any]) -> None:
        """Restore learned state."""

    # -- common behaviour ---------------------------------------------------
    @property
    def ready(self) -> bool:
        """True once the model has seen enough data to be trusted."""
        return self.n_obs >= self.min_observations

    def predict_end(
        self,
        t_start: float,
        t_out: float,
        heating: tuple[float, ...],
        minutes: float,
        step: float = 1.0,
    ) -> float:
        """Temperature after ``minutes`` with a constant set of heating units."""
        t = t_start
        left = minutes
        while left > 1e-9:
            dt = min(step, left)
            t += self.rate(t, t_out, heating) * dt
            left -= dt
        return t

    def reset(self) -> None:
        """Forget everything learned."""
        self.__init__(self.n_units)  # type: ignore[misc]

    def to_dict(self) -> dict[str, Any]:
        return {"n_obs": self.n_obs, "n_units": self.n_units, "state": self._state()}

    def load_dict(self, data: dict[str, Any]) -> None:
        if data.get("n_units") != self.n_units:
            return  # the unit layout changed: start fresh
        self.n_obs = int(data.get("n_obs", 0))
        self._load(data.get("state", {}))


class _WeightedRC(ThermalModel):
    """Weighted ridge regression of ``dT/dt = sum(q_i f_i) - k (T - T_out)``.

    ``f_i`` come from :meth:`_features` (one per heating input).  The solution
    is constrained to non-negative values (a heater cannot cool, the house
    cannot gain heat from a colder outside) and pulled towards a prior, so a
    model with little data still behaves sensibly.  Old data fades with a
    forgetting factor, so the fit follows the weather and the season.
    """

    forget = 0.97  # per window
    ridge = 2.0  # pull towards the prior, in window-weights: decisive with a few windows, negligible with hundreds

    def __init__(self, n_units: int) -> None:
        super().__init__(n_units)
        self.dim = self._n_inputs() + 1
        self.prior = self._prior()
        self.a = [[0.0] * self.dim for _ in range(self.dim)]
        self.b = [0.0] * self.dim
        self.theta = list(self.prior)
        self.combos: dict[str, int] = {}

    # to be provided by the concrete models
    @abstractmethod
    def _n_inputs(self) -> int:
        """Number of heating inputs of the model."""

    @abstractmethod
    def _features(self, heating: tuple[float, ...]) -> list[float]:
        """The model features for one heating pattern."""

    @abstractmethod
    def _prior(self) -> list[float]:
        """The starting parameters before anything was learned."""

    def _row(self, t_in: float, t_out: float, heating: tuple[float, ...]) -> list[float]:
        return [*self._features(heating), -(t_in - t_out)]

    def rate(self, t_in: float, t_out: float, heating: tuple[float, ...]) -> float:
        row = self._row(t_in, t_out, heating)
        return sum(c * x for c, x in zip(self.theta, row))

    def observe(self, window: Window) -> None:
        row = self._row(window.t_mid, window.t_out, window.heating)
        # longer windows are more reliable; cap so one long window cannot dominate
        w = min(window.dt_min / 15.0, 3.0)
        y = window.rate
        for i in range(self.dim):
            self.b[i] = self.forget * self.b[i] + w * row[i] * y
            for j in range(self.dim):
                self.a[i][j] = self.forget * self.a[i][j] + w * row[i] * row[j]
        mask = "".join("1" if h > 0.5 else "0" for h in window.heating)
        self.combos[mask] = self.combos.get(mask, 0) + 1
        self.n_obs += 1
        self._fit()

    def _fit(self) -> None:
        a = [row[:] for row in self.a]
        b = self.b[:]
        for i in range(self.dim):
            a[i][i] += self.ridge * self._scale(i)
            b[i] += self.ridge * self._scale(i) * self.prior[i]
        self.theta = nnls_normal(a, b)

    def _scale(self, i: int) -> float:
        """Ridge scaling per coefficient: the loss feature spans ~10-20 degrees."""
        return 1.0 if i < self.dim - 1 else 20.0

    def _state(self) -> dict[str, Any]:
        return {"a": self.a, "b": self.b, "theta": self.theta, "combos": self.combos}

    def _load(self, state: dict[str, Any]) -> None:
        try:
            a = state["a"]
            b = state["b"]
            if len(b) == self.dim and all(len(r) == self.dim for r in a):
                self.a, self.b = [list(map(float, r)) for r in a], list(map(float, b))
                self.combos = dict(state.get("combos", {}))
                self._fit()
        except (KeyError, TypeError, ValueError):
            _LOGGER.debug("Ignoring unusable stored state of the %s model", self.key)


class PerUnitRC(_WeightedRC):
    """One heating coefficient per unit plus a common heat-loss coefficient.

    ``dT/dt = q_1 u_1 + ... + q_n u_n - k (T - T_out)``

    This is the model of the architecture document.  Individual coefficients
    only become identifiable once windows with different unit combinations have
    been seen (``combos`` counts them, see ``params``).
    """

    key = "per_unit_rc"
    label = "Per unit RC"
    description = "Each AC has its own heating power; balanced adaptation (recommended)."
    per_unit = True

    def _n_inputs(self) -> int:
        return self.n_units

    def _features(self, heating: tuple[float, ...]) -> list[float]:
        return list(heating)

    def _prior(self) -> list[float]:
        total = 0.18  # degrees C per minute with everything on (typical split AC, open plan)
        return [total / max(self.n_units, 1)] * self.n_units + [0.007]

    def params(self) -> dict[str, Any]:
        return {
            "heating_per_unit": [round(q, 4) for q in self.theta[:-1]],
            "heat_loss": round(self.theta[-1], 5),
            "combinations_seen": dict(self.combos),
        }


class PerUnitRCFast(PerUnitRC):
    """Per unit RC that forgets quickly: follows the weather and season closely."""

    key = "per_unit_rc_fast"
    label = "Per unit RC (fast adapting)"
    description = "Like Per unit RC but forgets old data quickly; best when conditions change a lot."
    forget = 0.90


class PerUnitRCStable(PerUnitRC):
    """Per unit RC that forgets slowly: smooth, needs a long history."""

    key = "per_unit_rc_stable"
    label = "Per unit RC (stable)"
    description = "Like Per unit RC but averages over a long history; smooth, slower to react."
    forget = 0.995


class LumpedRC(_WeightedRC):
    """One heating coefficient for "any unit is heating" plus heat loss.

    ``dT/dt = q * [any unit heating] - k (T - T_out)``

    Learns faster than :class:`PerUnitRC` because it has fewer unknowns, but it
    cannot tell the units apart.
    """

    key = "lumped_rc"
    label = "Lumped RC"
    description = "One heating power for 'any AC on'; learns fastest, cannot tell the ACs apart."

    def _n_inputs(self) -> int:
        return 1

    def _features(self, heating: tuple[float, ...]) -> list[float]:
        return [1.0 if sum(heating) > 0.5 else 0.0]

    def _prior(self) -> list[float]:
        return [0.18, 0.007]

    def params(self) -> dict[str, Any]:
        return {"heating": round(self.theta[0], 4), "heat_loss": round(self.theta[1], 5)}


class ConstantRate(ThermalModel):
    """Baseline: a fixed heating speed, ignoring the weather.

    Any model that cannot beat this one is not worth using, which makes it a
    useful yardstick in the model comparison.
    """

    key = "constant_rate"
    label = "Constant rate (baseline)"
    description = "Fixed heating speed, ignores the weather; the yardstick for the others."

    alpha = 0.15
    cooling = 0.004  # per degree and minute, only used when nothing heats

    def __init__(self, n_units: int) -> None:
        super().__init__(n_units)
        self.heating_rate = 0.09

    def rate(self, t_in: float, t_out: float, heating: tuple[float, ...]) -> float:
        if sum(heating) > 0.5:
            return self.heating_rate
        return -self.cooling * (t_in - t_out)

    def observe(self, window: Window) -> None:
        if sum(window.heating) > 0.5 and window.rate > 0.005:
            self.heating_rate += self.alpha * (window.rate - self.heating_rate)
        self.n_obs += 1

    def params(self) -> dict[str, Any]:
        return {"heating_rate": round(self.heating_rate, 4)}

    def _state(self) -> dict[str, Any]:
        return {"heating_rate": self.heating_rate}

    def _load(self, state: dict[str, Any]) -> None:
        try:
            self.heating_rate = float(state.get("heating_rate", self.heating_rate))
        except (TypeError, ValueError):
            _LOGGER.debug("Ignoring unusable stored heating rate of the %s model", self.key)


MODEL_REGISTRY: dict[str, type[ThermalModel]] = {
    cls.key: cls
    for cls in (PerUnitRC, PerUnitRCFast, PerUnitRCStable, LumpedRC, ConstantRate)
}
DEFAULT_MODEL = LumpedRC.key


def build_models(n_units: int) -> dict[str, ThermalModel]:
    """One instance of every registered model."""
    return {key: cls(n_units) for key, cls in MODEL_REGISTRY.items()}
