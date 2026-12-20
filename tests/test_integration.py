"""Home Assistant level tests: flow, entities, observe/control, restart."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (  # pyright: ignore[reportMissingTypeStubs]
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.predictive_heating import PredictiveHeatingConfigEntry
from custom_components.predictive_heating.const import DOMAIN
from custom_components.predictive_heating.coordinator import PredictiveHeatingCoordinator
from custom_components.predictive_heating.core.models import ConstantRate
from homeassistant.components.recorder.core import Recorder
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .helpers import approx, get_state, start_flow, start_options_flow, submit_flow, submit_options


@pytest.fixture(autouse=True)
def _integration_env(recorder_mock: Recorder, enable_custom_integrations: None, freezer: FrozenDateTimeFactory) -> None:
    """The recorder must exist before ``hass``; the clock is fixed before any state is set."""
    freezer.move_to("2026-12-21T06:00:00+02:00")  # Monday, 70 minutes before the deadline


LIVING = "climate.living"
DINING = "climate.dining"
S_LIVING = "sensor.living_return"
S_DINING = "sensor.dining_return"
S_OUT = "sensor.outside"

CONFIG: dict[str, Any] = {
    "name": "Living area",
    "after_reached": "hold_target",
    "climates": [LIVING, DINING],
    "indoor_sensors": [S_LIVING, S_DINING],
    "outdoor_sensor": [S_OUT],
    "zone_method": "mean",
    "weekdays": ["mon", "tue", "wed", "thu", "fri"],
    "heating_gap": 0.5,
}


def set_climate(
    hass: HomeAssistant, entity: str, mode: str = "off", setpoint: float = 18, temp: float = 17, fan: str = "quiet"
) -> None:
    hass.states.async_set(
        entity,
        mode,
        {
            "hvac_modes": ["off", "heat_cool", "cool", "heat", "fan_only", "dry"],
            "fan_modes": ["auto", "low", "medium", "high", "quiet"],
            "temperature": setpoint,
            "current_temperature": temp,
            "fan_mode": fan,
        },
    )


def set_house(hass: HomeAssistant, zone: float = 15.0, out: float = 0.0, mode: str = "heat") -> None:
    set_climate(hass, LIVING, mode, 18, zone)
    set_climate(hass, DINING, mode, 18, zone)
    hass.states.async_set(S_LIVING, str(zone), {"device_class": "temperature"})
    hass.states.async_set(S_DINING, str(zone), {"device_class": "temperature"})
    hass.states.async_set(S_OUT, str(out), {"device_class": "temperature"})


async def setup(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, options: dict[str, Any] | None = None
) -> PredictiveHeatingConfigEntry:
    await hass.config.async_set_time_zone("Europe/Sofia")
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG, options=options or {}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return cast(PredictiveHeatingConfigEntry, entry)


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    registry = er.async_get(hass)
    for entry in registry.entities.values():
        if entry.platform == DOMAIN and entry.domain == platform and entry.unique_id.endswith(f"_{key}"):
            return entry.entity_id
    raise AssertionError(f"{platform}.{key} not found")


def last_outcome(c: PredictiveHeatingCoordinator) -> dict[str, Any]:
    outcome = c.engine.outcomes.last
    assert outcome is not None
    return outcome


async def control_all(c: PredictiveHeatingCoordinator) -> None:
    for unit in c.climates:
        await c.async_set_unit_mode(unit, "control")


async def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int = 2) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


# --- config flow --------------------------------------------------------------
async def test_config_flow_zones(hass: HomeAssistant) -> None:
    result = await start_flow(hass, DOMAIN)
    assert result["type"] == "form"

    bad = await submit_flow(hass, result["flow_id"], {**CONFIG, "climates": []})
    assert bad["errors"] == {"climates": "no_climates"}

    done = await submit_flow(hass, result["flow_id"], CONFIG)
    assert done["type"] == "create_entry" and done["title"] == "Living area"
    assert "season_entity" not in done["data"]  # optional values are absent, not empty

    # a second zone is allowed ...
    second = await start_flow(hass, DOMAIN)
    other = {**CONFIG, "name": "Bedroom", "climates": ["climate.bedroom"], "indoor_sensors": ["sensor.bed"]}
    ok = await submit_flow(hass, second["flow_id"], other)
    assert ok["type"] == "create_entry"
    # ... but an AC unit cannot be in two zones
    third = await start_flow(hass, DOMAIN)
    clash = await submit_flow(hass, third["flow_id"], {**CONFIG, "name": "Clash", "climates": [LIVING]})
    assert clash["errors"] == {"climates": "unit_in_other_zone"}


# --- observe mode ---------------------------------------------------------------
async def test_entities_and_observe_mode_never_commands(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    calls = [async_mock_service(hass, "climate", s) for s in ("set_hvac_mode", "set_temperature", "set_fan_mode")]
    await setup(hass, freezer)

    assert get_state(hass, entity_id(hass, "sensor", "zone_temperature")).state == "15.0"
    status = get_state(hass, entity_id(hass, "sensor", "status"))
    assert status.state in ("start_now", "deadline_at_risk", "unreachable")
    for unit in (LIVING, DINING):
        assert get_state(hass, entity_id(hass, "select", f"{unit}_unit_mode")).state == "observe"
    assert get_state(hass, entity_id(hass, "binary_sensor", "deadline_at_risk")).state == "on"
    assert get_state(hass, entity_id(hass, "sensor", "next_deadline")).state.startswith("2026-12-21T05:10")
    summary = get_state(hass, entity_id(hass, "sensor", "summary")).state
    assert "Living area" in summary and "07:10" in summary and "observe only" in summary

    await tick(hass, freezer)
    assert all(not c for c in calls)  # observation only: nothing was switched
    assert get_state(hass, entity_id(hass, "binary_sensor", "heating_run")).state == "off"


async def test_unavailable_sensors_degrade_but_recommendation_continues(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=20.0)
    hass.states.async_set(S_LIVING, "unavailable")
    hass.states.async_set(S_OUT, "unknown")
    await setup(hass, freezer)

    status = get_state(hass, entity_id(hass, "sensor", "status"))
    # one of two zone sensors and the outdoor sensor are gone: still a recommendation
    assert status.state not in ("no_data", "unknown", "unavailable")
    problems = status.attributes["problems"]
    assert f"indoor_unavailable:{S_LIVING}" in problems
    assert "outdoor_assumed" in problems and "outdoor_unavailable" in problems
    assert status.attributes["outdoor_source"] == "assumed"
    assert get_state(hass, entity_id(hass, "sensor", "zone_temperature")).state == "20.0"
    assert get_state(hass, entity_id(hass, "binary_sensor", "data_problem")).state == "on"


async def test_all_zone_sensors_down_falls_back_to_the_ac_units(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=19.0)
    hass.states.async_set(S_LIVING, "unavailable")
    hass.states.async_set(S_DINING, "unavailable")
    await setup(hass, freezer)
    status = get_state(hass, entity_id(hass, "sensor", "status"))
    assert status.state not in ("no_data", "unknown")
    assert status.attributes["zone_temperature_source"] == "units"
    assert "zone_temperature_from_units" in status.attributes["problems"]
    assert get_state(hass, entity_id(hass, "sensor", "zone_temperature")).state == "19.0"

    # and with the ACs unavailable too there is honestly nothing to recommend with
    for unit in (LIVING, DINING):
        hass.states.async_set(unit, "unavailable")
    c = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    await c.async_refresh()
    assert get_state(hass, entity_id(hass, "sensor", "status")).state == "no_data"


async def test_unavailable_ac_unit_is_dropped_from_the_plan_dynamically(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=18.0)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    both = {u.entity_id: u for u in c.data.units}
    assert both[LIVING].role == "in_plan" or both[DINING].role == "in_plan"

    hass.states.async_set(DINING, "unavailable")
    await c.async_refresh()
    units = {u.entity_id: u for u in c.data.units}
    assert units[DINING].role == "unavailable" and units[DINING].activity == "unavailable"
    assert units[DINING].planned_start is None
    assert c.data.plan is not None and c.data.plan.status != "no_units"  # the other unit still plans
    assert all(cand.units == (0,) for cand in c.data.plan.candidates)

    # it comes back by itself
    set_climate(hass, DINING, "off", 18, 18.0)
    await c.async_refresh()
    assert {u.entity_id: u.role for u in c.data.units}[DINING] != "unavailable"


async def test_each_ac_has_its_own_controller_mode(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data

    # only the dining AC is allowed to be commanded; the living AC is observe-only
    await c.async_set_unit_mode(DINING, "control")
    assert c.run is not None and c.run["units"] == [1]
    assert {call.data["entity_id"] for call in temp} == {DINING}
    assert not mode
    units = {u.entity_id: u for u in c.data.units}
    assert units[DINING].controlled and not units[LIVING].controlled

    # a disabled unit is ignored by the plan completely
    await c.async_cancel_run()
    await c.async_set_unit_mode(LIVING, "disabled")
    units = {u.entity_id: u for u in c.data.units}
    assert units[LIVING].role == "disabled" and units[LIVING].planned_start is None
    assert c.data.plan is not None
    assert all(LIVING not in [c.climates[i] for i in cand.units] for cand in c.data.plan.candidates)


async def test_unit_model_overrides_the_zone_default(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=18.0)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await c.async_set_setting("model", "lumped_rc")
    assert {u.entity_id: u.model_key for u in c.data.units} == {LIVING: "lumped_rc", DINING: "lumped_rc"}
    await c.async_set_unit_model(DINING, "constant_rate")
    models = {u.entity_id: (u.model_key, u.model_choice) for u in c.data.units}
    assert models[LIVING] == ("lumped_rc", "default")  # follows the zone default
    assert models[DINING] == ("constant_rate", "constant_rate")  # the override wins
    # the zone default changing does not touch an overridden unit
    await c.async_set_setting("model", "per_unit_rc")
    models = {u.entity_id: u.model_key for u in c.data.units}
    assert models == {LIVING: "per_unit_rc", DINING: "constant_rate"}
    with pytest.raises(ValueError):
        await c.async_set_unit_model(DINING, "no_such_model")
    # the choice is persisted
    assert c._payload()["settings"]["unit_models"] == {DINING: "constant_rate"}


async def test_unit_entities_show_state_and_start_in_local_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_climate(hass, LIVING, "heat", 25, 19.0, fan="low")
    set_climate(hass, DINING, "off", 18, 19.0)
    hass.states.async_set(S_LIVING, "19.0")
    hass.states.async_set(S_DINING, "19.0")
    hass.states.async_set(S_OUT, "4.0")
    entry = await setup(hass, freezer)

    state = get_state(hass, entity_id(hass, "sensor", f"{LIVING}_unit_state"))
    assert state.state == "heating"  # setpoint 25, room 19: full output
    assert state.attributes["setpoint"] == 25 and state.attributes["fan_mode"] == "low"
    assert get_state(hass, entity_id(hass, "sensor", f"{DINING}_unit_state")).state == "off"

    from custom_components.predictive_heating.diagnostics import async_get_config_entry_diagnostics

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["timezone"] == "Europe/Sofia"
    assert diag["deadline"] == "2026-12-21 07:10 EET"
    ac = {u["entity_id"]: u for u in diag["ac_units"]}
    assert set(ac) == {LIVING, DINING}
    planned = [u for u in ac.values() if u["start_in_plan"]]
    # every planned time is rendered in the Home Assistant time zone, before the deadline
    for u in planned + [u for u in ac.values() if u["start_if_alone"]]:
        stamp = u["start_in_plan"] or u["start_if_alone"]
        assert stamp.endswith("EET") and stamp <= "2026-12-21 07:10 EET"
    assert diag["summary"] and "plan" in diag


async def test_hold_target_after_reached_and_keep_setpoint_option(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    for after, expected in (("hold_target", 23.0), ("keep_setpoint", None)):
        set_house(hass, zone=15.0)
        async_mock_service(hass, "climate", "set_hvac_mode")
        temp = async_mock_service(hass, "climate", "set_temperature")
        async_mock_service(hass, "climate", "set_fan_mode")
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(entry.entry_id)
        entry = await setup(hass, freezer, {"after_reached": after})
        c = entry.runtime_data
        await control_all(c)
        assert c.run is not None
        assert all(call.data["temperature"] == 25.0 for call in temp)  # warm-up setpoint
        for unit in c.climates:
            set_climate(hass, unit, "heat", 25, 23.0, fan="low")
        hass.states.async_set(S_LIVING, "23.0")
        hass.states.async_set(S_DINING, "23.0")
        temp.clear()
        await tick(hass, freezer)
        assert c.run is None
        if expected is None:
            assert not temp
        else:
            assert {call.data["temperature"] for call in temp} == {expected}


async def test_two_zones_are_independent(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    set_climate(hass, "climate.bedroom", "off", 18, 21.0)
    hass.states.async_set("sensor.bed", "21.0", {"device_class": "temperature"})
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    living = await setup(hass, freezer)
    bedroom = MockConfigEntry(
        domain=DOMAIN,
        title="Bedroom",
        data={
            **CONFIG,
            "name": "Bedroom",
            "climates": ["climate.bedroom"],
            "indoor_sensors": ["sensor.bed"],
            "outdoor_sensor": S_OUT,
        },
    )
    bedroom.add_to_hass(hass)
    assert await hass.config_entries.async_setup(bedroom.entry_id)
    await hass.async_block_till_done()
    a, b = living.runtime_data, bedroom.runtime_data
    assert a is not b and a.zone_name == "Living area" and b.zone_name == "Bedroom"
    assert a.data.zone_temp == 15.0 and b.data.zone_temp == 21.0
    await control_all(a)
    assert a.run is not None and b.run is None  # controlling one zone leaves the other alone
    assert b.engine is not a.engine
    assert "Bedroom" in b.data.summary and "Living area" in a.data.summary


async def test_sensor_dropout_does_not_create_a_fake_learning_window(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=20.0)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    for _ in range(3):
        await tick(hass, freezer)
    assert c.engine.builder.open_minutes > 0
    hass.states.async_set(S_DINING, "unavailable")  # the zone temperature jumps to a different mix
    await c.async_refresh()
    assert c.engine.builder.open_minutes == 0  # the window ended instead of learning a jump


async def test_settings_are_entities_and_persist(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass)
    entry = await setup(hass, freezer)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id(hass, "number", "target_temperature"), "value": 21.5},
        blocking=True,
    )
    await hass.services.async_call(
        "time",
        "set_value",
        {"entity_id": entity_id(hass, "time", "deadline_time"), "time": "06:30:00"},
        blocking=True,
    )
    c = entry.runtime_data
    assert c.settings["target"] == 21.5 and c.settings["deadline"] == "06:30"
    stored = c._payload()
    assert stored["settings"]["target"] == 21.5


# --- control mode ------------------------------------------------------------------
async def test_control_starts_and_finishes_with_quiet_fan(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    temp = async_mock_service(hass, "climate", "set_temperature")
    fan = async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data

    for unit in (LIVING, DINING):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": entity_id(hass, "select", f"{unit}_unit_mode"), "option": "control"},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert c.run is not None
    assert get_state(hass, entity_id(hass, "binary_sensor", "heating_run")).state == "on"
    commanded = {call.data["entity_id"] for call in temp}
    assert commanded <= {LIVING, DINING} and commanded  # only configured units
    assert not mode  # the power state / hvac mode is never touched
    assert all(call.data["temperature"] == 25.0 for call in temp)
    assert all(call.data["fan_mode"] == "low" for call in fan)

    # the units are on; room reaches the target -> fan goes quiet and the run ends
    set_house(hass, zone=23.0, mode="heat")
    assert c.run is not None
    for unit in cast("list[int]", c.run["units"]):
        set_climate(hass, c.climates[unit], "heat", 25, 23.0, fan="low")
    fan.clear()
    await tick(hass, freezer)
    assert c.run is None
    assert {call.data["fan_mode"] for call in fan} == {"quiet"}
    assert last_outcome(c)["result"] == "reached"
    assert c.completed_deadline is not None

    # one run per deadline: a drop right afterwards does not restart it
    set_house(hass, zone=15.0, mode="heat")
    await tick(hass, freezer)
    assert c.run is None


async def test_inhibit_entity_blocks_start_and_aborts(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    hass.states.async_set("input_boolean.setback", "on")
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer, {"inhibit_entity": "input_boolean.setback"})
    c = entry.runtime_data
    await control_all(c)
    assert c.run is None  # house empty / setback: no heating

    hass.states.async_set("input_boolean.setback", "off")
    await tick(hass, freezer)
    assert c.run is not None

    hass.states.async_set("input_boolean.setback", "on")
    await tick(hass, freezer)
    assert c.run is None
    assert last_outcome(c)["result"] == "aborted"


async def test_not_winter_blocks_control(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    hass.states.async_set("sensor.tariff", "1", {"season": "summer"})
    async_mock_service(hass, "climate", "set_hvac_mode")
    entry = await setup(hass, freezer, {"season_entity": "sensor.tariff", "season_attribute": "season"})
    await control_all(entry.runtime_data)
    assert entry.runtime_data.run is None
    assert get_state(hass, entity_id(hass, "sensor", "status")).state == "not_winter"


async def test_service_failure_is_recorded_and_retried(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    from homeassistant.exceptions import HomeAssistantError

    set_house(hass, zone=15.0)

    async def boom(call: ServiceCall) -> None:
        raise HomeAssistantError("device offline")

    hass.services.async_register("climate", "set_temperature", boom)  # pyright: ignore[reportUnknownMemberType]
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    assert c.run is not None  # a failing unit does not kill the run
    assert any(d["event"] == "error" for d in c.decisions)
    await tick(hass, freezer)
    await tick(hass, freezer)
    assert c.run["retries"] == 2  # retried a limited number of times, then left alone
    await tick(hass, freezer)
    assert c.run["retries"] == 2


# --- restart safety ---------------------------------------------------------------------
async def test_restart_resumes_run_and_keeps_learning(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    assert c.run is not None
    c.engine.windows_seen = 42
    payload = c._payload()

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    async def load(self: Any) -> dict[str, Any]:
        return payload

    freezer.tick(timedelta(minutes=3))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("homeassistant.helpers.storage.Store.async_load", load)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    c2 = entry.runtime_data
    assert isinstance(c2, PredictiveHeatingCoordinator) and c2 is not c
    assert c2.run is not None and c2.run["reason"] == "schedule"
    assert c2.engine.windows_seen >= 42
    assert c2.unit_mode(LIVING) == "control"


async def test_heat_now_service_and_cancel(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=19.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await hass.services.async_call(DOMAIN, "heat_now", blocking=True)
    await hass.async_block_till_done()
    assert c.run is None and not temp  # units in observe mode are never commanded, not even manually
    await c.async_set_setting("schedule_enabled", False)  # so only Heat now can start a run
    await c.async_set_unit_mode(DINING, "control")
    await hass.services.async_call(DOMAIN, "heat_now", blocking=True)
    await hass.async_block_till_done()
    assert c.run and c.run["reason"] == "manual" and c.run["units"] == [1]
    assert {call.data["entity_id"] for call in temp} == {DINING}
    assert not mode
    await hass.services.async_call(DOMAIN, "cancel_run", blocking=True)
    await hass.async_block_till_done()
    assert c.run is None


async def test_model_reset_and_select(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await c.async_set_setting("model", "constant_rate")
    assert c.engine.active_key == "constant_rate"
    constant = cast(ConstantRate, c.engine.models["constant_rate"])
    constant.heating_rate = 0.5
    await hass.services.async_call(DOMAIN, "reset_model", {"model": "constant_rate"}, blocking=True)
    assert constant.heating_rate == approx(0.09)


async def test_history_conversion_teaches_the_models(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    from homeassistant.core import State

    set_house(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    before = c.engine.windows_seen
    end = dt_util.utcnow()
    start = end - timedelta(hours=12)

    history: dict[str, list[State]] = {S_OUT: [State(S_OUT, "3.0", {}, start, start)]}
    temp = 18.0
    for entity in (S_LIVING, S_DINING):
        history[entity] = []
    for unit in (LIVING, DINING):
        history[unit] = []
    # one hour heating (units on, +0.06 C/min), then one hour off (cooling)
    for minute in range(0, 12 * 60, 5):
        ts = start + timedelta(minutes=minute)
        heating = (minute // 60) % 2 == 0
        temp += 0.3 if heating else -0.1
        for sensor in (S_LIVING, S_DINING):
            history[sensor].append(State(sensor, f"{temp:.2f}", {}, ts, ts))
        for unit in (LIVING, DINING):
            attrs = {"temperature": 27.0, "current_temperature": round(temp, 2)}
            history[unit].append(State(unit, "heat" if heating else "off", attrs, ts, ts))
    # junk in the history must be skipped, not fatal
    history[S_LIVING].append(State(S_LIVING, "unavailable", {}, end, end))
    history[LIVING].append(State(LIVING, "unknown", {}, end, end))

    samples = c._history_to_samples(history, start, end)
    assert samples and any(s.valid for s in samples)
    assert any(s.heating == (1.0, 1.0) for s in samples)
    assert any(s.heating == (0.0, 0.0) for s in samples)

    learned = c.engine.ingest_many(samples)
    assert learned >= 4 and c.engine.windows_seen == before + learned


# --- the component never powers a unit on or off ------------------------------------------
async def test_never_changes_power_or_hvac_mode(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    turn_on = async_mock_service(hass, "climate", "turn_on")
    turn_off = async_mock_service(hass, "climate", "turn_off")
    temp = async_mock_service(hass, "climate", "set_temperature")
    fan = async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    assert c.run is not None and temp and fan  # setpoint and fan are written ...
    for unit in c.climates:
        set_climate(hass, unit, "heat", 25, 23.0, fan="low")
    hass.states.async_set(S_LIVING, "23.0")
    hass.states.async_set(S_DINING, "23.0")
    await tick(hass, freezer)
    assert c.run is None
    assert not mode and not turn_on and not turn_off  # ... but never the power state or mode

    from custom_components.predictive_heating.coordinator import ALLOWED_SERVICES

    assert ALLOWED_SERVICES == {"set_temperature", "set_fan_mode"}
    with pytest.raises(ValueError):
        await c._call("set_hvac_mode", LIVING, hvac_mode="heat")


async def test_units_that_are_off_are_left_off_and_not_planned(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    set_climate(hass, DINING, "off", 18, 15.0, fan="auto")  # the user switched it off
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    temp = async_mock_service(hass, "climate", "set_temperature")
    fan = async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    units = {u.entity_id: u for u in c.data.units}
    assert units[DINING].role == "not_on" and units[DINING].planned_start is None
    assert c.data.plan is not None
    assert all(cand.units == (0,) for cand in c.data.plan.candidates)

    await control_all(c)
    assert c.run is not None and c.run["units"] == [0]
    assert {call.data["entity_id"] for call in temp} == {LIVING}
    assert {call.data["entity_id"] for call in fan} == {LIVING}
    assert not mode

    # a unit in a non-heating mode is also left alone
    set_climate(hass, DINING, "cool", 22, 15.0)
    await tick(hass, freezer)
    assert {u.entity_id: u.role for u in c.data.units}[DINING] == "not_on"
    assert all(call.data["entity_id"] == LIVING for call in temp + fan)


async def test_unit_switched_off_mid_run_is_not_turned_back_on(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    assert c.run is not None
    set_climate(hass, LIVING, "off", 25, 16.0)  # the user switches it off during the run
    temp.clear()
    for _ in range(3):
        await tick(hass, freezer)
    assert not mode and all(call.data["entity_id"] != LIVING for call in temp)
    assert {u.entity_id: u.role for u in c.data.units}[LIVING] == "not_on"


# --- services: target, deadline, setback, return ----------------------------------------------
from homeassistant.exceptions import ServiceValidationError  # noqa: E402


async def test_set_target_and_set_deadline_services(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await hass.services.async_call(DOMAIN, "set_target", {"temperature": 21.5}, blocking=True)
    assert c.settings["target"] == 21.5
    await hass.services.async_call(DOMAIN, "set_deadline", {"time": "06:45:00"}, blocking=True)
    assert c.settings["deadline"] == "06:45"
    assert get_state(hass, entity_id(hass, "time", "deadline_time")).state == "06:45:00"
    assert c.data.deadline is not None and c.data.deadline.strftime("%H:%M") == "06:45"
    # addressed by zone name; unknown zones are an error, not silence
    await hass.services.async_call(DOMAIN, "set_target", {"temperature": 22, "zone": "Living area"}, blocking=True)
    assert c.settings["target"] == 22
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_target", {"temperature": 22, "zone": "Nope"}, blocking=True)
    # out-of-range values and an empty set_deadline are rejected
    import probatio as vol

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "set_target", {"temperature": 40}, blocking=True)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "set_deadline", {}, blocking=True)


async def test_setback_lowers_setpoint_and_fan_but_never_power(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=22.0)
    set_climate(hass, LIVING, "heat", 25, 22.0, fan="low")
    set_climate(hass, DINING, "off", 18, 22.0, fan="auto")
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    off = async_mock_service(hass, "climate", "turn_off")
    temp = async_mock_service(hass, "climate", "set_temperature")
    fan = async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)

    await hass.services.async_call(DOMAIN, "setback", blocking=True)
    assert c.setback_active
    assert [(x.data["entity_id"], x.data["temperature"]) for x in temp] == [(LIVING, 18.0)]
    assert [(x.data["entity_id"], x.data["fan_mode"]) for x in fan] == [(LIVING, "quiet")]
    assert not mode and not off  # the off unit stays off, nothing is powered
    assert get_state(hass, entity_id(hass, "switch", "setback")).state == "on"
    assert get_state(hass, entity_id(hass, "sensor", "status")).state == "setback"

    # the setback temperature is a setting and a parameter
    temp.clear()
    set_climate(hass, LIVING, "heat", 18, 22.0, fan="quiet")
    await hass.services.async_call(DOMAIN, "setback", {"temperature": 20}, blocking=True)
    assert [x.data["temperature"] for x in temp] == [20.0]


async def test_setback_only_touches_controlled_units(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=22.0)
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    await setup(hass, freezer)  # both units default to observe
    await hass.services.async_call(DOMAIN, "setback", blocking=True)
    assert not temp  # observe means observe


async def test_setback_pauses_the_weekday_schedule_and_end_setback_resumes_it(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    assert c.run is not None  # house occupied: the morning warm-up starts
    await hass.services.async_call(DOMAIN, "setback", blocking=True)
    assert c.run is None and last_outcome(c)["result"] == "aborted"
    await tick(hass, freezer)
    assert c.run is None  # empty house: no scheduled warm-up
    await hass.services.async_call(DOMAIN, "end_setback", blocking=True)
    assert not c.setback_active
    await tick(hass, freezer)
    assert c.run is not None  # back to the schedule


async def test_one_off_return_deadline_warms_up_during_setback(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=18.0)
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)  # Monday 06:00, schedule deadline 07:10
    c = entry.runtime_data
    await control_all(c)
    await c.async_cancel_run()
    await hass.services.async_call(DOMAIN, "setback", blocking=True)
    assert c.setback_active and c.run is None

    # somebody is coming home in 25 minutes: a one-off deadline ends the setback and plans the warm-up
    arrival = dt_util.now() + timedelta(minutes=25)
    await hass.services.async_call(DOMAIN, "set_deadline", {"at": arrival.isoformat()}, blocking=True)
    assert not c.setback_active
    assert c.data.one_off and c.data.deadline is not None
    assert abs((c.data.deadline - arrival).total_seconds()) < 1
    assert c.run is not None and c.run["reason"] == "schedule"  # 25 minutes is too short: start now
    assert get_state(hass, entity_id(hass, "sensor", "next_deadline")).attributes["one_off"] is True
    assert c.data.status == "heating"

    # while a return is pending, a (heartbeat) setback must not undo it
    temp.clear()
    assert await c.async_setback() is False
    assert c.run is not None and not temp

    # the arrival goes away again: cancel the return, then the setback applies
    await hass.services.async_call(DOMAIN, "clear_one_off_deadline", blocking=True)
    assert c.deadline_once is None
    assert await c.async_setback() is True and c.run is None


async def test_one_off_deadline_without_heating_still_ends_at_the_target(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=24.0)  # already warm
    set_climate(hass, LIVING, "heat", 18, 24.0, fan="quiet")
    set_climate(hass, DINING, "heat", 18, 24.0, fan="quiet")
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    await hass.services.async_call(DOMAIN, "setback", blocking=True)
    arrival = dt_util.now() + timedelta(minutes=20)
    temp.clear()
    await hass.services.async_call(DOMAIN, "set_deadline", {"at": arrival.isoformat()}, blocking=True)
    assert c.run is None and c.deadline_once is not None  # nothing to heat, the deadline is kept
    await tick(hass, freezer, 25)  # the deadline passes
    # the units are left at the target instead of staying at the setback temperature
    assert {x.data["temperature"] for x in temp} == {23.0}
    assert c.deadline_once is None


async def test_schedule_switch_off_keeps_measuring_but_applies_nothing(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    temp = async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id(hass, "switch", "schedule")}, blocking=True
    )
    await control_all(c)
    # the recommendation still uses the deadline time and the zone target; the sensors stay available
    assert c.data.deadline is not None and c.data.status != "no_deadline"
    assert c.data.plan is not None and c.data.recommended_start is not None
    for key in ("heating_duration", "recommended_start", "next_deadline", "predicted_temperature"):
        state = get_state(hass, entity_id(hass, "sensor", key))
        assert state is not None and state.state not in ("unavailable", "unknown"), key
    assert "Schedule is off" in c.data.summary
    # ... but nothing is applied, even at the planned start
    freezer.move_to("2026-12-21T05:30:00+02:00")
    await c.async_refresh()
    await tick(hass, freezer, 40)
    assert c.run is None and not temp
    # a one-off (return) deadline is still applied
    await c.async_set_deadline(once=dt_util.now() + timedelta(minutes=30))
    assert c.run is not None
    # switching the schedule back on applies the recurring deadline again
    await c.async_cancel_run()
    await c.async_clear_one_off()
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id(hass, "switch", "schedule")}, blocking=True
    )
    await c.async_refresh()
    assert c.run is not None


async def test_selected_days_decide_the_recurring_deadline(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    entry = await setup(hass, freezer)
    first = entry.runtime_data.data.deadline
    assert first is not None and first.weekday() == 0  # Monday 07:10
    # Tuesday and Thursday only, chosen in the options (the zone reloads)
    hass.config_entries.async_update_entry(entry, options={"weekdays": ["tue", "thu"]})
    await hass.async_block_till_done()
    c = entry.runtime_data
    assert c.data.deadline is not None
    assert c.weekdays == {1, 3} and c.data.deadline.weekday() == 1
    # no day selected: no recurring deadline (not "every day")
    hass.config_entries.async_update_entry(entry, options={"weekdays": []})
    await hass.async_block_till_done()
    c = entry.runtime_data
    assert c.data.deadline is None and c.data.status == "no_deadline"


async def test_set_schedule_days_service_and_options_validation(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    from homeassistant.exceptions import ServiceValidationError

    set_house(hass, zone=15.0)
    entry = await setup(hass, freezer)
    # full names, short names and any case work
    await hass.services.async_call(DOMAIN, "set_schedule_days", {"days": ["Tuesday", "thu", "SAT"]}, blocking=True)
    await hass.async_block_till_done()
    assert entry.options["weekdays"] == ["tue", "thu", "sat"]
    assert entry.runtime_data.weekdays == {1, 3, 5}
    # a wrong day is an error and changes nothing
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "set_schedule_days", {"days": ["Mon", "DSDsadas"]}, blocking=True)
    assert entry.options["weekdays"] == ["tue", "thu", "sat"]
    # the options dialog normalises typed days and rejects wrong ones
    flow = await start_options_flow(hass, entry.entry_id)
    base = {**CONFIG}
    bad = await submit_options(hass, flow["flow_id"], {**base, "weekdays": ["Mon", "DSDsadas"]})
    assert bad["errors"] == {"weekdays": "invalid_day"}
    none = await submit_options(hass, flow["flow_id"], {**base, "weekdays": []})
    assert none["errors"] == {"weekdays": "no_days"}
    ok = await submit_options(hass, flow["flow_id"], {**base, "weekdays": ["Monday", "fri"]})
    assert ok["type"] == "create_entry" and ok["data"]["weekdays"] == ["mon", "fri"]


async def test_heat_now_ends_the_setback_even_when_no_unit_is_on(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await control_all(c)
    await c.async_setback()
    assert c.setback_active
    for unit in c.climates:  # every AC is switched off during the day
        set_climate(hass, unit, "off", 18, 20.0)
    await c.async_refresh()
    await c.async_heat_now()  # somebody comes home: nothing to heat, but the setback must end
    assert c.run is None and not c.setback_active
    assert c.data.status != "setback"


async def test_the_thermostat_floor_removes_phantom_morning_runs(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    # the living AC holds 27 C and the room is 24 C: no heating is needed, whatever the weather does
    set_climate(hass, LIVING, "heat", 27, 26.8, fan="quiet")
    set_climate(hass, DINING, "off", 18, 24.0)
    hass.states.async_set(S_LIVING, "24.0")
    hass.states.async_set(S_DINING, "24.0")
    hass.states.async_set(S_OUT, "0.0")
    freezer.move_to("2026-12-21T00:00:00+02:00")  # 7 hours before the deadline
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    assert c.data.status == "no_heating_needed"
    # the same room with the AC at a setback setpoint does need the morning warm-up
    set_climate(hass, LIVING, "heat", 18, 24.0, fan="quiet")
    await c.async_refresh()
    assert c.data.status in ("waiting", "start_now", "deadline_at_risk")
