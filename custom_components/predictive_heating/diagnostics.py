"""Diagnostics download: everything needed to understand a morning, in local time."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    c = entry.runtime_data
    data = c.data
    tz = dt_util.get_default_time_zone()

    def local(value: Any) -> str | None:
        return value.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z") if value else None

    plan = data.plan if data else None
    return {
        "zone": c.zone_name,
        "timezone": str(tz),
        "now": local(data.now) if data else None,
        "summary": data.summary if data else None,
        "config": {**entry.data, **entry.options},
        "settings": {**c.settings, "unit_modes": c.unit_modes, "unit_models": c.unit_models},
        "deadline": local(data.deadline) if data else None,
        "zone_temperature": data.zone_temp if data else None,
        "zone_temperature_source": data.zone_source if data else None,
        "outdoor_temperature": data.outdoor_temp if data else None,
        "outdoor_source": data.outdoor_source if data else None,
        "plan": {
            "status": plan.status,
            "start": local(data.recommended_start),
            "heating_minutes": plan.heating_minutes,
            "predicted_at_deadline": plan.predicted_at_deadline,
            "at_risk": plan.at_risk,
        }
        if plan and data
        else None,
        # when each AC should be started to reach the target (local Home Assistant time)
        "ac_units": [u.as_dict(tz) for u in data.units] if data else [],
        "models": c.engine.comparison(),
        "outcomes": c.engine.outcomes.to_list(),
        "decisions": list(c.decisions),
        "run": c.run,
        "problems": data.problems if data else None,
        "windows_seen": c.engine.windows_seen,
    }
