"""Outdoor temperature and season can be an entity, a weather entity or a template."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant

from custom_components.predictive_heating.sources import is_template, to_celsius, validate_source

from .test_integration import S_OUT, set_house, setup, tick

WEATHER = "weather.home_2"
TEMPLATE = "{{ state_attr('weather.home_2', 'temperature') }}"


@pytest.fixture(autouse=True)
def _env(recorder_mock, enable_custom_integrations, freezer):
    freezer.move_to("2026-12-21T06:00:00+02:00")
    yield


def weather(hass: HomeAssistant, temperature=3.6, unit="°C", state="cloudy") -> None:
    hass.states.async_set(WEATHER, state, {"temperature": temperature, "temperature_unit": unit})


def test_templates_are_detected_by_their_delimiters() -> None:
    assert is_template(TEMPLATE)
    assert is_template("{% if true %}1{% endif %}")
    assert not is_template("sensor.outside_temperature")
    assert not is_template(None)


def test_fahrenheit_is_converted() -> None:
    assert to_celsius(50.0, "°F") == pytest.approx(10.0)
    assert to_celsius(5.0, "°C") == 5.0


async def test_validation(hass: HomeAssistant) -> None:
    assert validate_source(hass, None) is None
    assert validate_source(hass, "") is None
    assert validate_source(hass, "weather.home_2") is None
    assert validate_source(hass, TEMPLATE) is None
    assert validate_source(hass, "{{ state_attr('a.b', 'c' }}") == "invalid_template"
    assert validate_source(hass, "outside temperature") == "invalid_source"


async def test_outdoor_template_reads_the_weather_attribute(hass, freezer) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    entry = await setup(hass, freezer, {"outdoor_sensor": TEMPLATE})
    c = entry.runtime_data
    assert c.data.outdoor_source == "sensor" and c.data.outdoor_temp == pytest.approx(3.6)
    weather(hass, 1.2)
    await tick(hass, freezer, 2)
    assert c.data.outdoor_temp == pytest.approx(1.2)  # follows the attribute


async def test_weather_entity_uses_its_temperature_attribute(hass, freezer) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    entry = await setup(hass, freezer, {"outdoor_sensor": WEATHER})
    assert entry.runtime_data.data.outdoor_temp == pytest.approx(3.6)


async def test_weather_entity_in_fahrenheit(hass, freezer) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 41.0, "°F")
    entry = await setup(hass, freezer, {"outdoor_sensor": WEATHER})
    assert entry.runtime_data.data.outdoor_temp == pytest.approx(5.0)


async def test_template_that_stops_answering_is_remembered_then_reported(hass, freezer) -> None:
    set_house(hass, zone=15.0)
    weather(hass, 3.6)
    entry = await setup(hass, freezer, {"outdoor_sensor": TEMPLATE})
    c = entry.runtime_data
    hass.states.async_remove(WEATHER)  # the template now renders "None"
    await tick(hass, freezer, 2)
    assert c.data.outdoor_source == "remembered" and c.data.outdoor_temp == pytest.approx(3.6)
    assert "outdoor_unavailable" in c.data.problems


async def test_broken_template_never_breaks_the_update(hass, freezer) -> None:
    set_house(hass, zone=15.0)
    entry = await setup(hass, freezer, {"outdoor_sensor": "{{ 1 / 0 }}"})
    c = entry.runtime_data
    assert c.data.outdoor_source == "assumed"
    assert "template_error" in c.data.problems and c.data.plan is not None


async def test_plain_entity_still_works(hass, freezer) -> None:
    set_house(hass, zone=15.0, out=2.5)
    entry = await setup(hass, freezer)
    assert entry.runtime_data.data.outdoor_temp == 2.5 and S_OUT


@pytest.mark.parametrize(
    ("answer", "winter"),
    [("winter", True), ("Winter", True), ("summer", False), ("autumn", True)],  # December: unknown words use the calendar
)
async def test_season_template(hass, freezer, answer, winter) -> None:
    set_house(hass, zone=15.0)
    template = "{{ '" + answer + "' }}"
    entry = await setup(hass, freezer, {"season_entity": template})
    assert entry.runtime_data.data.winter is winter


async def test_season_template_unreadable_uses_the_calendar(hass, freezer) -> None:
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


async def test_season_template_follows_the_weather_entity(hass, freezer) -> None:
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

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**CONFIG, "outdoor_sensor": "{{ state_attr('weather.home_2', 'temperature' }}", "season_entity": "no entity"},
    )
    assert bad["errors"] == {"outdoor_sensor": "invalid_template", "season_entity": "invalid_source"}

    done = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**CONFIG, "outdoor_sensor": f"  {TEMPLATE} ", "season_entity": "{{ 'winter' }}"},
    )
    assert done["type"] == "create_entry"
    assert done["data"]["outdoor_sensor"] == TEMPLATE  # stored trimmed
