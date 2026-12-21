"""What happens when a sensor or an AC unit goes unavailable, and when it comes back.

Every scenario runs against fake ACs that keep the setpoint and fan they are told,
so a unit that comes back online with the wrong values can be seen being corrected.
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (  # pyright: ignore[reportMissingTypeStubs]
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.predictive_heating import PredictiveHeatingConfigEntry
from custom_components.predictive_heating.const import SOURCE_SETTLE_SECONDS
from custom_components.predictive_heating.coordinator import PredictiveHeatingCoordinator
from homeassistant.components.recorder.core import Recorder
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .helpers import approx, get_state
from .test_integration import (
    DINING,
    LIVING,
    S_DINING,
    S_LIVING,
    S_OUT,
    entity_id,
    set_climate,
    set_house,
    setup,
    tick,
)


@pytest.fixture(autouse=True)
def _env(recorder_mock: Recorder, enable_custom_integrations: None, freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to("2026-12-21T06:00:00+02:00")  # Monday, 70 minutes before the 07:10 deadline


Command = tuple[str, str, Any]  # (kind, entity, value)


def fake_acs(hass: HomeAssistant, fail_for: str | None = None) -> list[Command]:
    """Climate services that behave like a real AC: they store what they are told."""
    log: list[Command] = []

    def _unit(call: ServiceCall) -> str:
        entity: str = call.data["entity_id"]
        state = hass.states.get(entity)
        if state is None or state.state in ("unavailable", "unknown"):
            raise HomeAssistantError(f"{entity} is unavailable")
        if entity == fail_for:
            raise HomeAssistantError(f"{entity} refused")
        return entity

    async def set_temperature(call: ServiceCall) -> None:
        entity = _unit(call)
        state = get_state(hass, entity)
        hass.states.async_set(entity, state.state, {**state.attributes, "temperature": call.data["temperature"]})
        log.append(("temperature", entity, call.data["temperature"]))

    async def set_fan_mode(call: ServiceCall) -> None:
        entity = _unit(call)
        state = get_state(hass, entity)
        hass.states.async_set(entity, state.state, {**state.attributes, "fan_mode": call.data["fan_mode"]})
        log.append(("fan", entity, call.data["fan_mode"]))

    async def set_hvac_mode(call: ServiceCall) -> None:  # must never be called
        log.append(("hvac_mode", call.data["entity_id"], call.data["hvac_mode"]))

    hass.services.async_register("climate", "set_temperature", set_temperature)  # pyright: ignore[reportUnknownMemberType]
    hass.services.async_register("climate", "set_fan_mode", set_fan_mode)  # pyright: ignore[reportUnknownMemberType]
    hass.services.async_register("climate", "set_hvac_mode", set_hvac_mode)  # pyright: ignore[reportUnknownMemberType]
    return log


def sensors(
    hass: HomeAssistant, living: str | None = "15.0", dining: str | None = "15.0", out: str | None = "0.0"
) -> None:
    for entity, value in ((S_LIVING, living), (S_DINING, dining), (S_OUT, out)):
        hass.states.async_set(entity, "unavailable" if value is None else str(value), {"device_class": "temperature"})


async def control_all_at_once(c: PredictiveHeatingCoordinator) -> None:
    """Every unit in control mode before the first update that can start a run."""
    for unit in c.climates:
        c.unit_modes[unit] = "control"
    await c.async_refresh()


def drop(hass: HomeAssistant, *units: str) -> None:
    for unit in units:
        hass.states.async_set(unit, "unavailable")


def commands(log: list[Command], entity: str | None = None, kind: str | None = None) -> list[Command]:
    return [x for x in log if (entity is None or x[1] == entity) and (kind is None or x[0] == kind)]


async def cold_morning_zone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hour: str = "04:00", zone: float = 20.0
) -> tuple[PredictiveHeatingConfigEntry, PredictiveHeatingCoordinator, list[Command]]:
    """Zone a little below the target, ACs on in heat and in control, 3 hours before the deadline."""
    freezer.move_to(f"2026-12-21T{hour}:00+02:00")
    set_house(hass, zone=zone)
    log = fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is None  # waiting for the planned start
    assert c.data.recommended_start is not None and c.data.recommended_start > dt_util.now()
    return entry, c, log


# --- an AC unit that is unavailable when the warm-up has to start ------------------------
async def test_ac_online_five_minutes_after_the_planned_start_gets_the_warm_up_late(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    _, c, log = await cold_morning_zone(hass, freezer)
    start = c.data.recommended_start
    assert start is not None

    # both ACs drop out a few minutes before the planned start and stay away for 5 minutes
    freezer.move_to(start - timedelta(minutes=3))
    sensors(hass, living="17.5", dining="17.5")  # the room has cooled by now
    drop(hass, LIVING, DINING)
    for _ in range(4):  # start-1, start+1, start+3, start+5 (2-minute updates)
        await tick(hass, freezer, 2)
        sensors(hass, living="17.5", dining="17.5")
        drop(hass, LIVING, DINING)
    assert dt_util.now() >= start + timedelta(minutes=5)
    assert c.run is None and c.data.status == "no_units"
    assert not log  # nothing could be commanded

    # the units come back (still at their old setpoint): the warm-up starts at the next update
    set_climate(hass, LIVING, "heat", 18, 17.5)
    set_climate(hass, DINING, "heat", 18, 17.5)
    await tick(hass, freezer, 2)
    assert c.run is not None
    assert c.data.status == "heating"
    assert {e for _, e, _ in commands(log, kind="temperature")} == {LIVING, DINING}
    assert {v for _, _, v in commands(log, kind="temperature")} == {25.0}
    assert {v for _, _, v in commands(log, kind="fan")} == {"low"}
    assert not commands(log, kind="hvac_mode")  # power and mode are never touched


async def test_one_unit_unavailable_at_the_start_the_other_one_heats_alone(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    _, c, log = await cold_morning_zone(hass, freezer)
    start = c.data.recommended_start
    assert start is not None
    freezer.move_to(start + timedelta(minutes=1))
    sensors(hass)
    drop(hass, DINING)
    await tick(hass, freezer, 2)
    assert c.run is not None and c.run["units"] == [0]  # only the living room AC
    assert {e for _, e, _ in commands(log)} == {LIVING}

    # the other unit coming back mid-run is left alone: its warm-up belongs to the next run
    set_climate(hass, DINING, "heat", 18, 15.0)
    before = len(log)
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 2)
    assert all(e == LIVING for _, e, _ in log[before:])


async def test_ac_back_only_after_the_deadline_gets_no_warm_up_that_morning(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    _, c, log = await cold_morning_zone(hass, freezer)
    freezer.move_to("2026-12-21T07:05:00+02:00")
    sensors(hass)
    drop(hass, LIVING, DINING)
    await tick(hass, freezer, 2)  # 07:07, deadline 07:10
    assert c.run is None

    freezer.move_to("2026-12-21T07:20:00+02:00")  # the units come back after the deadline
    sensors(hass)
    set_climate(hass, LIVING, "heat", 18, 15.0)
    set_climate(hass, DINING, "heat", 18, 15.0)
    await tick(hass, freezer, 2)
    assert c.run is None and not log
    assert c.data.deadline is not None and c.data.deadline.day == 22  # the next deadline is tomorrow's


async def test_all_acs_unavailable_means_no_units_and_no_commands(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None  # 70 minutes before the deadline: heating has started
    drop(hass, LIVING, DINING)
    sensors(hass)
    log.clear()
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 2)
    assert not log  # nothing to command, nothing raised
    assert c.data.problems.count(f"unit_unavailable:{LIVING}") == 1
    assert get_state(hass, entity_id(hass, "binary_sensor", "data_problem")).state == "on"


# --- an AC unit that drops out and comes back during a warm-up --------------------------
async def test_unit_drops_out_mid_run_and_gets_the_setpoint_again_when_back(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None and c.run["units"] == [0, 1]
    assert {v for _, _, v in commands(log, LIVING, "temperature")} == {25.0}

    drop(hass, LIVING)
    sensors(hass, living="15.5", dining="15.5")
    log.clear()
    await tick(hass, freezer, 2)
    assert c.run is not None  # the run goes on with the units that remain
    assert not commands(log, LIVING)

    # it comes back after a power cycle with its old setpoint and fan
    set_climate(hass, LIVING, "heat", 18, 16.0, fan="auto")
    await tick(hass, freezer, 2)
    assert c.run is not None
    assert commands(log, LIVING, "temperature")[-1][2] == 25.0
    assert commands(log, LIVING, "fan")[-1][2] == "low"
    assert not commands(log, kind="hvac_mode")


async def test_restart_while_a_unit_is_unavailable_then_it_returns(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None
    await c.async_shutdown()  # what Home Assistant does on a restart: the run is stored

    drop(hass, LIVING)
    sensors(hass, living="16.0", dining="16.0")
    log.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    c = entry.runtime_data
    assert c.run is not None  # resumed from the store
    assert not commands(log, LIVING)

    set_climate(hass, LIVING, "heat", 18, 16.0, fan="auto")
    await tick(hass, freezer, 2)
    assert commands(log, LIVING, "temperature")[-1][2] == 25.0


async def test_a_unit_that_refuses_commands_does_not_stop_the_other_one(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass, fail_for=LIVING)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None
    assert {e for _, e, _ in commands(log, kind="temperature")} == {DINING}
    assert any(p.startswith(f"control_failed:{LIVING}") for p in c.data.problems)
    assert get_state(hass, entity_id(hass, "binary_sensor", "data_problem")).state == "on"


# --- zone temperature sensors -----------------------------------------------------------
async def test_one_zone_sensor_down_uses_the_other_and_comes_back(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    fake_acs(hass)
    sensors(hass, living="18.0", dining="20.0")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    assert c.data.zone_temp == approx(19.0)  # mean of both

    sensors(hass, living="18.0", dining="unknown")
    await c.async_refresh()
    assert c.data.zone_temp == approx(18.0) and c.data.zone_source == "sensors"
    assert f"indoor_unavailable:{S_DINING}" in c.data.problems
    assert c.data.status not in ("no_data", "no_units")

    sensors(hass, living="18.0", dining="20.0")
    await c.async_refresh()
    assert c.data.zone_temp == approx(19.0)
    assert not any(p.startswith("indoor_unavailable") for p in c.data.problems)


async def test_a_sensor_that_stopped_reporting_is_ignored(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    fake_acs(hass)
    sensors(hass, living="18.0", dining="20.0")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    # the dining sensor keeps its last value but never reports again; the living one does
    freezer.tick(timedelta(minutes=100))
    hass.states.async_set(S_LIVING, "18.0", {"device_class": "temperature"})
    hass.states.async_set(S_OUT, "0.0", {"device_class": "temperature"})
    await c.async_refresh()
    assert c.data.zone_temp == approx(18.0)  # not the mean with a 100 minute old value
    assert f"indoor_unavailable:{S_DINING}" in c.data.problems


async def test_all_zone_sensors_lost_mid_run_the_run_follows_the_ac_readings(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None
    sensors(hass, living=None, dining=None)
    for unit in (LIVING, DINING):  # the ACs' own sensors read the target
        state = get_state(hass, unit)
        hass.states.async_set(unit, state.state, {**state.attributes, "current_temperature": 23.5})
    await tick(hass, freezer, 2)
    assert c.data.zone_source == "units" and "zone_temperature_from_units" in c.data.problems
    last = c.engine.outcomes.last
    assert c.run is None and last is not None and last["result"] == "reached"
    assert commands(log, kind="fan")[-1][2] == "quiet"


async def test_no_temperature_at_all_never_ends_a_run_as_reached(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None
    sensors(hass, living=None, dining=None)
    for unit in (LIVING, DINING):
        state = get_state(hass, unit)
        hass.states.async_set(unit, state.state, {**state.attributes, "current_temperature": None})
    log.clear()
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 2)
    assert c.data.zone_source == "none" and c.data.zone_temp is None
    assert c.run is not None  # no data is not "target reached"
    assert not commands(log, kind="fan") or commands(log, kind="fan")[-1][2] != "quiet"


# --- outdoor sensor -----------------------------------------------------------------------
async def test_outdoor_sensor_lost_is_remembered_then_stale_never_invented(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0, out=3.0)
    fake_acs(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    assert c.data.outdoor_source == "sensor" and c.data.outdoor_temp == 3.0

    hass.states.async_set(S_OUT, "unavailable")
    sensors_state = {"living": "15.0", "dining": "15.0"}
    sensors(hass, out=None, **sensors_state)
    await tick(hass, freezer, 2)
    assert c.data.outdoor_source == "remembered" and c.data.outdoor_temp == 3.0
    assert "outdoor_unavailable" in c.data.problems and "outdoor_assumed" not in c.data.problems

    freezer.tick(timedelta(hours=4))  # longer than the memory
    sensors(hass, out=None, **sensors_state)
    await c.async_refresh()
    assert c.data.outdoor_source == "stale" and c.data.outdoor_temp == 3.0

    sensors(hass, out="2.0", **sensors_state)  # and it recovers
    await c.async_refresh()
    assert c.data.outdoor_source == "sensor" and c.data.outdoor_temp == 2.0


async def test_outdoor_sensor_never_seen_uses_the_assumed_value_without_learning(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    fake_acs(hass)
    hass.states.async_set(S_OUT, "unknown")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    assert c.data.outdoor_source == "assumed" and "outdoor_assumed" in c.data.problems
    assert c.data.plan is not None  # the recommendation still exists
    for _ in range(3):
        await tick(hass, freezer, 2)
        sensors(hass, out=None)
    assert c.engine.builder.open_minutes == 0  # nothing is learned from an invented temperature


# --- the entities around it ---------------------------------------------------------------
async def test_inhibit_entity_unavailable_is_ignored_but_reported(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    log = fake_acs(hass)
    hass.states.async_set("input_boolean.setback", "unavailable")
    entry = await setup(hass, freezer, {"inhibit_entity": "input_boolean.setback"})
    c = entry.runtime_data
    await control_all_at_once(c)
    assert c.run is not None and log  # a broken helper must not block the heating
    assert "inhibit_unavailable:input_boolean.setback" in c.data.problems
    assert not c.data.inhibited


async def test_season_attribute_missing_falls_back_to_the_calendar(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    fake_acs(hass)
    hass.states.async_set("sensor.tariff", "1", {})  # no "season" attribute
    options = {"season_entity": "sensor.tariff", "season_attribute": "season"}
    entry = await setup(hass, freezer, options)
    assert entry.runtime_data.data.winter is True  # December

    freezer.move_to("2026-07-20T06:00:00+03:00")  # July: not winter
    set_house(hass, zone=15.0)
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.winter is False
    assert entry.runtime_data.data.status == "not_winter"

    hass.states.async_set("sensor.tariff", "unavailable", {})  # the entity itself is gone
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.winter is False  # still the calendar, no crash


# --- sources that come back after a restart ----------------------------------------------
async def settle(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the short settle delay after a source change pass (far less than the poll interval)."""
    freezer.tick(timedelta(seconds=SOURCE_SETTLE_SECONDS + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_zone_leaves_no_data_as_soon_as_the_acs_and_sensors_are_back(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """After a restart the sources report a moment after the zone: no wait for the 2 minute poll."""
    drop(hass, LIVING, DINING)
    sensors(hass, living=None, dining=None, out="0.0")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    assert c.data.status == "no_data"
    assert c.data.zone_temp is None

    set_house(hass, zone=19.0)  # the integrations behind them finish starting
    await settle(hass, freezer)  # a few seconds, not the 2 minute poll
    assert c.data.zone_temp == approx(19.0)
    assert c.data.status not in ("no_data", "no_units")
    assert not any(p.startswith(("unit_unavailable", "indoor_unavailable")) for p in c.data.problems)


async def test_plain_readings_do_not_trigger_a_refresh_but_a_lost_source_does(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=19.0)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    with patch.object(c, "async_refresh", AsyncMock()) as refresh:
        sensors(hass, living="19.5", dining="19.5")  # a new reading: the poll handles it
        await settle(hass, freezer)
        refresh.assert_not_awaited()

        drop(hass, LIVING)  # an AC going away is news
        await settle(hass, freezer)
        assert refresh.await_count == 1

        set_climate(hass, LIVING, "heat", 18, 19.0)  # and coming back is too
        set_climate(hass, DINING, "heat", 18, 19.0)
        drop(hass, DINING)
        set_climate(hass, DINING, "heat", 18, 19.0)  # a burst of changes counts once
        await settle(hass, freezer)
        assert refresh.await_count == 2


async def test_unrelated_entities_do_not_trigger_a_refresh(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=19.0)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    with patch.object(c, "async_refresh", AsyncMock()) as refresh:
        hass.states.async_set("sensor.somewhere_else", "unavailable")
        hass.states.async_set("sensor.somewhere_else", "1")
        await settle(hass, freezer)
        refresh.assert_not_awaited()


# --- the component's commands show up in the AC's activity ------------------------------------
async def test_commands_to_an_ac_are_written_to_its_activity(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    _, c, log = await cold_morning_zone(hass, freezer)
    entries = async_capture_events(hass, "logbook_entry")
    start = c.data.recommended_start
    assert start is not None
    freezer.move_to(start + timedelta(minutes=1))
    sensors(hass)
    await tick(hass, freezer, 2)
    assert commands(log, LIVING)  # the warm-up started and commanded the unit

    mine = [e.data for e in entries if e.data["entity_id"] == LIVING]
    assert mine, "no activity entry for the unit"
    assert all(e["domain"] == "predictive_heating" and e["name"] == "Predictive Heating (Living area)" for e in mine)
    messages = [e["message"] for e in mine]
    assert any(m.startswith("set the temperature") and m.endswith("°C") for m in messages)
    assert len(mine) == len(commands(log, LIVING))  # one entry per command, no more


async def test_a_unit_already_at_the_wanted_values_is_not_commanded_or_logged(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    _, c, log = await cold_morning_zone(hass, freezer)
    entries = async_capture_events(hass, "logbook_entry")
    start = c.data.recommended_start
    assert start is not None
    freezer.move_to(start + timedelta(minutes=1))
    sensors(hass)
    await tick(hass, freezer, 2)
    assert c.run is not None
    sent, logged = len(log), len(entries)
    await tick(hass, freezer, 2)  # a later poll of the same run: the units already have the values
    await tick(hass, freezer, 2)
    assert len(log) == sent and len(entries) == logged


async def test_a_refused_command_is_written_to_the_activity_as_failed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=20.0)
    log = fake_acs(hass, fail_for=LIVING)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    entries = async_capture_events(hass, "logbook_entry")
    assert await c._call("set_temperature", LIVING, temperature=18.0) is False
    assert not log
    assert [e.data["message"] for e in entries] == ["could not set the temperature from 18 to 18 °C"]
