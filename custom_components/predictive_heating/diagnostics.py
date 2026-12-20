"""Diagnostics download: everything needed to debug a morning."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    c = entry.runtime_data
    data = c.data
    return {
        "config": {**entry.data, **entry.options},
        "settings": c.settings,
        "models": c.engine.comparison(),
        "outcomes": c.engine.outcomes.to_list(),
        "decisions": list(c.decisions),
        "run": c.run,
        "problems": data.problems if data else None,
        "zone_temp": data.zone_temp if data else None,
        "outdoor_temp": data.outdoor_temp if data else None,
        "windows_seen": c.engine.windows_seen,
    }
