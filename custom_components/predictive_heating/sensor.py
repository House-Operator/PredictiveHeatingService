"""Read-only measurements, predictions and model quality."""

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
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import (
    S_DISABLED,
    S_HEATING,
    S_NO_DATA,
    S_NO_DEADLINE,
    S_NOT_WINTER,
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
from .entity import PredictiveHeatingEntity

STATUSES = [
    S_DISABLED,
    S_NO_DATA,
    S_NOT_WINTER,
    S_NO_DEADLINE,
    S_HEATING,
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
    async_add_entities(PHSensor(coordinator, d) for d in SENSORS)


class PHSensor(PredictiveHeatingEntity, SensorEntity):
    entity_description: PHSensorDescription

    def __init__(self, coordinator: PredictiveHeatingCoordinator, description: PHSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        if data is None:
            return None
        return self.entity_description.value_fn(self.coordinator, data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        c = self.coordinator
        data = c.data
        key = self.entity_description.key
        if data is None:
            return None
        if key == "status":
            plan = data.plan
            return {
                "problems": data.problems,
                "mode": c.settings["mode"],
                "model": c.engine.active_key,
                "model_trusted": data.trusted,
                "plan": plan.status if plan else None,
                "units": list(plan.chosen.units) if plan and plan.chosen else None,
                "candidates": [
                    {
                        "units": list(x.units),
                        "feasible": x.feasible,
                        "heating_minutes": x.heating_minutes,
                        "predicted_at_deadline": _round(x.predicted_at_deadline, 2),
                    }
                    for x in (plan.candidates if plan else [])
                ],
                "winter": data.winter,
                "inhibited": data.inhibited,
                "units_heating": list(data.heating),
                "zone_sensors_used": data.zone_sensors_used,
                "run": data.run,
                "recent_decisions": list(c.decisions)[-10:],
            }
        if key == "model_error":
            return {"models": c.engine.comparison(), "selected": c.engine.selected}
        if key == "windows_learned":
            return {"outcomes": c.engine.outcomes.to_list()[-10:], "history_imported": c.history_imported}
        return None
