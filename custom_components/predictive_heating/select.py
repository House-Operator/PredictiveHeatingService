"""Selects: the zone's default model and, per AC unit, its mode and model."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MODEL_DEFAULT, SETTING_MODEL, UNIT_MODES
from .coordinator import PredictiveHeatingCoordinator
from .core.engine import AUTO
from .entity import PredictiveHeatingEntity, PredictiveHeatingUnitEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    c: PredictiveHeatingCoordinator = entry.runtime_data
    entities: list[SelectEntity] = [ZoneModelSelect(c)]
    for unit in c.climates:
        entities.append(UnitModeSelect(c, unit))
        entities.append(UnitModelSelect(c, unit))
    async_add_entities(entities)


class ZoneModelSelect(PredictiveHeatingEntity, SelectEntity):
    """Default model of the zone; AC units follow it unless they choose their own."""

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

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        engine = self.coordinator.engine
        return {
            "in_use": engine.active_key,
            "models": {k: m.description for k, m in engine.models.items()},
        }


class UnitModeSelect(PredictiveHeatingUnitEntity, SelectEntity):
    """disabled = ignored, observe = recommend only, control = recommend and command."""

    _attr_options = UNIT_MODES

    def __init__(self, coordinator: PredictiveHeatingCoordinator, unit: str) -> None:
        super().__init__(coordinator, unit, "unit_mode", "controller")

    @property
    def current_option(self) -> str:
        return self.coordinator.unit_mode(self.unit_entity)

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_unit_mode(self.unit_entity, option)


class UnitModelSelect(PredictiveHeatingUnitEntity, SelectEntity):
    """The model this AC uses; "default" follows the zone, anything else overrides it."""

    def __init__(self, coordinator: PredictiveHeatingCoordinator, unit: str) -> None:
        super().__init__(coordinator, unit, "unit_model", "model")

    @property
    def options(self) -> list[str]:
        return [MODEL_DEFAULT, AUTO, *self.coordinator.engine.models]

    @property
    def current_option(self) -> str:
        return self.coordinator.unit_model(self.unit_entity)

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_unit_model(self.unit_entity, option)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self.info
        return {"in_use": info.model_key if info else None}
