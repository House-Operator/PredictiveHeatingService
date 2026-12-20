"""Selects: operating mode and thermal model."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MODES, SETTING_MODE, SETTING_MODEL
from .coordinator import PredictiveHeatingCoordinator
from .core.engine import AUTO
from .entity import PredictiveHeatingEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    c: PredictiveHeatingCoordinator = entry.runtime_data
    async_add_entities([ModeSelect(c), ModelSelect(c)])


class ModeSelect(PredictiveHeatingEntity, SelectEntity):
    _attr_options = MODES

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "mode")

    @property
    def current_option(self) -> str:
        return self.coordinator.settings[SETTING_MODE]

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_setting(SETTING_MODE, option)


class ModelSelect(PredictiveHeatingEntity, SelectEntity):
    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "model")

    @property
    def options(self) -> list[str]:
        return [AUTO, *self.coordinator.engine.models]

    @property
    def current_option(self) -> str:
        return self.coordinator.engine.selected

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_setting(SETTING_MODEL, option)
