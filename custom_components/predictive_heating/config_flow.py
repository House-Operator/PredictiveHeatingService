"""Config and options flow: wiring only.

Everything you tune day to day (target, deadline, margin, mode, model) is an
entity, so it can be used in dashboards and automations; the flow only holds
what the integration is connected to.
"""

# Home Assistant's selector classes are generic without type arguments, which strict mode
# reports as partially unknown; the schemas are covered by the config flow tests.
# pyright: reportUnknownMemberType=false

from __future__ import annotations

from typing import Any

import probatio as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    AFTER_HOLD_TARGET,
    AFTER_KEEP_SETPOINT,
    CONF_AFTER_REACHED,
    CONF_BASELINE_LEAD,
    CONF_CLIMATES,
    CONF_HEATING_GAP,
    CONF_INDOOR_SENSORS,
    CONF_INHIBIT_ENTITY,
    CONF_NAME,
    CONF_OUTDOOR_SENSOR,
    CONF_PRICE_ENTITY,
    CONF_SEASON_ATTRIBUTE,
    CONF_SEASON_ENTITY,
    CONF_WEEKDAYS,
    CONF_ZONE_METHOD,
    DEFAULT_BASELINE_LEAD,
    DEFAULT_HEATING_GAP,
    DEFAULT_SEASON_ATTRIBUTE,
    DEFAULT_WEEKDAYS,
    DOMAIN,
)
from .core.schedule import parse_days
from .sources import validate_source


def _schema(defaults: dict[str, Any]) -> vol.Schema:
    def opt(key: str, **kw: Any) -> vol.Optional:
        value = defaults.get(key)
        if key == CONF_OUTDOOR_SENSOR and isinstance(value, str):
            value = [value]  # saved by a version that took one source
        if value in (None, ""):
            return vol.Optional(key, **kw)
        return vol.Optional(key, default=value, **kw)

    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, "Living area")): selector.TextSelector(),
            vol.Required(CONF_CLIMATES, default=defaults.get(CONF_CLIMATES, [])): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate", multiple=True)
            ),
            vol.Required(
                CONF_INDOOR_SENSORS, default=defaults.get(CONF_INDOOR_SENSORS, [])
            ): selector.TextSelector(  # one line per sensor: an entity id or a template
                selector.TextSelectorConfig(multiple=True)
            ),
            opt(CONF_OUTDOOR_SENSOR): selector.TextSelector(  # one line per source
                selector.TextSelectorConfig(multiple=True)
            ),
            vol.Required(
                CONF_ZONE_METHOD, default=defaults.get(CONF_ZONE_METHOD, "mean")
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["mean", "median", "first"],
                    translation_key="zone_method",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_WEEKDAYS, default=defaults.get(CONF_WEEKDAYS, DEFAULT_WEEKDAYS)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                    multiple=True,
                    custom_value=True,  # typing "Monday" or "mon" works too; _validate checks it
                    translation_key="weekdays",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            opt(CONF_SEASON_ENTITY): selector.TextSelector(),  # entity id or template
            vol.Optional(
                CONF_SEASON_ATTRIBUTE,
                default=defaults.get(CONF_SEASON_ATTRIBUTE, DEFAULT_SEASON_ATTRIBUTE),
            ): selector.TextSelector(),
            opt(CONF_INHIBIT_ENTITY): selector.TextSelector(),  # entity id or template
            vol.Required(
                CONF_AFTER_REACHED, default=defaults.get(CONF_AFTER_REACHED, AFTER_HOLD_TARGET)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[AFTER_HOLD_TARGET, AFTER_KEEP_SETPOINT],
                    translation_key="after_reached",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_HEATING_GAP, default=defaults.get(CONF_HEATING_GAP, DEFAULT_HEATING_GAP)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.1, max=3.0, step=0.1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            opt(CONF_PRICE_ENTITY): selector.TextSelector(),  # entity id or template, price per kWh
            vol.Required(
                CONF_BASELINE_LEAD, default=defaults.get(CONF_BASELINE_LEAD, DEFAULT_BASELINE_LEAD)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=10, max=240, step=5, unit_of_measurement="min", mode=selector.NumberSelectorMode.BOX
                )
            ),
        }
    )


def _validate(
    user_input: dict[str, Any], hass: Any = None, own_entry_id: str | None = None
) -> dict[str, str]:
    errors: dict[str, str] = {}
    try:  # "Monday" and "Mon" both work; the stored value is always the short key
        days = parse_days(user_input.get(CONF_WEEKDAYS) or [])
        user_input[CONF_WEEKDAYS] = days
        if not days:
            errors[CONF_WEEKDAYS] = "no_days"
    except ValueError:
        errors[CONF_WEEKDAYS] = "invalid_day"
    if not user_input.get(CONF_CLIMATES):
        errors[CONF_CLIMATES] = "no_climates"
    elif hass is not None:
        # one AC unit belongs to one zone: two controllers must never fight over it
        taken = {
            unit
            for other in hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != own_entry_id
            for unit in {**other.data, **other.options}.get(CONF_CLIMATES, [])
        }
        if taken & set(user_input[CONF_CLIMATES]):
            errors[CONF_CLIMATES] = "unit_in_other_zone"
    if not user_input.get(CONF_INDOOR_SENSORS):
        errors[CONF_INDOOR_SENSORS] = "no_sensors"
    if hass is not None:
        for key in (CONF_INDOOR_SENSORS, CONF_OUTDOOR_SENSOR):  # lists of entities or templates
            value: Any = user_input.get(key) or []
            raw: list[Any] = [value] if isinstance(value, str) else list(value)
            lines = [str(v).strip() for v in raw if str(v).strip()]
            user_input[key] = lines
            if key == CONF_INDOOR_SENSORS and not lines:
                errors[key] = "no_sensors"
            for line in lines:
                if error := validate_source(hass, line):
                    errors[key] = error
        for key in (CONF_SEASON_ENTITY, CONF_INHIBIT_ENTITY, CONF_PRICE_ENTITY):
            if isinstance(user_input.get(key), str):
                user_input[key] = user_input[key].strip()
            if error := validate_source(hass, user_input.get(key)):
                errors[key] = error
    return errors


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    """Drop empty optionals so "not set" is always a missing key."""
    return {k: v for k, v in user_input.items() if v not in (None, "", [])}


class PredictiveHeatingConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        # every entry is one zone; add the integration again for another zone
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate(user_input, self.hass)
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_NAME].strip() or "Zone", data=_clean(user_input)
                )
        return self.async_show_form(
            step_id="user",
            data_schema=_schema(user_input or {}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> PredictiveHeatingOptionsFlow:
        return PredictiveHeatingOptionsFlow()


class PredictiveHeatingOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            errors = _validate(user_input, self.hass, self.config_entry.entry_id)
            if not errors:
                return self.async_create_entry(data=_clean(user_input))
        return self.async_show_form(
            step_id="init",
            data_schema=_schema(user_input or current),
            errors=errors,
        )
