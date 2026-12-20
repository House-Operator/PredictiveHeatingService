"""Config and options flow: wiring only.

Everything you tune day to day (target, deadline, margin, mode, model) is an
entity, so it can be used in dashboards and automations; the flow only holds
what the integration is connected to.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_CLIMATES,
    CONF_HEATING_GAP,
    CONF_INDOOR_SENSORS,
    CONF_INHIBIT_ENTITY,
    CONF_OUTDOOR_SENSOR,
    CONF_SEASON_ATTRIBUTE,
    CONF_SEASON_ENTITY,
    CONF_WEEKDAYS,
    CONF_ZONE_METHOD,
    DEFAULT_HEATING_GAP,
    DEFAULT_SEASON_ATTRIBUTE,
    DEFAULT_WEEKDAYS,
    DOMAIN,
)


def _schema(defaults: dict[str, Any]) -> vol.Schema:
    def opt(key: str, **kw: Any) -> vol.Optional:
        value = defaults.get(key)
        if value in (None, ""):
            return vol.Optional(key, **kw)
        return vol.Optional(key, default=value, **kw)

    return vol.Schema(
        {
            vol.Required(CONF_CLIMATES, default=defaults.get(CONF_CLIMATES, [])): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate", multiple=True)
            ),
            vol.Required(
                CONF_INDOOR_SENSORS, default=defaults.get(CONF_INDOOR_SENSORS, [])
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature", multiple=True)
            ),
            opt(CONF_OUTDOOR_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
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
                    translation_key="weekdays",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            opt(CONF_SEASON_ENTITY): selector.EntitySelector(),
            vol.Optional(
                CONF_SEASON_ATTRIBUTE,
                default=defaults.get(CONF_SEASON_ATTRIBUTE, DEFAULT_SEASON_ATTRIBUTE),
            ): selector.TextSelector(),
            opt(CONF_INHIBIT_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["binary_sensor", "input_boolean", "switch"])
            ),
            vol.Required(
                CONF_HEATING_GAP, default=defaults.get(CONF_HEATING_GAP, DEFAULT_HEATING_GAP)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.1, max=3.0, step=0.1, mode=selector.NumberSelectorMode.BOX
                )
            ),
        }
    )


def _validate(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not user_input.get(CONF_CLIMATES):
        errors[CONF_CLIMATES] = "no_climates"
    if not user_input.get(CONF_INDOOR_SENSORS):
        errors[CONF_INDOOR_SENSORS] = "no_sensors"
    return errors


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    """Drop empty optionals so "not set" is always a missing key."""
    return {k: v for k, v in user_input.items() if v not in (None, "", [])}


class PredictiveHeatingConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        # one controller per installation is enough and avoids two writers on the same ACs
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate(user_input)
            if not errors:
                return self.async_create_entry(title="Predictive Heating", data=_clean(user_input))
        return self.async_show_form(
            step_id="user",
            data_schema=_schema(user_input or {}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> "PredictiveHeatingOptionsFlow":
        return PredictiveHeatingOptionsFlow()


class PredictiveHeatingOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            errors = _validate(user_input)
            if not errors:
                return self.async_create_entry(data=_clean(user_input))
        return self.async_show_form(
            step_id="init",
            data_schema=_schema(user_input or current),
            errors=errors,
        )
