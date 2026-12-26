"""Tunable numbers (stored in the integration, not in helpers)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    SETTING_MARGIN,
    SETTING_SETBACK_TEMP,
    SETTING_SETPOINT,
    SETTING_TARGET,
)
from .coordinator import PredictiveHeatingCoordinator
from .entity import PredictiveHeatingEntity

# key, setting, min, max, step, unit, device_class, what it means
NUMBERS = (
    (
        "target_temperature",
        SETTING_TARGET,
        16.0,
        28.0,
        0.5,
        UnitOfTemperature.CELSIUS,
        NumberDeviceClass.TEMPERATURE,
        "The temperature the ZONE sensors should show at the deadline. This is the goal the "
        "planner works towards; it never changes what an AC is told directly.",
    ),
    (
        "safety_margin",
        SETTING_MARGIN,
        0.0,
        90.0,
        1.0,
        UnitOfTime.MINUTES,
        NumberDeviceClass.DURATION,
        "Aim to reach the target this many minutes before the deadline, to absorb prediction error.",
    ),
    (
        "setback_temperature",
        SETTING_SETBACK_TEMP,
        16.0,
        24.0,
        1.0,
        UnitOfTemperature.CELSIUS,
        NumberDeviceClass.TEMPERATURE,
        "The setpoint written to each controlled AC when the house is empty (setback). Only the "
        "setpoint and the fan are changed; a unit that is off stays off.",
    ),
    (
        "heating_setpoint",
        SETTING_SETPOINT,
        18.0,
        30.0,
        1.0,
        UnitOfTemperature.CELSIUS,
        NumberDeviceClass.TEMPERATURE,
        "The temperature written to each AC's own thermostat while it warms the zone up. Keep it "
        "above the target so the AC runs at full power until the zone sensors reach the target "
        "(an AC reads the warm air near itself and would otherwise throttle early). When the "
        "target is reached the AC is set back to the target temperature (see 'after reached').",
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback) -> None:
    c: PredictiveHeatingCoordinator = entry.runtime_data
    async_add_entities(PHNumber(c, *spec) for spec in NUMBERS)


class PHNumber(PredictiveHeatingEntity, NumberEntity):
    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        coordinator: PredictiveHeatingCoordinator,
        key: str,
        setting: str,
        minimum: float,
        maximum: float,
        step: float,
        unit: str,
        device_class: NumberDeviceClass,
        description: str,
    ) -> None:
        super().__init__(coordinator, key)
        self._setting = setting
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._description = description

    @property
    def native_value(self) -> float:
        return float(self.coordinator.settings[self._setting])

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_setting(self._setting, float(value))

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {"description": self._description}
