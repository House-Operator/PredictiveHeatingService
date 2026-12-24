"""Estimated savings: measured energy of the scheduled warm-ups against a fixed-start reference."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (  # pyright: ignore[reportMissingTypeStubs]
    MockConfigEntry,
    async_mock_service,
)

from custom_components.predictive_heating import PredictiveHeatingConfigEntry
from custom_components.predictive_heating.core.energy import (
    Savings,
    energy_delta,
    reference_cost,
    to_kwh,
)
from homeassistant.components.recorder.core import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .helpers import approx, get_state
from .test_integration import (
    DINING,
    LIVING,
    _integration_env,  # pyright: ignore[reportUnusedImport]  # noqa: F401  (autouse fixture)
    control_all,
    entity_id,
    last_outcome,
    set_climate,
    set_house,
    setup,
    tick,
)

PRICE = "sensor.price"
ENERGY = "sensor.living_ac_energy"


# --- the arithmetic ------------------------------------------------------------
def test_energy_units_are_converted_to_kwh() -> None:
    assert to_kwh(1500, "Wh") == 1.5 and to_kwh(2, "kWh") == 2 and to_kwh(0.002, "MWh") == 2
    assert to_kwh(5, "W") is None and to_kwh(5, None) is None


def test_energy_delta_handles_resets_and_missing_readings() -> None:
    assert energy_delta(1.0, 1.5) == 0.5
    assert energy_delta(2.5, 0.25) == 0.25  # a daily counter reset: the new reading is what was used
    assert energy_delta(None, 3.0) == 0.0 and energy_delta(1.0, None) == 0.0
    assert energy_delta(1.0, float("nan")) == 0.0 and energy_delta(1.0, -2.0) == 0.0


def test_reference_run_is_never_shorter_than_the_real_one() -> None:
    assert reference_cost(0.5, 20, 60, 0.2) == approx(0.3)  # same power, three times as long
    assert reference_cost(0.5, 90, 60, 0.2) == approx(0.1)  # a long real run is the reference: no saving


def test_savings_totals_round_trip_and_ignore_garbage() -> None:
    total = Savings()
    assert total.add(0.5, 0.075, 0.225) == approx(0.15)
    again = Savings.from_dict(total.to_dict())
    assert again.saved == approx(0.15) and again.runs == 1 and again.kwh == approx(0.5)
    for junk in (None, "x", [1], {"saved": "abc", "runs": None, "kwh": float("inf")}):
        assert Savings.from_dict(junk).saved == 0.0


# --- in a zone -----------------------------------------------------------------
def wire_energy(hass: HomeAssistant, with_sensor: bool = True) -> None:
    """The living AC and its energy counter sit on one device, as an ESPHome unit does."""
    owner = MockConfigEntry(domain="test")
    owner.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=owner.entry_id, identifiers={("test", "living")})
    registry = er.async_get(hass)
    registry.async_get_or_create("climate", "test", "living", suggested_object_id="living", device_id=device.id)
    if with_sensor:
        registry.async_get_or_create(
            "sensor",
            "test",
            "living_energy",
            suggested_object_id="living_ac_energy",
            device_id=device.id,
            original_device_class="energy",
            unit_of_measurement="kWh",
        )


def set_energy(hass: HomeAssistant, kwh: float | str) -> None:
    hass.states.async_set(
        ENERGY, str(kwh), {"device_class": "energy", "unit_of_measurement": "kWh", "state_class": "total_increasing"}
    )


def set_price(hass: HomeAssistant, price: float | str) -> None:
    hass.states.async_set(PRICE, str(price), {"unit_of_measurement": "€/kWh"})


async def start_run(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, options: dict[str, Any] | None = None
) -> PredictiveHeatingConfigEntry:
    set_house(hass, zone=15.0)
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer, {"price_entity": PRICE, "baseline_lead": 60, **(options or {})})
    await control_all(entry.runtime_data)
    assert entry.runtime_data.run is not None
    return entry


async def warm_up(hass: HomeAssistant) -> None:
    set_house(hass, zone=23.0, mode="heat")
    set_climate(hass, LIVING, "heat", 25, 23.0, fan="low")
    set_climate(hass, DINING, "heat", 25, 23.0, fan="low")


async def test_a_scheduled_run_is_measured_priced_and_compared_with_a_fixed_start(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    wire_energy(hass)
    set_energy(hass, 10.0)
    set_price(hass, 0.15)
    entry = await start_run(hass, freezer)
    c = entry.runtime_data

    set_energy(hass, 10.2)  # 0.2 kWh at 0.15
    await tick(hass, freezer)
    set_price(hass, 0.10)  # the tariff changes: what is used from now on costs less
    set_energy(hass, 10.5)  # 0.3 kWh at 0.10
    await tick(hass, freezer)
    await warm_up(hass)
    await tick(hass, freezer)

    outcome = last_outcome(c)
    assert c.run is None and outcome["result"] == "reached"
    assert outcome["energy_kwh"] == approx(0.5) and outcome["cost"] == approx(0.06)
    expected = 0.5 * max(60, outcome["minutes"]) / outcome["minutes"] * 0.15 - 0.06  # reference priced at the start
    assert outcome["estimated_saving"] == approx(expected, abs=0.002) and expected > 0

    sensor = get_state(hass, entity_id(hass, "sensor", "estimated_savings"))
    assert float(sensor.state) == approx(expected, abs=0.002)
    assert sensor.attributes["runs_counted"] == 1 and sensor.attributes["estimate"] is True
    assert sensor.attributes["measured_energy_kwh"] == approx(0.5)
    assert sensor.attributes["unit_of_measurement"] == hass.config.currency
    assert Savings.from_dict(c._payload()["savings"]).runs == 1  # kept in the store


async def test_a_counter_reset_during_the_run_does_not_lose_energy(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    wire_energy(hass)
    set_energy(hass, 4.9)
    set_price(hass, 0.2)
    c = (await start_run(hass, freezer)).runtime_data
    set_energy(hass, 5.0)  # 0.1
    await tick(hass, freezer)
    set_energy(hass, 0.3)  # midnight: the daily counter starts again, 0.3 used since
    await tick(hass, freezer)
    assert c.run is not None and c.run["energy"]["kwh"] == approx(0.4)


async def test_unavailable_readings_are_skipped_and_the_gap_is_counted_afterwards(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    wire_energy(hass)
    set_energy(hass, 1.0)
    set_price(hass, 0.2)
    c = (await start_run(hass, freezer)).runtime_data
    set_energy(hass, "unavailable")
    set_price(hass, "unavailable")  # the last known price is used
    await tick(hass, freezer)
    assert c.run is not None and c.run["energy"]["kwh"] == 0.0
    set_energy(hass, 1.4)
    await tick(hass, freezer)
    assert c.run["energy"]["kwh"] == approx(0.4) and c.run["energy"]["cost"] == approx(0.08)


async def test_a_run_without_a_price_or_energy_is_not_counted(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    wire_energy(hass)
    set_energy(hass, 1.0)
    c = (await start_run(hass, freezer)).runtime_data  # the price entity has no state at all
    set_energy(hass, 1.5)
    await tick(hass, freezer)
    await warm_up(hass)
    await tick(hass, freezer)
    assert c.run is None and "estimated_saving" not in last_outcome(c) and c.savings.runs == 0
    assert float(get_state(hass, entity_id(hass, "sensor", "estimated_savings")).state) == 0.0


async def test_ac_without_an_energy_counter_gives_no_estimate(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    wire_energy(hass, with_sensor=False)
    set_price(hass, 0.15)
    c = (await start_run(hass, freezer)).runtime_data
    await tick(hass, freezer)
    await warm_up(hass)
    await tick(hass, freezer)
    assert c.run is None and c.savings.runs == 0


async def test_a_manual_run_is_not_compared_with_a_fixed_start(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    wire_energy(hass)
    set_energy(hass, 1.0)
    set_price(hass, 0.15)
    set_house(hass, zone=19.0)
    async_mock_service(hass, "climate", "set_temperature")
    async_mock_service(hass, "climate", "set_fan_mode")
    entry = await setup(hass, freezer, {"price_entity": PRICE})
    c = entry.runtime_data
    await c.async_set_setting("schedule_enabled", False)  # the schedule is off: only a manual run can start
    await c.async_set_unit_mode(LIVING, "control")
    await c.async_heat_now()
    assert c.run is not None and c.run["reason"] == "manual"
    set_energy(hass, 1.5)
    await tick(hass, freezer)
    await warm_up(hass)
    await tick(hass, freezer)
    assert c.run is None and c.savings.runs == 0


async def test_no_price_means_no_savings_entity(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass)
    entry = await setup(hass, freezer)
    assert entry.runtime_data.price_source is None
    with pytest.raises(AssertionError):
        entity_id(hass, "sensor", "estimated_savings")
    # the savings are the only energy entity of the zone, and one per zone
    registry = er.async_get(hass)
    assert not [e for e in registry.entities.values() if e.platform == "predictive_heating" and "energy" in e.unique_id]
