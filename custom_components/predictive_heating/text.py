"""Text: the days of the schedule, typed as "Mon, Tue, Fri" or "Monday, Tuesday"."""

from __future__ import annotations

from typing import Any

from homeassistant.components.text import TextEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SETTING_DAYS
from .coordinator import PredictiveHeatingCoordinator
from .entity import PredictiveHeatingEntity

SHORT = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([ScheduleDaysText(entry.runtime_data)])


class ScheduleDaysText(PredictiveHeatingEntity, TextEntity):
    """Which days the recurring deadline applies to. A wrong day is refused with an error."""

    _attr_native_min = 3
    _attr_native_max = 80

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "schedule_days")

    @property
    def native_value(self) -> str:
        return ", ".join(SHORT[d] for d in self.coordinator.settings[SETTING_DAYS] if d in SHORT)

    async def async_set_value(self, value: str) -> None:
        try:
            await self.coordinator.async_set_days(value)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
