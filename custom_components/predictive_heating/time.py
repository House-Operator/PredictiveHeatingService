"""Deadline time."""

from __future__ import annotations

from datetime import time as dtime
from typing import Any

from homeassistant.components.time import TimeEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DEFAULT_SETTINGS, SETTING_DEADLINE
from .coordinator import PredictiveHeatingCoordinator
from .entity import PredictiveHeatingEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([DeadlineTime(entry.runtime_data)])


class DeadlineTime(PredictiveHeatingEntity, TimeEntity):
    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "deadline_time")

    @property
    def native_value(self) -> dtime:
        try:
            return dtime.fromisoformat(str(self.coordinator.settings[SETTING_DEADLINE]))
        except ValueError:
            return dtime.fromisoformat(str(DEFAULT_SETTINGS[SETTING_DEADLINE]))

    async def async_set_value(self, value: dtime) -> None:
        await self.coordinator.async_set_setting(SETTING_DEADLINE, value.strftime("%H:%M"))
