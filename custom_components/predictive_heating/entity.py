"""Shared entity bases: zone-level and AC-unit-level."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PredictiveHeatingCoordinator, UnitInfo


class PredictiveHeatingEntity(CoordinatorEntity[PredictiveHeatingCoordinator]):
    """An entity of the zone (one config entry = one zone = one device)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PredictiveHeatingCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name=coordinator.zone_name,
            manufacturer="Predictive Heating",
            model="Heating zone",
        )


class PredictiveHeatingUnitEntity(PredictiveHeatingEntity):
    """An entity of one AC unit; the name carries the unit so lists stay readable."""

    def __init__(self, coordinator: PredictiveHeatingCoordinator, unit: str, key: str, label: str) -> None:
        super().__init__(coordinator, key)
        self.unit_entity = unit
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{unit}_{key}"
        state = coordinator.hass.states.get(unit)
        name = state.name if state else unit.split(".", 1)[-1].replace("_", " ").title()
        self._attr_name = f"{name} {label}"

    @property
    def info(self) -> UnitInfo | None:
        data = self.coordinator.data
        if data is None:
            return None
        for unit in data.units:
            if unit.entity_id == self.unit_entity:
                return unit
        return None
