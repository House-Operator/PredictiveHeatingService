"""Combine a different model per unit into one zone model.

Every AC may use its own model.  The zone's *default* model supplies the heat
loss (what the room does when nothing heats); every unit adds its own heating
contribution as seen by *its* model:

    dT/dt = loss_default(T, T_out) + sum_i heating_i * gain_i(T, T_out)

``gain_i`` is the extra rate a unit adds on its own.  Models that do not tell
the units apart (lumped, constant) describe the zone as a whole, so their gain
is split equally between the units that can currently heat.
"""

from __future__ import annotations

from typing import Any

from .models import ThermalModel


def unit_gain(
    model: ThermalModel,
    index: int,
    t_in: float,
    t_out: float,
    n_units: int,
    n_active: int,
) -> float:
    off = tuple(0.0 for _ in range(n_units))
    base = model.rate(t_in, t_out, off)
    if model.per_unit:
        one = tuple(1.0 if i == index else 0.0 for i in range(n_units))
        return model.rate(t_in, t_out, one) - base
    everything = tuple(1.0 for _ in range(n_units))
    return (model.rate(t_in, t_out, everything) - base) / max(n_active, 1)


class MixedModel(ThermalModel):
    """Read-only adapter used for planning; it never learns itself."""

    key = "mixed"
    label = "Mixed"

    def __init__(
        self,
        default: ThermalModel,
        unit_models: list[ThermalModel],
        active: list[int],
    ) -> None:
        super().__init__(len(unit_models))
        self.default = default
        self.unit_models = unit_models
        self.active = active  # units that can heat right now
        self.n_obs = default.n_obs
        self._off = tuple(0.0 for _ in range(self.n_units))

    def rate(self, t_in: float, t_out: float, heating: tuple[float, ...]) -> float:
        total = self.default.rate(t_in, t_out, self._off)
        for i, h in enumerate(heating):
            if h > 0.5:
                total += unit_gain(
                    self.unit_models[i], i, t_in, t_out, self.n_units, len(self.active)
                )
        return total

    @property
    def ready(self) -> bool:
        return self.default.ready and all(m.ready for m in self.unit_models)

    def observe(self, window: Any) -> None:  # pragma: no cover - never learns
        return

    def params(self) -> dict[str, Any]:
        return {}

    def _state(self) -> dict[str, Any]:
        return {}

    def _load(self, state: dict[str, Any]) -> None:
        return
