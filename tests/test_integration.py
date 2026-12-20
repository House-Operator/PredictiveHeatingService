"""Home Assistant level tests: flow, entities, observe/control, restart."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.predictive_heating.const import DOMAIN

@pytest.fixture(autouse=True)
def _integration_env(recorder_mock, enable_custom_integrations, freezer):
    """The recorder must exist before ``hass``; the clock is fixed before any state is set."""
    freezer.move_to("2026-12-21T06:00:00+02:00")  # Monday, 70 minutes before the deadline
    yield


LIVING = "climate.living"
DINING = "climate.dining"
S_LIVING = "sensor.living_return"
S_DINING = "sensor.dining_return"
S_OUT = "sensor.outside"

CONFIG = {
    "climates": [LIVING, DINING],
    "indoor_sensors": [S_LIVING, S_DINING],
    "outdoor_sensor": S_OUT,
    "zone_method": "mean",
    "weekdays": ["mon", "tue", "wed", "thu", "fri"],
    "heating_gap": 0.5,
}


def set_climate(hass: HomeAssistant, entity: str, mode="off", setpoint=18, temp=17, fan="quiet"):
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


def set_house(hass: HomeAssistant, zone=15.0, out=0.0, mode="off"):
    set_climate(hass, LIVING, mode, 18, zone)
    set_climate(hass, DINING, mode, 18, zone)
    hass.states.async_set(S_LIVING, str(zone), {"device_class": "temperature"})
    hass.states.async_set(S_DINING, str(zone), {"device_class": "temperature"})
    hass.states.async_set(S_OUT, str(out), {"device_class": "temperature"})


async def setup(hass: HomeAssistant, freezer, options: dict[str, Any] | None = None):
    await hass.config.async_set_time_zone("Europe/Sofia")
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG, options=options or {}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    registry = er.async_get(hass)
    for entry in registry.entities.values():
        if entry.platform == DOMAIN and entry.domain == platform and entry.unique_id.endswith(f"_{key}"):
            return entry.entity_id
    raise AssertionError(f"{platform}.{key} not found")


async def tick(hass: HomeAssistant, freezer, minutes: int = 2) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


# --- config flow --------------------------------------------------------------
async def test_config_flow(recorder_mock, hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form"

    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**CONFIG, "climates": []}
    )
    assert bad["errors"] == {"climates": "no_climates"}

    done = await hass.config_entries.flow.async_configure(result["flow_id"], CONFIG)
    assert done["type"] == "create_entry"
    assert "season_entity" not in done["data"]  # optional values are absent, not empty

    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert again["type"] == "abort"


# --- observe mode ---------------------------------------------------------------
async def test_entities_and_observe_mode_never_commands(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=15.0)
    calls = [async_mock_service(hass, "climate", s) for s in ("set_hvac_mode", "set_temperature", "set_fan_mode")]
    await setup(hass, freezer)

    assert hass.states.get(entity_id(hass, "sensor", "zone_temperature")).state == "15.0"
    status = hass.states.get(entity_id(hass, "sensor", "status"))
    assert status.state in ("start_now", "deadline_at_risk", "unreachable")
    assert hass.states.get(entity_id(hass, "select", "mode")).state == "observe"
    assert hass.states.get(entity_id(hass, "binary_sensor", "deadline_at_risk")).state == "on"
    assert hass.states.get(entity_id(hass, "sensor", "next_deadline")).state.startswith("2026-12-21T05:10")

    await tick(hass, freezer)
    assert all(not c for c in calls)  # observation only: nothing was switched
    assert hass.states.get(entity_id(hass, "binary_sensor", "heating_run")).state == "off"


async def test_unavailable_sensors_are_reported_not_fatal(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=20.0)
    hass.states.async_set(S_LIVING, "unavailable")
    hass.states.async_set(S_OUT, "unknown")
    await setup(hass, freezer)

    status = hass.states.get(entity_id(hass, "sensor", "status"))
    assert status.state == "no_data"
    assert "outdoor_unavailable" in status.attributes["problems"]
    assert f"indoor_unavailable:{S_LIVING}" in status.attributes["problems"]
    assert hass.states.get(entity_id(hass, "binary_sensor", "data_problem")).state == "on"


async def test_settings_are_entities_and_persist(recorder_mock, hass, freezer) -> None:
    set_house(hass)
    entry = await setup(hass, freezer)
    await hass.services.async_call(
        "number", "set_value",
        {"entity_id": entity_id(hass, "number", "target_temperature"), "value": 21.5},
        blocking=True,
    )
    await hass.services.async_call(
        "time", "set_value",
        {"entity_id": entity_id(hass, "time", "deadline_time"), "time": "06:30:00"},
        blocking=True,
    )
    c = entry.runtime_data
    assert c.settings["target"] == 21.5 and c.settings["deadline"] == "06:30"
    stored = c._payload()
    assert stored["settings"]["target"] == 21.5


# --- control mode ------------------------------------------------------------------
async def test_control_starts_and_finishes_with_quiet_fan(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=15.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    temp = async_mock_service(hass, "climate", "set_temperature")
    fan = async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data

    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": entity_id(hass, "select", "mode"), "option": "control"}, blocking=True,
    )
    await hass.async_block_till_done()

    assert c.run is not None
    assert hass.states.get(entity_id(hass, "binary_sensor", "heating_run")).state == "on"
    commanded = {call.data["entity_id"] for call in mode}
    assert commanded <= {LIVING, DINING} and commanded  # only configured units
    assert all(call.data["hvac_mode"] == "heat" for call in mode)
    assert all(call.data["temperature"] == 25.0 for call in temp)
    assert all(call.data["fan_mode"] == "low" for call in fan)

    # the units are on; room reaches the target -> fan goes quiet and the run ends
    set_house(hass, zone=23.0, mode="heat")
    for unit in c.run["units"]:
        set_climate(hass, c.climates[unit], "heat", 25, 23.0, fan="low")
    fan.clear()
    await tick(hass, freezer)
    assert c.run is None
    assert {call.data["fan_mode"] for call in fan} == {"quiet"}
    assert c.engine.outcomes.last["result"] == "reached"
    assert c.completed_deadline is not None

    # one run per deadline: a drop right afterwards does not restart it
    set_house(hass, zone=15.0, mode="heat")
    await tick(hass, freezer)
    assert c.run is None


async def test_inhibit_entity_blocks_start_and_aborts(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=15.0)
    hass.states.async_set("input_boolean.setback", "on")
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer, {"inhibit_entity": "input_boolean.setback"})
    c = entry.runtime_data
    await c.async_set_setting("mode", "control")
    assert c.run is None  # house empty / setback: no heating

    hass.states.async_set("input_boolean.setback", "off")
    await tick(hass, freezer)
    assert c.run is not None

    hass.states.async_set("input_boolean.setback", "on")
    await tick(hass, freezer)
    assert c.run is None
    assert c.engine.outcomes.last["result"] == "aborted"


async def test_not_winter_blocks_control(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=15.0)
    hass.states.async_set("sensor.tariff", "1", {"season": "summer"})
    async_mock_service(hass, "climate", "set_hvac_mode")
    entry = await setup(hass, freezer, {"season_entity": "sensor.tariff", "season_attribute": "season"})
    await entry.runtime_data.async_set_setting("mode", "control")
    assert entry.runtime_data.run is None
    assert hass.states.get(entity_id(hass, "sensor", "status")).state == "not_winter"


async def test_service_failure_is_recorded_and_retried(recorder_mock, hass, freezer) -> None:
    from homeassistant.exceptions import HomeAssistantError

    set_house(hass, zone=15.0)

    async def boom(call):
        raise HomeAssistantError("device offline")

    hass.services.async_register("climate", "set_hvac_mode", boom)
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await c.async_set_setting("mode", "control")
    assert c.run is not None  # a failing unit does not kill the run
    assert any(d["event"] == "error" for d in c.decisions)
    await tick(hass, freezer)
    await tick(hass, freezer)
    assert c.run["retries"] == 2  # retried a limited number of times, then left alone
    await tick(hass, freezer)
    assert c.run["retries"] == 2


# --- restart safety ---------------------------------------------------------------------
async def test_restart_resumes_run_and_keeps_learning(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=15.0)
    async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await c.async_set_setting("mode", "control")
    assert c.run is not None
    c.engine.windows_seen = 42
    payload = c._payload()

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    from custom_components.predictive_heating.coordinator import PredictiveHeatingCoordinator

    async def load(self):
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
    assert c2.settings["mode"] == "control"


async def test_heat_now_service_and_cancel(recorder_mock, hass, freezer) -> None:
    set_house(hass, zone=19.0)
    mode = async_mock_service(hass, "climate", "set_hvac_mode")
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await hass.services.async_call(DOMAIN, "heat_now", blocking=True)
    await hass.async_block_till_done()
    assert c.run and c.run["reason"] == "manual" and len(mode) == 2  # works even in observe mode
    await hass.services.async_call(DOMAIN, "cancel_run", blocking=True)
    await hass.async_block_till_done()
    assert c.run is None


async def test_model_reset_and_select(recorder_mock, hass, freezer) -> None:
    set_house(hass)
    entry = await setup(hass, freezer)
    c = entry.runtime_data
    await c.async_set_setting("model", "constant_rate")
    assert c.engine.active_key == "constant_rate"
    c.engine.models["constant_rate"].heating_rate = 0.5
    await hass.services.async_call(DOMAIN, "reset_model", {"model": "constant_rate"}, blocking=True)
    assert c.engine.models["constant_rate"].heating_rate == pytest.approx(0.09)


async def test_history_conversion_teaches_the_models(hass, freezer) -> None:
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
