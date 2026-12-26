"""Predictive Heating: learn how the house heats and be warm exactly on time."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

import probatio as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_WEEKDAYS,
    DOMAIN,
    HISTORY_DAYS,
    SERVICE_CANCEL,
    SERVICE_CLEAR_ONE_OFF,
    SERVICE_END_SETBACK,
    SERVICE_HEAT_NOW,
    SERVICE_IMPORT_HISTORY,
    SERVICE_RESET_MODEL,
    SERVICE_SET_DEADLINE,
    SERVICE_SET_TARGET,
    SERVICE_SETBACK,
    SETTING_TARGET,
)
from .coordinator import PredictiveHeatingCoordinator
from .core.schedule import parse_days

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.TIME,
    Platform.SWITCH,
    Platform.SELECT,
]

PredictiveHeatingConfigEntry = ConfigEntry[PredictiveHeatingCoordinator]


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register the domain services once."""

    def register(
        domain: str, name: str, handler: Callable[[ServiceCall], Coroutine[Any, Any, None]], schema: Any
    ) -> None:
        # Home Assistant types the schema parameter with a partly unknown generic
        hass.services.async_register(domain, name, handler, schema)  # pyright: ignore[reportUnknownMemberType]

    def coordinators() -> list[PredictiveHeatingCoordinator]:
        return [e.runtime_data for e in hass.config_entries.async_loaded_entries(DOMAIN)]

    def selected(call: ServiceCall) -> list[PredictiveHeatingCoordinator]:
        zone = call.data.get("zone")
        return [c for c in coordinators() if not zone or c.zone_name == zone]

    async def reset_model(call: ServiceCall) -> None:
        for coordinator in selected(call):
            await coordinator.async_reset_model(call.data.get("model"))

    async def import_history(call: ServiceCall) -> None:
        for coordinator in selected(call):
            await coordinator.async_import_history(call.data.get("days", HISTORY_DAYS))
            await coordinator.async_request_refresh()

    def need_zone(call: ServiceCall) -> list[PredictiveHeatingCoordinator]:
        found = selected(call)
        if not found:
            raise ServiceValidationError(f"no zone named {call.data.get('zone')!r}")
        return found

    async def set_target(call: ServiceCall) -> None:
        for coordinator in need_zone(call):
            await coordinator.async_set_setting(SETTING_TARGET, float(call.data["temperature"]))

    async def set_deadline(call: ServiceCall) -> None:
        for coordinator in need_zone(call):
            await coordinator.async_set_deadline(call.data.get("time"), call.data.get("at"))

    async def set_schedule_days(call: ServiceCall) -> None:
        try:
            days = parse_days(call.data["days"])
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        if not days:
            raise ServiceValidationError("select at least one day")
        for coordinator in need_zone(call):
            hass.config_entries.async_update_entry(
                coordinator.entry, options={**coordinator.entry.options, CONF_WEEKDAYS: days}
            )  # the entry reloads itself

    async def clear_one_off(call: ServiceCall) -> None:
        for coordinator in need_zone(call):
            await coordinator.async_clear_one_off()

    async def setback(call: ServiceCall) -> None:
        for coordinator in need_zone(call):
            await coordinator.async_setback(call.data.get("temperature"))

    async def end_setback(call: ServiceCall) -> None:
        for coordinator in need_zone(call):
            await coordinator.async_end_setback()

    async def heat_now(call: ServiceCall) -> None:
        for coordinator in selected(call):
            await coordinator.async_heat_now()

    async def cancel_run(call: ServiceCall) -> None:
        for coordinator in selected(call):
            await coordinator.async_cancel_run()

    register(
        DOMAIN,
        SERVICE_RESET_MODEL,
        reset_model,
        vol.Schema({vol.Optional("model"): cv.string, vol.Optional("zone"): cv.string}),
    )
    register(
        DOMAIN,
        SERVICE_IMPORT_HISTORY,
        import_history,
        vol.Schema(
            {
                vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=60)),
                vol.Optional("zone"): cv.string,
            }
        ),
    )
    zone_only = vol.Schema({vol.Optional("zone"): cv.string})
    register(
        DOMAIN,
        SERVICE_SET_TARGET,
        set_target,
        vol.Schema(
            {
                vol.Required("temperature"): vol.All(vol.Coerce(float), vol.Range(min=16, max=28)),
                vol.Optional("zone"): cv.string,
            }
        ),
    )
    register(
        DOMAIN,
        "set_schedule_days",
        set_schedule_days,
        vol.Schema(
            {
                vol.Required("days"): vol.Any(cv.string, [cv.string]),
                vol.Optional("zone"): cv.string,
            }
        ),
    )
    register(
        DOMAIN,
        SERVICE_SET_DEADLINE,
        set_deadline,
        vol.All(
            vol.Schema(
                {
                    vol.Optional("time"): cv.time,
                    vol.Optional("at"): cv.datetime,
                    vol.Optional("zone"): cv.string,
                }
            ),
            cv.has_at_least_one_key("time", "at"),
        ),
    )
    register(DOMAIN, SERVICE_CLEAR_ONE_OFF, clear_one_off, zone_only)
    register(
        DOMAIN,
        SERVICE_SETBACK,
        setback,
        vol.Schema(
            {
                vol.Optional("temperature"): vol.All(vol.Coerce(float), vol.Range(min=10, max=30)),
                vol.Optional("zone"): cv.string,
            }
        ),
    )
    register(DOMAIN, SERVICE_END_SETBACK, end_setback, zone_only)
    register(DOMAIN, SERVICE_HEAT_NOW, heat_now, zone_only)
    register(DOMAIN, SERVICE_CANCEL, cancel_run, zone_only)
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
    name = {**entry.data, **entry.options}.get("name")
    if name and name != entry.title:
        hass.config_entries.async_update_entry(entry, title=name)
    await hass.config_entries.async_reload(entry.entry_id)
