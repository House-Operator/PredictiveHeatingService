"""Small typed helpers shared by the tests."""

from __future__ import annotations

from typing import Any, cast

import pytest

from homeassistant.core import HomeAssistant, State


def approx(expected: Any, abs: float | None = None) -> Any:
    """``pytest.approx`` with a known type (pytest leaves part of its signature unannotated)."""
    return pytest.approx(expected, abs=abs)  # pyright: ignore[reportUnknownMemberType]


def get_state(hass: HomeAssistant, entity_id: str) -> State:
    """The state of an entity that must exist."""
    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} has no state"
    return state


async def submit_flow(hass: HomeAssistant, flow_id: str, user_input: dict[str, Any]) -> dict[str, Any]:
    """Submit a config-flow step; the result is a plain dict (its TypedDict keys are all optional)."""
    result = await hass.config_entries.flow.async_configure(flow_id, user_input)  # pyright: ignore[reportUnknownMemberType]
    return cast("dict[str, Any]", result)


async def start_flow(hass: HomeAssistant, domain: str) -> dict[str, Any]:
    """Open the user step of a config flow."""
    result = await hass.config_entries.flow.async_init(domain, context={"source": "user"})
    return cast("dict[str, Any]", result)


async def start_options_flow(hass: HomeAssistant, entry_id: str) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry_id)
    return cast("dict[str, Any]", result)


async def submit_options(hass: HomeAssistant, flow_id: str, user_input: dict[str, Any]) -> dict[str, Any]:
    result = await hass.config_entries.options.async_configure(flow_id, user_input)  # pyright: ignore[reportUnknownMemberType]
    return cast("dict[str, Any]", result)
