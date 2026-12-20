"""Is a climate unit really heating?

Home Assistant only knows what was *requested* (mode, setpoint) and, for some
integrations, what the unit is *doing* (``hvac_action``).  The Mitsubishi
ESPHome units here do not report ``hvac_action``, so the fallback is a
setpoint gap: a unit in heat mode whose room temperature is clearly below its
setpoint is assumed to be delivering heat.
"""

from __future__ import annotations

HEAT_MODES = ("heat", "heat_cool", "auto")


def infer_heating(
    mode: str | None,
    setpoint: float | None,
    unit_temp: float | None,
    hvac_action: str | None,
    gap: float = 0.5,
) -> bool | None:
    """True/False when it can be told, None when the data is not usable."""
    if mode is None or mode in ("unavailable", "unknown"):
        return None
    if hvac_action in ("heating", "idle", "off", "cooling", "drying", "fan"):
        return hvac_action == "heating"
    if mode not in HEAT_MODES:
        return False
    if setpoint is None or unit_temp is None:
        return None
    return setpoint - unit_temp >= gap
