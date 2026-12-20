"""Switches: enable the controller, heat right now."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SETTING_DAYS, SETTING_ENABLED, SETTING_SCHEDULE, WEEKDAYS
from .coordinator import PredictiveHeatingCoordinator
from .entity import PredictiveHeatingEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    c: PredictiveHeatingCoordinator = entry.runtime_data
    async_add_entities(
        [
            EnabledSwitch(c),
            ScheduleSwitch(c),
            *[ScheduleDaySwitch(c, day) for day in WEEKDAYS],
            SetbackSwitch(c),
            HeatNowSwitch(c),
        ]
    )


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


class ScheduleSwitch(PredictiveHeatingEntity, SwitchEntity):
    """The recurring schedule. Off: only one-off deadlines and Heat now start runs."""

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "schedule")

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.settings[SETTING_SCHEDULE])

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setting(SETTING_SCHEDULE, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_setting(SETTING_SCHEDULE, False)


class ScheduleDaySwitch(PredictiveHeatingEntity, SwitchEntity):
    """One weekday of the schedule: on = the recurring deadline applies on that day."""

    def __init__(self, coordinator: PredictiveHeatingCoordinator, day: str) -> None:
        super().__init__(coordinator, f"schedule_{day}")
        self._day = day

    @property
    def is_on(self) -> bool:
        return self._day in self.coordinator.settings[SETTING_DAYS]

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_day(self._day, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_day(self._day, False)


class SetbackSwitch(PredictiveHeatingEntity, SwitchEntity):
    """House empty: units are held at the setback setpoint and no scheduled warm-up starts."""

    def __init__(self, coordinator: PredictiveHeatingCoordinator) -> None:
        super().__init__(coordinator, "setback")

    @property
    def is_on(self) -> bool:
        return self.coordinator.setback_active

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_setback()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_end_setback()
