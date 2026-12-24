"""Measurements, predictions, per-AC state and start times, model quality."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import (
    A_UNAVAILABLE,
    ACTIVITIES,
    S_DISABLED,
    S_HEATING,
    S_NO_DATA,
    S_NO_DEADLINE,
    S_NOT_WINTER,
    S_SETBACK,
    HeatingData,
    PredictiveHeatingCoordinator,
)
from .core.predictor import (
    STATUS_AT_RISK,
    STATUS_NO_HEATING_NEEDED,
    STATUS_NO_UNITS,
    STATUS_START_NOW,
    STATUS_UNREACHABLE,
    STATUS_WAITING,
)
from .entity import PredictiveHeatingEntity, PredictiveHeatingUnitEntity

STATUSES = [
    S_DISABLED,
    S_NO_DATA,
    S_NOT_WINTER,
    S_NO_DEADLINE,
    S_HEATING,
    S_SETBACK,
    STATUS_NO_HEATING_NEEDED,
    STATUS_WAITING,
    STATUS_START_NOW,
    STATUS_AT_RISK,
    STATUS_UNREACHABLE,
    STATUS_NO_UNITS,
]


@dataclass(frozen=True, kw_only=True)
class PHSensorDescription(SensorEntityDescription):
    value_fn: Callable[[PredictiveHeatingCoordinator, HeatingData], Any]


def _round(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


SENSORS: tuple[PHSensorDescription, ...] = (
    PHSensorDescription(
        key="summary",
        value_fn=lambda c, d: d.summary[:255],
    ),
    PHSensorDescription(
        key="zone_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda c, d: _round(d.zone_temp, 2),
    ),
    PHSensorDescription(
        key="outdoor_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda c, d: _round(d.outdoor_temp, 2),
    ),
    PHSensorDescription(
        key="predicted_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=lambda c, d: _round(d.plan.predicted_at_deadline, 2) if d.plan else None,
    ),
    PHSensorDescription(
        key="heating_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value_fn=lambda c, d: _round(d.plan.heating_minutes, 0) if d.plan else None,
    ),
    PHSensorDescription(
        key="recommended_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c, d: d.recommended_start,
    ),
    PHSensorDescription(
        key="next_deadline",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda c, d: d.deadline,
    ),
    PHSensorDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUSES,
        value_fn=lambda c, d: d.status,
    ),
    PHSensorDescription(
        key="active_model",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: c.engine.active.label,
    ),
    PHSensorDescription(
        key="model_error",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=3,
        value_fn=lambda c, d: _round(c.engine.errors[c.engine.active_key].mae, 4),
    ),
    PHSensorDescription(
        key="windows_learned",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda c, d: c.engine.windows_seen,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: PredictiveHeatingCoordinator = entry.runtime_data
    entities: list[SensorEntity] = [PHSensor(coordinator, d) for d in SENSORS]
    for unit in coordinator.climates:
        entities.append(UnitStateSensor(coordinator, unit))
        entities.append(UnitStartSensor(coordinator, unit))
    if coordinator.price_source:  # without a price there is nothing to estimate
        entities.append(EstimatedSavingsSensor(coordinator))
    async_add_entities(entities)


class PHSensor(PredictiveHeatingEntity, SensorEntity):
    entity_description: PHSensorDescription

    def __init__(self, coordinator: PredictiveHeatingCoordinator, description: PHSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        return self.entity_description.value_fn(self.coordinator, data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        c = self.coordinator
        data = c.data
        key = self.entity_description.key
        tz = dt_util.get_default_time_zone()
        if key == "summary":
            return {"full_text": data.summary, "units": [u.as_dict(tz) for u in data.units]}
        if key == "status":
            plan = data.plan
            return {
                "problems": data.problems,
                "model": c.engine.active_key,
                "model_trusted": data.trusted,
                "plan": plan.status if plan else None,
                "units": list(plan.chosen.units) if plan and plan.chosen else None,
                "candidates": [
                    {
                        "units": [c.climates[i] for i in x.units],
                        "feasible": x.feasible,
                        "heating_minutes": x.heating_minutes,
                        "predicted_at_deadline": _round(x.predicted_at_deadline, 2),
                    }
                    for x in (plan.candidates if plan else [])
                ],
                "winter": data.winter,
                "inhibited": data.inhibited,
                "zone_temperature_source": data.zone_source,
                "outdoor_source": data.outdoor_source,
                "zone_sensors_used": data.zone_sensors_used,
                "run": data.run,
                "recent_decisions": list(c.decisions)[-10:],
            }
        if key == "next_deadline":
            return {"one_off": data.one_off, "setback": data.setback}
        if key == "model_error":
            return {"models": c.engine.comparison(), "selected": c.engine.selected}
        if key == "windows_learned":
            return {"outcomes": c.engine.outcomes.to_list()[-10:], "history_imported": c.history_imported}
        return None


class UnitStateSensor(PredictiveHeatingUnitEntity, SensorEntity):
    """What this AC is doing now and what the controller thinks of it."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ACTIVITIES

    def __init__(self, coordinator: PredictiveHeatingCoordinator, unit: str) -> None:
        super().__init__(coordinator, unit, "unit_state", "state")

    @property
    def native_value(self) -> str | None:
        info = self.info
        return info.activity if info else A_UNAVAILABLE

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        info = self.info
        if info is None:
            return None
        return info.as_dict(dt_util.get_default_time_zone())


class UnitStartSensor(PredictiveHeatingUnitEntity, SensorEntity):
    """When this AC is switched on by the plan (empty when it is not needed)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: PredictiveHeatingCoordinator, unit: str) -> None:
        super().__init__(coordinator, unit, "unit_start", "start time")

    @property
    def native_value(self) -> datetime | None:
        info = self.info
        return info.planned_start if info else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        info = self.info
        if info is None:
            return None
        tz = dt_util.get_default_time_zone()
        d = info.as_dict(tz)
        return {
            "plan_role": d["plan_role"],
            "start_in_plan": d["start_in_plan"],
            "start_if_alone": d["start_if_alone"],
            "reaches_target_alone": d["reaches_target_alone"],
            "model_used": d["model_used"],
        }


class EstimatedSavingsSensor(PredictiveHeatingEntity, SensorEntity):
    """Estimated money saved by the zone's scheduled warm-ups, compared with a fixed start.

    The energy of each run is measured; the saving is an estimate against a run that
    started a fixed number of minutes before the deadline (see core/energy.py).
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "estimated_savings")
        self._attr_native_unit_of_measurement = coordinator.hass.config.currency

    @property
    def native_value(self) -> float:
        return round(self.coordinator.savings.saved, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        total = c.savings
        return {
            "estimate": True,
            "runs_counted": total.runs,
            "measured_energy_kwh": round(total.kwh, 3),
            "measured_cost": round(total.cost, 3),
            "reference_cost": round(total.reference, 3),
            "reference_lead_minutes": c.baseline_lead,
        }
