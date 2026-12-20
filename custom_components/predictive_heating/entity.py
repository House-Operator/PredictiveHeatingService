"""Shared entity base."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PredictiveHeatingCoordinator


class PredictiveHeatingEntity(CoordinatorEntity[PredictiveHeatingCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: PredictiveHeatingCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name="Predictive Heating",
            manufacturer="Predictive Heating",
            entry_type=None,
        )
