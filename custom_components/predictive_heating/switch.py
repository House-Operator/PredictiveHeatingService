"""Switches: enable the controller, heat right now."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SETTING_ENABLED
from .coordinator import PredictiveHeatingCoordinator
from .entity import PredictiveHeatingEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    c: PredictiveHeatingCoordinator = entry.runtime_data
    async_add_entities([EnabledSwitch(c), HeatNowSwitch(c)])


class EnabledSwitch(PredictiveHeatingEntity, SwitchEntity):
    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "enabled")

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.settings[SETTING_ENABLED])

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setting(SETTING_ENABLED, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setting(SETTING_ENABLED, False)


class HeatNowSwitch(PredictiveHeatingEntity, SwitchEntity):
    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "heat_now")

    @property
    def is_on(self) -> bool:
        run = self.coordinator.run
        return bool(run and run.get("reason") == "manual")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_heat_now()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_cancel_run()
