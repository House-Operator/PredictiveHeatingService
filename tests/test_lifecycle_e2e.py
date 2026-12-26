"""End-to-end lifecycle through the Home Assistant harness.

One zone goes through everything a user does: add the integration from the UI flow,
see the entities, change a setting, edit the options (which reloads the entry),
restart, unload and finally delete the entry. Nothing is mocked inside the component.
"""

from __future__ import annotations

from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (  # pyright: ignore[reportMissingTypeStubs]
    async_mock_service,
)

from custom_components.predictive_heating.const import DOMAIN
from homeassistant.components.recorder.core import Recorder
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .helpers import get_state, start_flow, start_options_flow, submit_flow, submit_options
from .test_integration import CONFIG, entity_id, set_house

pytestmark = pytest.mark.e2e


@pytest.fixture(autouse=True)
def _env(recorder_mock: Recorder, enable_custom_integrations: None, freezer: FrozenDateTimeFactory) -> None:
    freezer.move_to("2026-12-21T06:00:00+02:00")


def _zone_entities(hass: HomeAssistant, entry_id: str) -> list[er.RegistryEntry]:
    return er.async_entries_for_config_entry(er.async_get(hass), entry_id)


async def test_a_zone_lives_through_add_edit_restart_and_delete(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/Sofia")
    set_house(hass, zone=15.0)
    commands = [async_mock_service(hass, "climate", s) for s in ("set_hvac_mode", "set_temperature", "set_fan_mode")]

    # 1. the user adds the zone in the UI: the flow creates the entry and Home Assistant loads it
    flow = await start_flow(hass, DOMAIN)
    assert flow["type"] == "form" and flow["step_id"] == "user"
    created = await submit_flow(hass, flow["flow_id"], CONFIG)
    await hass.async_block_till_done()
    assert created["type"] == "create_entry"
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.title == "Living area"

    # 2. every platform contributed entities and they all carry a state
    entities = _zone_entities(hass, entry.entry_id)
    assert {e.domain for e in entities} >= {"sensor", "binary_sensor", "number", "select", "switch", "time"}
    for registered in entities:
        assert hass.states.get(registered.entity_id) is not None, registered.entity_id
    assert get_state(hass, entity_id(hass, "sensor", "zone_temperature")).state == "15.0"

    # 3. a new zone runs in observe mode: the AC units are never commanded
    assert all(not calls for calls in commands)

    # 4. the user changes the target through the entity and it takes effect
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id(hass, "number", "target_temperature"), "value": 22.0},
        blocking=True,
    )
    assert entry.runtime_data.settings["target"] == 22.0

    # 5. the user edits the options: the entry reloads and renames itself, entities survive
    before = {e.entity_id for e in _zone_entities(hass, entry.entry_id)}
    options = await start_options_flow(hass, entry.entry_id)
    assert options["type"] == "form"
    saved: dict[str, Any] = {**CONFIG, "name": "Living room", "heating_gap": 0.7}
    result = await submit_options(hass, options["flow_id"], saved)
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.title == "Living room"
    assert entry.runtime_data.settings["target"] == 22.0  # the stored setting survived the reload
    assert {e.entity_id for e in _zone_entities(hass, entry.entry_id)} == before

    # 6. unload (Home Assistant shutting the entry down) removes the runtime but keeps the registry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert get_state(hass, entity_id(hass, "sensor", "zone_temperature")).state == "unavailable"

    # 7. a restart loads the same entry again and the entities come back with their values
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert get_state(hass, entity_id(hass, "sensor", "zone_temperature")).state == "15.0"
    assert entry.runtime_data.settings["target"] == 22.0

    # 8. deleting the zone removes the entry, its entities and its services' targets
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert _zone_entities(hass, entry.entry_id) == []
    assert all(not calls for calls in commands)  # observe mode the whole way
