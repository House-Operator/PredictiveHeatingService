"""Binary sensors: deadline risk, active run, data problems."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import PredictiveHeatingCoordinator
from .entity import PredictiveHeatingEntity

INFORMATIONAL = ("model_learning",)


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    c: PredictiveHeatingCoordinator = entry.runtime_data
    async_add_entities([DeadlineAtRisk(c), RunActive(c), DataProblem(c)])


class DeadlineAtRisk(PredictiveHeatingEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "deadline_at_risk")

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None or data.plan is None:
            return None
        return data.plan.at_risk


class RunActive(PredictiveHeatingEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "heating_run")

    @property
    def is_on(self) -> bool:
        return self.coordinator.run is not None


class DataProblem(PredictiveHeatingEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "data_problem")

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None:
            return None
        return any(p.split(":")[0] not in INFORMATIONAL for p in data.problems)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        return {"problems": data.problems if data else []}
