"""Predictive Heating: learn how the house heats and be warm exactly on time."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import (
    DOMAIN,
    HISTORY_DAYS,
    SERVICE_CANCEL,
    SERVICE_HEAT_NOW,
    SERVICE_IMPORT_HISTORY,
    SERVICE_RESET_MODEL,
)
from .coordinator import PredictiveHeatingCoordinator

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.TIME,
    Platform.SWITCH,
    Platform.SELECT,
]

type PredictiveHeatingConfigEntry = ConfigEntry[PredictiveHeatingCoordinator]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the domain services once."""

    def coordinators() -> list[PredictiveHeatingCoordinator]:
        return [e.runtime_data for e in hass.config_entries.async_loaded_entries(DOMAIN)]

    async def reset_model(call: ServiceCall) -> None:
        for coordinator in coordinators():
            await coordinator.async_reset_model(call.data.get("model"))

    async def import_history(call: ServiceCall) -> None:
        for coordinator in coordinators():
            await coordinator.async_import_history(call.data.get("days", HISTORY_DAYS))
            await coordinator.async_request_refresh()

    async def heat_now(call: ServiceCall) -> None:
        for coordinator in coordinators():
            await coordinator.async_heat_now()

    async def cancel_run(call: ServiceCall) -> None:
        for coordinator in coordinators():
            await coordinator.async_cancel_run()

    hass.services.async_register(
        DOMAIN, SERVICE_RESET_MODEL, reset_model, vol.Schema({vol.Optional("model"): cv.string})
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_HISTORY,
        import_history,
        vol.Schema({vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=60))}),
    )
    hass.services.async_register(DOMAIN, SERVICE_HEAT_NOW, heat_now)
    hass.services.async_register(DOMAIN, SERVICE_CANCEL, cancel_run)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PredictiveHeatingConfigEntry) -> bool:
    coordinator = PredictiveHeatingCoordinator(hass, entry)
    await coordinator.async_setup()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PredictiveHeatingConfigEntry) -> bool:
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_shutdown()
    return unloaded


async def _reload(hass: HomeAssistant, entry: PredictiveHeatingConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
