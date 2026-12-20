"""Outdoor temperature and season can be an entity, a weather entity or a template."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import pytest
from freezegun.api import FrozenDateTimeFactory

from custom_components.predictive_heating.sources import is_template, to_celsius, validate_source
from homeassistant.components.recorder.core import Recorder
from homeassistant.core import HomeAssistant

from .helpers import approx, start_flow, submit_flow
from .test_integration import S_DINING, S_LIVING, S_OUT, set_house, setup, tick

WEATHER = "weather.home_2"
TEMPLATE = "{{ state_attr('weather.home_2', 'temperature') }}"


@pytest.fixture(autouse=True)
def _env(recorder_mock: Recorder, enable_custom_integrations: None, freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to("2026-12-21T06:00:00+02:00")


def weather(hass: HomeAssistant, temperature: float = 3.6, unit: str = "°C", state: str = "cloudy") -> None:
    hass.states.async_set(WEATHER, state, {"temperature": temperature, "temperature_unit": unit})


def test_templates_are_detected_by_their_delimiters() -> None:
    assert is_template(TEMPLATE)
    assert is_template("{% if true %}1{% endif %}")
    assert not is_template("sensor.outside_temperature")
    assert not is_template(None)


def test_fahrenheit_is_converted() -> None:
    assert to_celsius(50.0, "°F") == approx(10.0)
    assert to_celsius(5.0, "°C") == 5.0


async def test_validation(hass: HomeAssistant) -> None:
    assert validate_source(hass, None) is None
    assert validate_source(hass, "") is None
    assert validate_source(hass, "weather.home_2") is None
    assert validate_source(hass, TEMPLATE) is None
    assert validate_source(hass, "{{ state_attr('a.b', 'c' }}") == "invalid_template"
    assert validate_source(hass, "outside temperature") == "invalid_source"


async def test_outdoor_template_reads_the_weather_attribute(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    entry = await setup(hass, freezer, {"outdoor_sensor": TEMPLATE})
    c = entry.runtime_data
    assert c.data.outdoor_source == "sensor" and c.data.outdoor_temp == approx(3.6)
    weather(hass, 1.2)
    await tick(hass, freezer, 2)
    assert c.data.outdoor_temp == approx(1.2)  # follows the attribute


async def test_weather_entity_uses_its_temperature_attribute(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    entry = await setup(hass, freezer, {"outdoor_sensor": WEATHER})
    assert entry.runtime_data.data.outdoor_temp == approx(3.6)


async def test_weather_entity_in_fahrenheit(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 41.0, "°F")
    entry = await setup(hass, freezer, {"outdoor_sensor": WEATHER})
    assert entry.runtime_data.data.outdoor_temp == approx(5.0)


async def test_template_that_stops_answering_is_remembered_then_reported(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    entry = await setup(hass, freezer, {"outdoor_sensor": TEMPLATE})
    c = entry.runtime_data
    hass.states.async_remove(WEATHER)  # the template now renders "None"
    await tick(hass, freezer, 2)
    assert c.data.outdoor_source == "remembered" and c.data.outdoor_temp == approx(3.6)
    assert "outdoor_unavailable" in c.data.problems


async def test_broken_template_never_breaks_the_update(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    entry = await setup(hass, freezer, {"outdoor_sensor": "{{ 1 / 0 }}"})
    c = entry.runtime_data
    assert c.data.outdoor_source == "assumed"
    assert "template_error" in c.data.problems and c.data.plan is not None


async def test_plain_entity_still_works(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0, out=2.5)
    entry = await setup(hass, freezer)
    assert entry.runtime_data.data.outdoor_temp == 2.5 and S_OUT


@pytest.mark.parametrize(
    ("answer", "winter"),
    [
        ("winter", True),
        ("Winter", True),
        ("summer", False),
        ("autumn", True),
    ],  # December: unknown words use the calendar
)
async def test_season_template(hass: HomeAssistant, freezer: FrozenDateTimeFactory, answer: str, winter: bool) -> None:
    set_house(hass, zone=15.0)
    template = "{{ '" + answer + "' }}"
    entry = await setup(hass, freezer, {"season_entity": template})
    assert entry.runtime_data.data.winter is winter


async def test_season_template_unreadable_uses_the_calendar(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    hass.states.async_set("sensor.season", "unavailable")
    template = "{{ states('sensor.season') }}"
    entry = await setup(hass, freezer, {"season_entity": template})
    c = entry.runtime_data
    assert c.data.winter is True  # December
    freezer.move_to("2026-07-20T06:00:00+03:00")
    set_house(hass, zone=15.0)
    await c.async_refresh()
    assert c.data.winter is False


async def test_season_template_follows_the_weather_entity(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    template = "{{ 'winter' if state_attr('weather.home_2', 'temperature') | float(10) < 8 else 'summer' }}"
    entry = await setup(hass, freezer, {"season_entity": template})
    c = entry.runtime_data
    assert c.data.winter is True
    weather(hass, 20.0)
    await c.async_refresh()
    assert c.data.winter is False and c.data.status == "not_winter"


async def test_config_flow_accepts_templates_and_rejects_bad_ones(hass: HomeAssistant) -> None:
    from custom_components.predictive_heating.const import DOMAIN

    from .test_integration import CONFIG

    result = await start_flow(hass, DOMAIN)
    bad = await submit_flow(
        hass,
        result["flow_id"],
        {
            **CONFIG,
            "outdoor_sensor": ["{{ state_attr('weather.home_2', 'temperature' }}"],
            "season_entity": "no entity",
        },
    )
    assert bad["errors"] == {"outdoor_sensor": "invalid_template", "season_entity": "invalid_source"}

    done = await submit_flow(
        hass,
        result["flow_id"],
        {**CONFIG, "outdoor_sensor": [f"  {TEMPLATE} ", S_OUT], "season_entity": "{{ 'winter' }}"},
    )
    assert done["type"] == "create_entry"
    assert done["data"]["outdoor_sensor"] == [TEMPLATE, S_OUT]  # stored trimmed


# --- indoor sensors and the inhibit source ---------------------------------------------------
async def test_indoor_sensor_can_be_a_template(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    from .test_integration import S_LIVING

    set_house(hass, zone=15.0)
    hass.states.async_set("sensor.probe", "unknown", {"reading": 19.5})
    template = "{{ state_attr('sensor.probe', 'reading') }}"
    entry = await setup(hass, freezer, {"indoor_sensors": [S_LIVING, template]})
    c = entry.runtime_data
    assert c.data.zone_temp == approx((15.0 + 19.5) / 2)  # mean of the sensor and the template

    hass.states.async_remove("sensor.probe")  # the template now renders nothing
    await tick(hass, freezer, 2)
    assert c.data.zone_temp == approx(15.0)  # skipped like an unavailable sensor
    assert any(p.startswith("indoor_unavailable:") for p in c.data.problems)


async def test_inhibit_template(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0)
    hass.states.async_set("input_boolean.away", "off")
    template = "{{ is_state('input_boolean.away', 'on') }}"
    entry = await setup(hass, freezer, {"inhibit_entity": template})
    c = entry.runtime_data
    assert not c.data.inhibited
    hass.states.async_set("input_boolean.away", "on")
    await c.async_refresh()
    assert c.data.inhibited


async def test_inhibit_template_with_no_answer_is_ignored_but_reported(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0)
    entry = await setup(
        hass, freezer, {"inhibit_entity": "{{ states('input_boolean.missing') | replace('unknown', '') }}"}
    )
    c = entry.runtime_data
    assert not c.data.inhibited and "inhibit_unavailable:template" in c.data.problems


async def test_config_flow_validates_indoor_and_inhibit(hass: HomeAssistant) -> None:
    from custom_components.predictive_heating.const import DOMAIN

    from .test_integration import CONFIG, S_LIVING

    result = await start_flow(hass, DOMAIN)
    bad = await submit_flow(
        hass,
        result["flow_id"],
        {**CONFIG, "indoor_sensors": [S_LIVING, "{{ oops "], "inhibit_entity": "not an entity"},
    )
    assert bad["errors"] == {"indoor_sensors": "invalid_template", "inhibit_entity": "invalid_source"}
    done = await submit_flow(
        hass,
        result["flow_id"],
        {**CONFIG, "indoor_sensors": [S_LIVING, " {{ 21 }} "], "inhibit_entity": "{{ false }}"},
    )
    assert done["type"] == "create_entry"
    assert done["data"]["indoor_sensors"] == [S_LIVING, "{{ 21 }}"]


# --- several outdoor sources -----------------------------------------------------------------
@pytest.mark.parametrize(("method", "expected"), [("mean", 5.0), ("median", 3.0), ("first", 2.0)])
async def test_several_outdoor_sources_follow_the_combine_method(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, method: str, expected: float
) -> None:
    set_house(hass, zone=15.0, out=2.0)  # S_OUT = 2.0
    weather(hass, 3.0)
    hass.states.async_set("sensor.garden", "10.0")
    options = {"outdoor_sensor": [S_OUT, TEMPLATE, "sensor.garden"], "zone_method": method}
    entry = await setup(hass, freezer, options)
    c = entry.runtime_data
    assert c.data.outdoor_temp == approx(expected) and c.data.outdoor_source == "sensor"


async def test_first_method_skips_a_failing_first_source(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0, out=2.0)
    weather(hass, 4.0)
    entry = await setup(hass, freezer, {"outdoor_sensor": [S_OUT, WEATHER], "zone_method": "first"})
    c = entry.runtime_data
    assert c.data.outdoor_temp == approx(2.0)
    hass.states.async_set(S_OUT, "unavailable")
    await tick(hass, freezer, 2)
    assert c.data.outdoor_temp == approx(4.0)  # the next valid one


async def test_one_of_several_outdoor_sources_failing_is_skipped_and_named(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    set_house(hass, zone=15.0, out=2.0)
    weather(hass, 4.0)
    entry = await setup(hass, freezer, {"outdoor_sensor": [S_OUT, WEATHER]})
    c = entry.runtime_data
    assert c.data.outdoor_temp == approx(3.0)  # mean of 2 and 4
    hass.states.async_set(S_OUT, "unavailable")
    await tick(hass, freezer, 2)
    assert c.data.outdoor_temp == approx(4.0) and c.data.outdoor_source == "sensor"
    assert f"outdoor_unavailable:{S_OUT}" in c.data.problems
    assert "outdoor_unavailable" not in c.data.problems  # the zone still has an outdoor value


async def test_outdoor_saved_as_one_text_still_works(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    set_house(hass, zone=15.0, out=2.5)
    entry = await setup(hass, freezer, {"outdoor_sensor": S_OUT})
    assert entry.runtime_data.outdoor_sensors == [S_OUT]
    assert entry.runtime_data.data.outdoor_temp == 2.5


async def test_history_of_several_outdoor_sources_is_merged(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    from datetime import timedelta
    from types import SimpleNamespace

    from homeassistant.util import dt as dt_util

    set_house(hass, zone=15.0)
    entry = await setup(hass, freezer, {"outdoor_sensor": ["sensor.a", "sensor.b"], "zone_method": "mean"})
    c = entry.runtime_data
    end = dt_util.utcnow()
    start = end - timedelta(hours=3)

    def rows(values: list[int]) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(state=str(v), last_updated=start + timedelta(hours=i), attributes={})
            for i, v in enumerate(values)
        ]

    history = {
        S_LIVING: rows([15, 15, 15]),
        S_DINING: rows([15, 15, 15]),
        "sensor.a": rows([0, 0, 0]),
        "sensor.b": rows([4, 4, 4]),
    }
    samples = c._history_to_samples(history, start, end)
    assert samples and all(s.t_out == approx(2.0) for s in samples if s.t_out is not None)
