"""Coordinator of one zone: samples the house, learns, plans and (only if allowed) acts.

A *zone* is a group of AC units that share the temperature sensors you chose
for it.  Each AC unit has its own controller settings (mode and model) that
override the zone defaults.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from functools import partial
from typing import Any, cast

from homeassistant.components.logbook import async_log_entry
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    AFTER_HOLD_TARGET,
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
    DEADLINE_GRACE_MIN,
    DEFAULT_BASELINE_LEAD,
    DEFAULT_HEATING_GAP,
    DEFAULT_SEASON_ATTRIBUTE,
    DEFAULT_SETTINGS,
    DEFAULT_UNIT_MODE,
    DEFAULT_WEEKDAYS,
    DOMAIN,
    FAN_SETBACK,
    FAN_WHEN_REACHED,
    FAN_WHILE_HEATING,
    HISTORY_DAYS,
    HISTORY_STEP_MIN,
    HOLD_DROOP,
    MODEL_DEFAULT,
    RUN_TIMEOUT_MIN,
    SAVE_DELAY_S,
    SETTING_DEADLINE,
    SETTING_ENABLED,
    SETTING_MARGIN,
    SETTING_MODEL,
    SETTING_SCHEDULE,
    SETTING_SETBACK_TEMP,
    SETTING_SETPOINT,
    SETTING_TARGET,
    SETTING_UNIT_MODELS,
    SETTING_UNIT_MODES,
    SOURCE_SETTLE_SECONDS,
    STORAGE_VERSION,
    UNIT_CONTROL,
    UNIT_DISABLED,
    UNIT_MODES,
    UPDATE_INTERVAL_MIN,
    WEEKDAY_INDEX,
)
from .core.energy import MIN_RUN_MINUTES, Savings, energy_delta, reference_cost, to_kwh
from .core.engine import AUTO, Engine
from .core.heating import HEAT_MODES, infer_heating
from .core.history import ClimateRow, UnitHistory, build_samples
from .core.predictor import (
    STATUS_AT_RISK,
    STATUS_NO_HEATING_NEEDED,
    STATUS_NO_UNITS,
    STATUS_START_NOW,
    STATUS_UNREACHABLE,
    STATUS_WAITING,
    TOLERANCE,
    Plan,
)
from .core.schedule import next_deadline
from .core.windows import Sample
from .core.zone import (
    combine,
    outdoor_temperature,
    valid_indoor,
    valid_outdoor,
    zone_temperature,
)
from .sources import TRUE_TEXT, TemplateReader, is_template, to_celsius

_LOGGER = logging.getLogger(__name__)

BAD_STATES = ("unavailable", "unknown", "none", "")
UNTRUSTED_MARGIN_MIN = 30.0  # used instead of the margin while the model is still learning
STALE_SENSOR_MIN = 90.0  # a sensor that has not reported for this long is ignored
OUTDOOR_MEMORY_MIN = 180.0  # a remembered outdoor value still counts as measured this long
# The only climate services this integration may ever call. Power and hvac mode are
# never changed: it adjusts setpoint and fan speed of units that are already on.
ALLOWED_SERVICES = frozenset({"set_temperature", "set_fan_mode"})
ASSUMED_OUTDOOR = 5.0  # last resort for planning when no outdoor value was ever seen

# controller states shown to the user
S_DISABLED = "disabled"
S_NO_DATA = "no_data"
S_NOT_WINTER = "not_winter"
S_NO_DEADLINE = "no_deadline"
S_HEATING = "heating"
S_SETBACK = "setback"

# what an AC unit is doing right now
A_UNAVAILABLE = "unavailable"
A_OFF = "off"
A_HEATING = "heating"
A_IDLE = "idle"  # on in a heating mode but at its setpoint
A_OTHER = "other"  # cool / dry / fan only
ACTIVITIES = [A_UNAVAILABLE, A_OFF, A_HEATING, A_IDLE, A_OTHER]

# what an AC unit's role in the current plan is
R_UNAVAILABLE = "unavailable"
R_DISABLED = "disabled"
R_NOT_ON = "not_on"  # off or in a non-heating mode: never powered on by this integration
R_IN_PLAN = "in_plan"
R_NOT_NEEDED = "not_needed"
ROLES = [R_UNAVAILABLE, R_DISABLED, R_NOT_ON, R_IN_PLAN, R_NOT_NEEDED]


@dataclass
class UnitInfo:
    """Everything known about one AC unit; rebuilt on every update."""

    entity_id: str
    name: str
    available: bool = False
    hvac_mode: str | None = None
    setpoint: float | None = None
    unit_temp: float | None = None
    fan_mode: str | None = None
    heating: bool | None = None
    activity: str = A_UNAVAILABLE
    mode: str = DEFAULT_UNIT_MODE
    model_choice: str = MODEL_DEFAULT  # what the user chose for this unit
    model_key: str = ""  # the model actually used
    model_label: str = ""
    role: str = R_UNAVAILABLE
    controlled: bool = False  # part of the active heating run
    planned_start: datetime | None = None  # when the plan switches this unit on
    solo_start: datetime | None = None  # when it would have to start if it heated alone
    solo_feasible: bool | None = None
    solo_heating_minutes: float | None = None
    solo_predicted: float | None = None

    def as_dict(self, tz: Any) -> dict[str, Any]:
        def local(value: datetime | None) -> str | None:
            return value.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z") if value else None

        return {
            "entity_id": self.entity_id,
            "name": self.name,
            "available": self.available,
            "activity": self.activity,
            "hvac_mode": self.hvac_mode,
            "setpoint": self.setpoint,
            "unit_temperature": self.unit_temp,
            "fan_mode": self.fan_mode,
            "controller_mode": self.mode,
            "model_choice": self.model_choice,
            "model_used": self.model_key,
            "plan_role": self.role,
            "controlled_now": self.controlled,
            "start_in_plan": local(self.planned_start),
            "start_if_alone": local(self.solo_start),
            "reaches_target_alone": self.solo_feasible,
            "heating_minutes_alone": self.solo_heating_minutes,
            "predicted_temperature_alone": self.solo_predicted,
        }


@dataclass
class HeatingData:
    """Everything the entities show; rebuilt on every update."""

    now: datetime
    zone_temp: float | None = None
    zone_source: str = "none"  # sensors | units | none
    zone_sensors_used: int = 0
    outdoor_temp: float | None = None
    outdoor_source: str = "none"  # sensor | remembered | assumed | none
    heating: tuple[float, ...] = ()
    available: list[int] = field(default_factory=list[int])
    units: list[UnitInfo] = field(default_factory=list[UnitInfo])
    deadline: datetime | None = None
    minutes_to_deadline: float | None = None
    plan: Plan | None = None
    recommended_start: datetime | None = None
    status: str = S_NO_DATA
    summary: str = ""
    problems: list[str] = field(default_factory=list[str])
    one_off: bool = False  # the deadline is a one-off (return) deadline
    setback: bool = False
    winter: bool = True
    inhibited: bool = False
    trusted: bool = False
    run: dict[str, Any] | None = None


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _duration(minutes: float) -> str:
    minutes = max(int(round(minutes)), 0)
    hours, mins = divmod(minutes, 60)
    return f"{hours} h {mins:02d} min" if hours else f"{mins} min"


class PredictiveHeatingCoordinator(DataUpdateCoordinator[HeatingData]):
    """Single place that owns the state of one zone."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {entry.title}",
            config_entry=entry,
            update_interval=timedelta(minutes=UPDATE_INTERVAL_MIN),
        )
        self.entry = entry
        self.templates = TemplateReader(hass)
        conf = {**entry.data, **entry.options}
        self.zone_name: str = conf.get(CONF_NAME) or entry.title or "Zone"
        self.climates: list[str] = list(conf.get(CONF_CLIMATES, []))
        self.indoor_sensors: list[str] = list(conf.get(CONF_INDOOR_SENSORS, []))
        outdoor: Any = conf.get(CONF_OUTDOOR_SENSOR) or []
        # a zone saved before 0.7.2 holds one text, later ones a list
        self.outdoor_sensors: list[str] = [outdoor] if isinstance(outdoor, str) else list(outdoor)
        self.zone_method: str = conf.get(CONF_ZONE_METHOD, "mean")
        self.weekdays: set[int] = {
            WEEKDAY_INDEX[d] for d in conf.get(CONF_WEEKDAYS, DEFAULT_WEEKDAYS) if d in WEEKDAY_INDEX
        }
        self.season_entity: str | None = conf.get(CONF_SEASON_ENTITY)
        self.season_attribute: str = conf.get(CONF_SEASON_ATTRIBUTE, DEFAULT_SEASON_ATTRIBUTE)
        self.inhibit_entity: str | None = conf.get(CONF_INHIBIT_ENTITY)
        self.heating_gap: float = float(conf.get(CONF_HEATING_GAP, DEFAULT_HEATING_GAP))
        self.after_reached: str = conf.get(CONF_AFTER_REACHED, AFTER_HOLD_TARGET)
        self.price_source: str | None = conf.get(CONF_PRICE_ENTITY)
        self.baseline_lead: float = float(conf.get(CONF_BASELINE_LEAD, DEFAULT_BASELINE_LEAD))

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.settings: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.unit_modes: dict[str, str] = {}
        self.unit_models: dict[str, str] = {}
        self.engine = Engine(len(self.climates), self.settings[SETTING_MODEL])
        self.run: dict[str, Any] | None = None
        self.setback_active = False
        self.deadline_once: datetime | None = None
        self.completed_deadline: str | None = None
        self.history_imported = False
        self.savings = Savings()  # estimated savings of the finished scheduled runs
        self.decisions: deque[dict[str, Any]] = deque(maxlen=60)
        self._last_outdoor: tuple[datetime, float] | None = None
        self._outdoor_failed: list[str] = []
        self._signature: tuple[Any, ...] | None = None
        self._importing = False
        self._control_errors: list[str] = []
        self._last_template_error: str | None = None
        self._settle_timer: CALLBACK_TYPE | None = None

    # ------------------------------------------------------------------ lifecycle
    async def async_setup(self) -> None:
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            saved: dict[str, Any] = stored.get("settings") or {}
            for key, default in DEFAULT_SETTINGS.items():
                value = saved.get(key, default)
                self.settings[key] = value if type(value) is type(default) else default
            saved_modes: dict[str, Any] = saved.get(SETTING_UNIT_MODES) or {}
            for entity, mode in saved_modes.items():
                if entity in self.climates and mode in UNIT_MODES:
                    self.unit_modes[entity] = mode
            saved_models: dict[str, Any] = saved.get(SETTING_UNIT_MODELS) or {}
            for entity, model in saved_models.items():
                if entity in self.climates and isinstance(model, str):
                    self.unit_models[entity] = model
            self.engine = Engine.from_dict(
                stored.get("engine"), len(self.climates), self.settings[SETTING_MODEL]
            )
            run = stored.get("run")
            self.run = run if isinstance(run, dict) else None
            self.completed_deadline = stored.get("completed_deadline")
            self.setback_active = bool(stored.get("setback_active"))
            once = dt_util.parse_datetime(str(stored.get("deadline_once") or ""))
            self.deadline_once = once if once and once.tzinfo else None
            self.history_imported = bool(stored.get("history_imported"))
            self.savings = Savings.from_dict(stored.get("savings"))
            remembered: Any = stored.get("last_outdoor")
            if isinstance(remembered, list) and len(cast("list[Any]", remembered)) == 2:
                pair = cast("list[Any]", remembered)
                ts, value = dt_util.parse_datetime(str(pair[0])), _num(pair[1])
                if ts and value is not None:
                    self._last_outdoor = (ts, value)
            saved_decisions: list[Any] = stored.get("decisions") or []
            for item in saved_decisions:
                if isinstance(item, dict):
                    self.decisions.append(cast("dict[str, Any]", item))
        if self.run is not None:
            self.run["applied"] = False  # re-check the units once after a restart
            self.log("resume", f"restart: active run for {self.run.get('deadline')}")
        if not self.history_imported:
            await self.async_import_history()
        self._watch_sources()

    # ------------------------------------------------------------------ source changes
    def _watched_entities(self) -> list[str]:
        """Every entity the zone reads (templates are polled, not watched)."""
        specs = [*self.climates, *self.indoor_sensors, *self.outdoor_sensors, self.season_entity, self.inhibit_entity]
        return sorted({spec for spec in specs if spec and not is_template(spec)})

    def _watch_sources(self) -> None:
        """Refresh as soon as an AC or a sensor goes away or comes back.

        After a restart the first refresh runs before the ACs and sensors have
        reported, so without this the zone would show "no data" until the next
        two-minute poll.
        """
        if (watched := self._watched_entities()) and self.config_entry is not None:
            self.config_entry.async_on_unload(
                async_track_state_change_event(self.hass, watched, self._source_changed)
            )
        if self.hass.state is CoreState.running or self.config_entry is None:
            return  # a reload while running: the first refresh that follows is enough
        if (cancel := async_at_started(self.hass, self._started)) is not None:
            self.config_entry.async_on_unload(cancel)

    @callback
    def _source_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        was_usable = old is not None and old.state.lower() not in BAD_STATES
        is_usable = new is not None and new.state.lower() not in BAD_STATES
        if was_usable != is_usable:  # a value appearing or disappearing, not every reading
            self._request_refresh()

    async def _started(self, hass: HomeAssistant) -> None:
        """Home Assistant finished starting: the integrations behind the sources are up."""
        self._request_refresh()

    def _request_refresh(self) -> None:
        """One refresh a few seconds after the first change, so a burst (four ACs) counts once."""
        if self._settle_timer is None and self.hass.state is not CoreState.stopping:
            self._settle_timer = async_call_later(self.hass, SOURCE_SETTLE_SECONDS, self._settled)

    async def _settled(self, _now: datetime) -> None:
        self._settle_timer = None
        await self.async_refresh()

    async def async_shutdown(self) -> None:
        if self._settle_timer is not None:
            self._settle_timer()
            self._settle_timer = None
        await super().async_shutdown()
        await self._store.async_save(self._payload())

    def _payload(self) -> dict[str, Any]:
        return {
            "settings": {
                **self.settings,
                SETTING_UNIT_MODES: self.unit_modes,
                SETTING_UNIT_MODELS: self.unit_models,
            },
            "engine": self.engine.to_dict(),
            "run": self.run,
            "completed_deadline": self.completed_deadline,
            "setback_active": self.setback_active,
            "deadline_once": self.deadline_once.isoformat() if self.deadline_once else None,
            "history_imported": self.history_imported,
            "savings": self.savings.to_dict(),
            "last_outdoor": (
                [self._last_outdoor[0].isoformat(), self._last_outdoor[1]]
                if self._last_outdoor
                else None
            ),
            "decisions": list(self.decisions),
        }

    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._payload, SAVE_DELAY_S)

    def log(self, event: str, detail: str = "") -> None:
        self.decisions.append(
            {"ts": dt_util.now().isoformat(timespec="seconds"), "event": event, "detail": detail}
        )
        _LOGGER.debug("%s: %s", event, detail)

    # ------------------------------------------------------------------ settings
    def unit_mode(self, entity_id: str) -> str:
        return self.unit_modes.get(entity_id, DEFAULT_UNIT_MODE)

    def unit_model(self, entity_id: str) -> str:
        return self.unit_models.get(entity_id, MODEL_DEFAULT)

    async def async_set_setting(self, key: str, value: Any) -> None:
        if key not in DEFAULT_SETTINGS:
            raise ValueError(f"unknown setting {key}")
        if key == SETTING_MODEL:
            self.engine.select(value)
            value = self.engine.selected
        self.settings[key] = value
        self.log("setting", f"{key}={value}")
        self._schedule_save()
        await self.async_refresh()

    async def async_set_unit_mode(self, entity_id: str, mode: str) -> None:
        if entity_id not in self.climates or mode not in UNIT_MODES:
            raise ValueError(f"cannot set mode {mode} for {entity_id}")
        self.unit_modes[entity_id] = mode
        self.log("unit_mode", f"{entity_id}={mode}")
        self._schedule_save()
        await self.async_refresh()

    async def async_set_unit_model(self, entity_id: str, model: str) -> None:
        if entity_id not in self.climates or (
            model not in (MODEL_DEFAULT, AUTO) and model not in self.engine.models
        ):
            raise ValueError(f"cannot set model {model} for {entity_id}")
        self.unit_models[entity_id] = model
        self.log("unit_model", f"{entity_id}={model}")
        self._schedule_save()
        await self.async_refresh()

    # ------------------------------------------------------------------ reading the house
    def _read_number(self, entity_id: str | None, now: datetime) -> float | None:
        """A number from an entity id, a weather entity (its temperature) or a template."""
        if not entity_id:
            return None
        if is_template(entity_id):
            text = self.templates.text(entity_id)
            return _num(text) if text is not None else None
        state = self.hass.states.get(entity_id)
        if state is None or state.state.lower() in BAD_STATES:
            return None
        if (now - state.last_reported).total_seconds() > STALE_SENSOR_MIN * 60:
            return None
        if entity_id.startswith("weather."):  # the value of a weather entity is its temperature
            value = _num(state.attributes.get("temperature"))
            if value is None:
                return None
            return to_celsius(value, state.attributes.get("temperature_unit"))
        return _num(state.state)

    def _outdoor(self, now: datetime) -> tuple[float | None, str]:
        readings = [self._read_number(e, now) for e in self.outdoor_sensors]
        value, _ = outdoor_temperature(readings, self.zone_method)  # same method as the indoor sensors
        self._outdoor_failed = [e for e, r in zip(self.outdoor_sensors, readings) if not valid_outdoor(r)]
        if value is not None:
            self._last_outdoor = (now, value)  # type: ignore[assignment]
            return value, "sensor"
        if self._last_outdoor:
            age = (now - self._last_outdoor[0]).total_seconds() / 60.0
            return self._last_outdoor[1], "remembered" if age <= OUTDOOR_MEMORY_MIN else "stale"
        return None, "none"

    def _unit_state(self, entity_id: str) -> State | None:
        state = self.hass.states.get(entity_id)
        if state is None or state.state.lower() in BAD_STATES:
            return None
        return state

    def _unit_heating(self, state: State | None) -> bool | None:
        if state is None:
            return None
        return infer_heating(
            state.state,
            _num(state.attributes.get("temperature")),
            _num(state.attributes.get("current_temperature")),
            state.attributes.get("hvac_action"),
            self.heating_gap,
        )

    def _is_winter(self, now: datetime) -> bool:
        if not self.season_entity:
            return True
        if is_template(self.season_entity):  # a template answers "winter" or "summer"
            text = self.templates.text(self.season_entity)
            if text and text.lower() in ("winter", "summer"):
                return text.lower() == "winter"
            return now.month in (11, 12, 1, 2, 3)
        state = self.hass.states.get(self.season_entity)
        value = state.attributes.get(self.season_attribute) if state else None
        if isinstance(value, str) and value.strip():
            return value.strip().lower() == "winter"
        return now.month in (11, 12, 1, 2, 3)  # attribute missing: calendar fallback

    def _is_inhibited(self, problems: list[str]) -> bool:
        """The inhibit source is an entity (``on`` inhibits) or a template (a true answer inhibits)."""
        if not self.inhibit_entity:
            return False
        if is_template(self.inhibit_entity):
            text = self.templates.text(self.inhibit_entity)
            if text is None:
                problems.append("inhibit_unavailable:template")
                return False
            return text.lower() in TRUE_TEXT
        state = self.hass.states.get(self.inhibit_entity)
        if state is None or state.state.lower() in BAD_STATES:
            problems.append(f"inhibit_unavailable:{self.inhibit_entity}")
            return False
        return state.state == "on"

    # ------------------------------------------------------------------ the update
    async def _async_update_data(self) -> HeatingData:
        try:
            return await self._update()
        except Exception as err:  # noqa: BLE001 - never leave the entities without data
            _LOGGER.exception("Unexpected error in the update")
            raise UpdateFailed(f"{type(err).__name__}") from err

    async def _update(self) -> HeatingData:
        now = dt_util.utcnow()
        local = dt_util.now()
        data = HeatingData(now=local)
        problems = data.problems

        # --- the zone temperature: chosen sensors first, the ACs' own sensors as a fallback
        readings = [self._read_number(e, now) for e in self.indoor_sensors]
        used = [e for e, r in zip(self.indoor_sensors, readings) if valid_indoor(r)]
        for entity, reading in zip(self.indoor_sensors, readings):
            if not valid_indoor(reading):
                problems.append(f"indoor_unavailable:{entity}")
        data.zone_temp, data.zone_sensors_used = zone_temperature(readings, self.zone_method)
        data.zone_source = "sensors" if data.zone_temp is not None else "none"
        if data.zone_temp is None:
            unit_temps = [
                _num((s.attributes or {}).get("current_temperature"))
                for s in (self._unit_state(e) for e in self.climates)
                if s is not None
            ]
            data.zone_temp, data.zone_sensors_used = zone_temperature(unit_temps, "median")
            if data.zone_temp is not None:
                data.zone_source = "units"
                problems.append("zone_temperature_from_units")

        # --- outdoor: sensor, else the last value seen, else a mild-winter assumption
        data.outdoor_temp, data.outdoor_source = self._outdoor(now)
        if self.templates.errors:
            problems.append("template_error")
            message = "; ".join(f"{k[:60]}: {v[:120]}" for k, v in self.templates.errors.items())
            if message != self._last_template_error:
                self._last_template_error = message
                self.log("template_error", message)
        else:
            self._last_template_error = None
        if data.outdoor_source != "sensor":
            problems.append("outdoor_unavailable")
        else:  # some of several sources work: name the ones that do not
            problems.extend(f"outdoor_unavailable:{e[:60]}" for e in self._outdoor_failed)
        plan_outdoor = data.outdoor_temp
        if plan_outdoor is None:
            plan_outdoor, data.outdoor_source = ASSUMED_OUTDOOR, "assumed"
            problems.append("outdoor_assumed")

        # --- the units
        heating: list[float] = []
        heating_known = True
        for index, entity in enumerate(self.climates):
            state = self._unit_state(entity)
            is_heating = self._unit_heating(state)
            if state is None:
                problems.append(f"unit_unavailable:{entity}")
            elif state.state in HEAT_MODES:
                # only units that are already on in a heating mode take part: this
                # integration changes setpoint and fan speed, never power or mode
                data.available.append(index)
            if is_heating is None:
                heating_known = False
            heating.append(1.0 if is_heating else 0.0)
        data.heating = tuple(heating)

        data.winter = self._is_winter(local)
        data.inhibited = self._is_inhibited(problems)
        data.trusted = self.engine.active.ready

        # --- learning: only complete, trustworthy samples; a change in what feeds the
        # zone temperature (a sensor dropping out) would look like a jump, so it ends the window
        signature = (tuple(used), data.zone_source, tuple(data.available))
        if signature != self._signature:
            self.engine.builder.reset()
            self._signature = signature
        learn_ok = (
            heating_known
            and data.zone_source == "sensors"
            and data.outdoor_source in ("sensor", "remembered")
        )
        if not self._importing:
            self.engine.ingest(
                Sample(
                    now,
                    data.zone_temp if learn_ok else None,
                    data.outdoor_temp if learn_ok else None,
                    data.heating,
                )
            )

        # --- plan, then the per-unit view, then (maybe) act
        self._plan(data, local, plan_outdoor)
        self._control_errors = []
        await self._one_off_housekeeping(data, local)
        if self.run is not None or self._should_start(data):
            await self._control(data, local)
        data.problems.extend(self._control_errors)
        data.run = self.run
        if self.run is not None:
            data.status = S_HEATING
        self._build_units(data, local)
        data.summary = self._summary(data)

        self._schedule_save()
        return data

    # ------------------------------------------------------------------ planning
    def _participating(self, data: HeatingData) -> list[int]:
        return [
            i for i in data.available if self.unit_mode(self.climates[i]) != UNIT_DISABLED
        ]

    def _unit_keys(self) -> list[str | None]:
        keys: list[str | None] = []
        for entity in self.climates:
            choice = self.unit_model(entity)
            keys.append(None if choice == MODEL_DEFAULT else choice)
        return keys

    def _floor(self, data: HeatingData) -> float | None:
        """The room temperature the units' own thermostats are holding right now."""
        setpoints: list[float] = []
        for index in data.available:
            state = self._unit_state(self.climates[index])
            value = _num(state.attributes.get("temperature")) if state else None
            if value is not None:
                setpoints.append(value)
        return max(setpoints) - HOLD_DROOP if setpoints else None

    def _pick_deadline(self, local: datetime) -> tuple[datetime | None, bool]:
        """(deadline, is_one_off): a pending one-off deadline wins over the schedule.

        With the Schedule switch off the recurring deadline is still the reference for the
        recommendation and the learning; it is just never acted on (see _should_start).
        """
        once = self.deadline_once
        if once is not None:
            grace = DEADLINE_GRACE_MIN if self.run is not None else 0.0
            if local <= once + timedelta(minutes=grace):
                return once, True
        if not self.weekdays:
            return None, False  # no day selected
        tz = dt_util.get_default_time_zone()
        grace = DEADLINE_GRACE_MIN if self.run is not None else 0.0
        try:
            at = time.fromisoformat(str(self.settings[SETTING_DEADLINE]))
        except ValueError:
            at = time.fromisoformat(str(DEFAULT_SETTINGS[SETTING_DEADLINE]))
        return next_deadline(local, at, self.weekdays, tz, grace), False

    def _plan(self, data: HeatingData, local: datetime, outdoor: float) -> None:
        data.setback = self.setback_active
        data.deadline, data.one_off = self._pick_deadline(local)
        if data.deadline is None:
            data.status = S_NO_DEADLINE
            return
        data.minutes_to_deadline = (data.deadline - local).total_seconds() / 60.0

        if not self.settings[SETTING_ENABLED]:
            data.status = S_DISABLED
            return
        if data.zone_temp is None:
            data.status = S_NO_DATA
            return

        margin = float(self.settings[SETTING_MARGIN])
        if not data.trusted:
            margin = max(margin, UNTRUSTED_MARGIN_MIN)
            data.problems.append("model_learning")
        data.plan = self.engine.plan(
            self._participating(data),
            data.zone_temp,
            outdoor,
            float(self.settings[SETTING_TARGET]),
            max(data.minutes_to_deadline, 0.0),
            margin,
            unit_keys=self._unit_keys(),
            floor=self._floor(data),
        )
        plan = data.plan
        data.status = plan.status
        if plan.start_in_min is not None:
            data.recommended_start = local + timedelta(minutes=plan.start_in_min)
        if not data.one_off:  # a one-off (return) deadline is an explicit request
            if not data.winter:
                data.status = S_NOT_WINTER
            elif self.setback_active:
                data.status = S_SETBACK

    def _build_units(self, data: HeatingData, local: datetime) -> None:
        plan = data.plan
        chosen: set[int] = set(plan.chosen.units) if plan and plan.chosen else set()
        needed = bool(plan) and plan.status != STATUS_NO_HEATING_NEEDED
        participating = set(self._participating(data))
        run_units: set[int] = set(self.run["units"]) if self.run else set()
        solo = {c.units[0]: c for c in (plan.candidates if plan else []) if len(c.units) == 1}
        for index, entity in enumerate(self.climates):
            state = self._unit_state(entity)
            raw = self.hass.states.get(entity)
            info = UnitInfo(
                entity_id=entity,
                name=raw.name if raw else entity,
                available=state is not None,
                mode=self.unit_mode(entity),
                model_choice=self.unit_model(entity),
            )
            key = self.engine.resolve(
                None if info.model_choice == MODEL_DEFAULT else info.model_choice
            )
            info.model_key = key
            info.model_label = self.engine.models[key].label
            if state is not None:
                info.hvac_mode = state.state
                info.setpoint = _num(state.attributes.get("temperature"))
                info.unit_temp = _num(state.attributes.get("current_temperature"))
                info.fan_mode = state.attributes.get("fan_mode")
                info.heating = self._unit_heating(state)
                if state.state == "off":
                    info.activity = A_OFF
                elif state.state in HEAT_MODES:
                    info.activity = (
                        A_HEATING if info.heating else A_IDLE if info.heating is False else A_OTHER
                    )
                else:
                    info.activity = A_OTHER
            info.controlled = index in run_units
            if state is None:
                info.role = R_UNAVAILABLE
            elif info.mode == UNIT_DISABLED:
                info.role = R_DISABLED
            elif state.state not in HEAT_MODES:
                info.role = R_NOT_ON
            elif index in participating and needed and index in chosen:
                info.role = R_IN_PLAN
            else:
                info.role = R_NOT_NEEDED
            if plan and info.role == R_IN_PLAN and plan.start_in_min is not None:
                info.planned_start = local + timedelta(minutes=plan.start_in_min)
            cand = solo.get(index)
            if cand is not None:
                info.solo_feasible = cand.feasible
                info.solo_predicted = round(cand.predicted_at_deadline, 2)
                if cand.feasible and cand.latest_wait_min is not None:
                    info.solo_start = local + timedelta(minutes=cand.latest_wait_min)
                    info.solo_heating_minutes = cand.heating_minutes
            data.units.append(info)

    def _summary(self, data: HeatingData) -> str:
        """One human sentence describing what the zone is doing and why."""
        name = self.zone_name
        target = float(self.settings[SETTING_TARGET])
        temp = f"{data.zone_temp:.1f} °C" if data.zone_temp is not None else "unknown"
        if not self.settings[SETTING_ENABLED]:
            return f"{name}: disabled."
        if data.status == S_NO_DEADLINE:
            return f"{name}: no deadline (no day selected)."
        if data.zone_temp is None:
            return f"{name}: no usable temperature (all sensors and ACs unavailable)."
        deadline = data.deadline.strftime("%a %H:%M") if data.deadline else "?"
        base = f"{name}: {temp}, target {target:.1f} °C by {deadline}"
        if data.one_off:
            base += " (return warm-up)"
        elif not self.settings[SETTING_SCHEDULE]:
            base += " (Schedule is off: recommendation only, nothing is started)"
        if data.status == S_HEATING and self.run:
            names = [u.name for u in data.units if u.controlled]
            return f"{base}. Heating now with {', '.join(names) or 'no unit'}."
        if data.status == S_NOT_WINTER:
            return f"{base}. Not winter: no heating is started."
        if data.status == S_SETBACK:
            return (
                f"{name}: {temp}, setback (house empty, setpoint "
                f"{float(self.settings[SETTING_SETBACK_TEMP]):.0f} °C); no scheduled warm-up."
            )
        plan = data.plan
        if plan is None:
            return f"{base}."
        if plan.status == STATUS_NO_HEATING_NEEDED:
            return f"{base}. No heating needed: it will stay warm enough."
        names = ", ".join(u.name for u in data.units if u.role == R_IN_PLAN) or "no unit"
        if plan.status in (STATUS_WAITING, STATUS_START_NOW) and data.recommended_start:
            when = data.recommended_start.strftime("%H:%M")
            lead = _duration(plan.start_in_min or 0)
            text = (
                f"{base}. Start {names} at {when} (in {lead}), "
                f"heating {_duration(plan.heating_minutes or 0)}, "
                f"predicted {plan.predicted_at_deadline:.1f} °C"
            )
        elif plan.status == STATUS_NO_UNITS or not names or names == "no unit":
            return f"{base}. No AC unit is on in a heating mode (units that are off are never switched on)."
        else:
            text = (
                f"{base}. The deadline is at risk: start {names} now, "
                f"predicted only {plan.predicted_at_deadline:.1f} °C"
            )
        if self.unit_mode_summary(data) == "observe":
            text += " (observe only: nothing will be switched)"
        return text + "."

    def unit_mode_summary(self, data: HeatingData) -> str:
        """"control" if at least one planned unit would be commanded, else "observe"."""
        plan = data.plan
        if plan and plan.chosen:
            for i in plan.chosen.units:
                if self.unit_mode(self.climates[i]) == UNIT_CONTROL:
                    return "control"
        return "observe"

    # ------------------------------------------------------------------ control
    def _controllable(self, data: HeatingData) -> list[int]:
        plan = data.plan
        if plan is None or plan.chosen is None:
            return []
        return [i for i in plan.chosen.units if self.unit_mode(self.climates[i]) == UNIT_CONTROL]

    def _should_start(self, data: HeatingData) -> bool:
        plan = data.plan
        if plan is None or data.deadline is None or not self._controllable(data):
            return False
        if not self.settings[SETTING_ENABLED]:
            return False
        if data.inhibited or data.zone_temp is None:
            return False
        if not data.one_off and not self.settings[SETTING_SCHEDULE]:
            return False  # Schedule off: everything is measured and planned, nothing is applied
        if not data.one_off and (not data.winter or self.setback_active):
            return False  # scheduled runs: winter only, never while the house is in setback
        if self.completed_deadline == data.deadline.isoformat():
            return False
        if plan.status == STATUS_NO_HEATING_NEEDED:
            return False
        if plan.status == STATUS_WAITING:
            return plan.start_in_min is not None and plan.start_in_min <= UPDATE_INTERVAL_MIN
        return plan.status in (STATUS_START_NOW, STATUS_AT_RISK, STATUS_UNREACHABLE)

    async def _control(self, data: HeatingData, local: datetime) -> None:
        if self.run is None:
            plan = data.plan
            assert plan is not None and plan.chosen is not None and data.deadline is not None
            self.run = {
                "deadline": data.deadline.isoformat(),
                "started": local.isoformat(timespec="seconds"),
                "units": self._controllable(data),
                "t_start": data.zone_temp,
                "t_out": data.outdoor_temp,
                "predicted_at_deadline": plan.predicted_at_deadline,
                "predicted_minutes": plan.heating_minutes,
                "model": self.engine.active_key,
                "reason": "schedule",
                "applied": False,
                "retries": 0,
            }
            if self.price_source:
                price = self._read_price()
                self.run["energy"] = {"kwh": 0.0, "cost": 0.0, "unpriced": 0.0, "price_start": price, "price": price, "last": {}}
            self.log(
                "start",
                f"units={self.run['units']} from {data.zone_temp:.1f} predicted "
                f"{plan.predicted_at_deadline:.1f} at deadline ({self.engine.active_key})",
            )
        run = self.run
        assert run is not None
        self._account_energy(run)
        target = float(self.settings[SETTING_TARGET])

        started = dt_util.parse_datetime(run["started"]) or local
        deadline = dt_util.parse_datetime(run["deadline"]) or local
        elapsed = (local - started).total_seconds() / 60.0

        manual = run.get("reason") == "manual"
        if not manual and (not self.settings[SETTING_ENABLED] or data.inhibited):
            await self._finish("aborted", data, local, restore=False)
            return
        if not manual:
            # a unit set back to observe/disabled stops being managed immediately
            kept: list[int] = run["units"]
            run["units"] = [
                i for i in kept if self.unit_mode(self.climates[i]) == UNIT_CONTROL
            ]
            if not run["units"]:
                await self._finish("aborted", data, local, restore=False)
                return
        if data.zone_temp is not None and data.zone_temp >= target - TOLERANCE:
            await self._finish("reached", data, local)
            return
        if elapsed > RUN_TIMEOUT_MIN or (
            not manual and local > deadline + timedelta(minutes=DEADLINE_GRACE_MIN)
        ):
            await self._finish("timeout", data, local)
            return
        # apply on start, once after a restart, and retry a couple of times
        if not run.get("applied") or (not self._units_ok(run) and run.get("retries", 0) < 2):
            if run.get("applied"):
                run["retries"] = run.get("retries", 0) + 1
            await self._apply(run)
            run["applied"] = True

    def _units_ok(self, run: dict[str, Any]) -> bool:
        """True when every managed unit already has the warm-up setpoint and fan."""
        setpoint = float(self.settings[SETTING_SETPOINT])
        run_indexes: list[int] = run["units"]
        for index in run_indexes:
            state = self._unit_state(self.climates[index])
            if state is None or state.state not in HEAT_MODES:
                continue  # nothing can be done for it: never power a unit on
            current = _num(state.attributes.get("temperature"))
            if current is None or abs(current - setpoint) > 0.01:
                return False
            fans: list[str] = state.attributes.get("fan_modes") or []
            if FAN_WHILE_HEATING in fans and state.attributes.get("fan_mode") != FAN_WHILE_HEATING:
                return False
        return True

    async def _call(self, service: str, entity_id: str, **fields: Any) -> bool:
        if service not in ALLOWED_SERVICES:  # defence in depth: never power or re-mode a unit
            raise ValueError(f"climate.{service} is not allowed")
        change = self._describe_change(service, entity_id, fields)
        try:
            await self.hass.services.async_call(
                "climate", service, {"entity_id": entity_id, **fields}, blocking=True
            )
        except HomeAssistantError as err:
            self._control_errors.append(f"control_failed:{entity_id}:{service}")
            self.log("error", f"{service} {entity_id}: {type(err).__name__}")
            self._logbook(entity_id, f"could not {change}")
            return False
        self._logbook(entity_id, change)
        return True

    def _describe_change(self, service: str, entity_id: str, fields: dict[str, Any]) -> str:
        """What a command does, for the unit's activity: 'set the temperature from 22 to 18 °C'."""
        state = self.hass.states.get(entity_id)
        attributes: Mapping[str, Any] = state.attributes if state is not None else {}
        if service == "set_temperature":
            before = _num(attributes.get("temperature"))
            was = f" from {before:g}" if before is not None else ""
            return f"set the temperature{was} to {float(fields['temperature']):g} °C"
        before_fan = attributes.get("fan_mode")
        was = f" from {before_fan}" if before_fan else ""
        return f"set the fan{was} to {fields['fan_mode']}"

    def _logbook(self, entity_id: str, message: str) -> None:
        """Show the command in the unit's activity, so it is clear who changed it."""
        async_log_entry(
            self.hass,
            name=f"Predictive Heating ({self.zone_name})",
            message=message,
            domain=DOMAIN,
            entity_id=entity_id,
        )

    async def _apply(self, run: dict[str, Any]) -> None:
        """Set warm-up setpoint and fan speed, only where they differ.

        The power state and the hvac mode are never touched: a unit that is off, or
        in a mode other than heating, is left exactly as it is.
        """
        setpoint = float(self.settings[SETTING_SETPOINT])
        run_indexes: list[int] = run["units"]
        for index in run_indexes:
            entity = self.climates[index]
            state = self._unit_state(entity)
            if state is None:
                self._control_errors.append(f"control_failed:{entity}:unavailable")
                continue
            if state.state not in HEAT_MODES:
                self.log("skip", f"{entity} is {state.state}: not powered on by the integration")
                continue
            current = _num(state.attributes.get("temperature"))
            if current is None or abs(current - setpoint) > 0.01:
                await self._call("set_temperature", entity, temperature=setpoint)
            fan_modes: list[str] = state.attributes.get("fan_modes") or []
            if FAN_WHILE_HEATING in fan_modes and state.attributes.get("fan_mode") != FAN_WHILE_HEATING:
                await self._call("set_fan_mode", entity, fan_mode=FAN_WHILE_HEATING)

    async def _settle(self, run: dict[str, Any], hold_target: bool) -> None:
        """When the target is reached: quiet fan, and optionally hold the target."""
        target = float(self.settings[SETTING_TARGET])
        run_indexes: list[int] = run["units"]
        for index in run_indexes:
            entity = self.climates[index]
            state = self._unit_state(entity)
            if state is None or state.state not in HEAT_MODES:
                continue  # off / other mode: left alone
            fan_modes: list[str] = state.attributes.get("fan_modes") or []
            if (
                state.attributes.get("fan_mode") == FAN_WHILE_HEATING
                and FAN_WHEN_REACHED in fan_modes
            ):
                await self._call("set_fan_mode", entity, fan_mode=FAN_WHEN_REACHED)
            if hold_target:
                current = _num(state.attributes.get("temperature"))
                if current is None or abs(current - target) > 0.01:
                    await self._call("set_temperature", entity, temperature=target)

    async def _finish(
        self, result: str, data: HeatingData, local: datetime, restore: bool = True
    ) -> None:
        run = self.run
        assert run is not None
        if restore:
            hold = result == "reached" and self.after_reached == AFTER_HOLD_TARGET
            await self._settle(run, hold_target=hold)
        started = dt_util.parse_datetime(run["started"]) or local
        outcome: dict[str, Any] = {
            "deadline": run["deadline"],
            "result": result,
            "reason": run.get("reason"),
            "started": run["started"],
            "ended": local.isoformat(timespec="seconds"),
            "minutes": round((local - started).total_seconds() / 60.0, 1),
            "units": [self.climates[i] for i in run["units"]],
            "t_start": run.get("t_start"),
            "t_end": data.zone_temp,
            "t_out": run.get("t_out"),
            "predicted_minutes": run.get("predicted_minutes"),
            "predicted_at_deadline": run.get("predicted_at_deadline"),
            "model": run.get("model"),
        }
        if result in ("reached", "timeout") and run.get("reason") == "schedule":
            self._record_saving(run, outcome)
        self.engine.outcomes.add(outcome)
        if result in ("reached", "timeout") and run.get("reason") != "manual":
            self.completed_deadline = run["deadline"]
        self.log("finish", f"{result} after {outcome['minutes']} min at {data.zone_temp}")
        self.run = None

    # ------------------------------------------------------------------ energy and savings
    def _energy_sensor(self, climate: str) -> str | None:
        """The energy counter (kWh) of an AC unit: the one that belongs to the same device."""
        registry = er.async_get(self.hass)
        entry = registry.async_get(climate)
        if entry is None or entry.device_id is None:
            return None
        found: list[tuple[bool, str]] = []
        for other in er.async_entries_for_device(registry, entry.device_id):
            if other.domain != "sensor":
                continue
            state = self.hass.states.get(other.entity_id)
            attributes: Mapping[str, Any] = state.attributes if state is not None else {}
            device_class = attributes.get("device_class") or other.device_class or other.original_device_class
            unit = attributes.get("unit_of_measurement") or other.unit_of_measurement
            if device_class != "energy" or to_kwh(1.0, unit) is None:
                continue
            counter = attributes.get("state_class") == "total_increasing"
            found.append((not counter, other.entity_id))  # a cumulative counter first
        return min(found)[1] if found else None

    def _read_kwh(self, entity_id: str) -> float | None:
        state = self._unit_state(entity_id)
        value = _num(state.state) if state is not None else None
        return None if value is None else to_kwh(value, state.attributes.get("unit_of_measurement") if state else None)

    def _read_price(self) -> float | None:
        """The price of one kWh right now, from the price entity or template."""
        spec = self.price_source
        if not spec:
            return None
        if is_template(spec):
            text = self.templates.text(spec)
            value = _num(text) if text is not None else None
        else:
            state = self._unit_state(spec)
            value = _num(state.state) if state is not None else None
        return value if value is not None and value >= 0 else None

    def _account_energy(self, run: dict[str, Any]) -> None:
        """Add what the run's AC units used since the last update, priced at the price now."""
        book: Any = run.get("energy")
        if not isinstance(book, dict):
            return  # savings are off, or the run started before they were
        energy = cast("dict[str, Any]", book)
        price = self._read_price()
        if price is not None:
            energy["price"] = price
        price = energy.get("price")
        last: dict[str, float] = energy["last"]
        for index in cast("list[int]", run["units"]):
            sensor = self._energy_sensor(self.climates[index])
            reading = self._read_kwh(sensor) if sensor else None
            if sensor is None or reading is None:
                continue
            used = energy_delta(last.get(sensor), reading)
            last[sensor] = reading
            if used <= 0:
                continue
            energy["kwh"] += used
            if price is None:
                energy["unpriced"] += used
            else:
                energy["cost"] += used * price

    def _record_saving(self, run: dict[str, Any], outcome: dict[str, Any]) -> None:
        """Estimate what a finished scheduled run saved against a run started at a fixed time."""
        book: Any = run.get("energy")
        if not isinstance(book, dict):
            return
        energy = cast("dict[str, Any]", book)
        kwh, minutes, price = float(energy["kwh"]), float(outcome["minutes"]), energy.get("price_start")
        if price is None:
            price = energy.get("price")
        if kwh <= 0 or minutes < MIN_RUN_MINUTES or price is None or energy["unpriced"] > 0:
            self.log("savings", "run not counted: no complete energy and price reading")
            return
        cost = float(energy["cost"])
        saving = self.savings.add(kwh, cost, reference_cost(kwh, minutes, self.baseline_lead, float(price)))
        outcome["energy_kwh"] = round(kwh, 3)
        outcome["cost"] = round(cost, 3)
        outcome["estimated_saving"] = round(saving, 3)
        self.log("savings", f"{kwh:.2f} kWh, cost {cost:.3f}, estimated saving {saving:.3f}")

    async def _one_off_housekeeping(self, data: HeatingData, local: datetime) -> None:
        """After a one-off (return) deadline: leave the ACs at the target, then forget it."""
        once = self.deadline_once
        if once is None or self.run is not None:
            return
        key = once.isoformat()
        if local >= once and self.completed_deadline != key:
            # nothing needed heating (or it was never started): still end at the target
            if not data.inhibited:
                units = [
                    i for i in data.available if self.unit_mode(self.climates[i]) == UNIT_CONTROL
                ]
                await self._settle({"units": units}, hold_target=True)
            self.completed_deadline = key
            self.log("return", "one-off deadline reached, units left at the target")
        if self.completed_deadline == key and local >= once:
            self.deadline_once = None

    # ------------------------------------------------------------------ user actions
    def _control_units(self, data: HeatingData | None = None) -> list[int]:
        """Units that are on in a heating mode and set to control (the only ones ever commanded)."""
        data = data or self.data
        available = data.available if data else []
        return [i for i in available if self.unit_mode(self.climates[i]) == UNIT_CONTROL]

    async def async_set_deadline(
        self, at_time: time | None = None, once: datetime | None = None
    ) -> None:
        """Change the recurring deadline time and/or set a one-off (return) deadline."""
        if at_time is None and once is None:
            raise ValueError("a time or a one-off date and time is required")
        if at_time is not None:
            self.settings[SETTING_DEADLINE] = at_time.strftime("%H:%M")
            self.log("deadline", f"recurring {self.settings[SETTING_DEADLINE]}")
        if once is not None:
            if once.tzinfo is None:
                once = once.replace(tzinfo=dt_util.get_default_time_zone())
            self.deadline_once = max(once, dt_util.now())
            self.setback_active = False  # somebody is coming back: the house is no longer empty
            self.completed_deadline = None if self.completed_deadline == self.deadline_once.isoformat() else self.completed_deadline
            self.log("deadline", f"one-off {self.deadline_once.isoformat(timespec='minutes')}")
        self._schedule_save()
        await self.async_refresh()

    async def async_clear_one_off(self) -> None:
        if self.deadline_once is not None:
            self.deadline_once = None
            self.log("deadline", "one-off deadline cleared")
            self._schedule_save()
            await self.async_refresh()

    async def async_setback(self, temperature: float | None = None) -> bool:
        """The house is empty: lower the setpoint and quiet the fan of the controlled units.

        Only setpoint and fan are written; units that are off are left alone.  Ignored
        while a return deadline is pending (somebody is on the way home).
        """
        local = dt_util.now()
        if self.deadline_once is not None and local <= self.deadline_once:
            self.log("setback", "ignored: a return deadline is pending")
            return False
        temp = float(temperature if temperature is not None else self.settings[SETTING_SETBACK_TEMP])
        if self.run is not None:
            await self._finish("aborted", self.data or HeatingData(now=local), local, restore=False)
        self.setback_active = True
        self._control_errors = []
        for index in self._control_units():
            entity = self.climates[index]
            state = self._unit_state(entity)
            if state is None or state.state not in HEAT_MODES:
                continue
            low = _num(state.attributes.get("min_temp"))
            high = _num(state.attributes.get("max_temp"))
            wanted = min(max(temp, low if low is not None else temp), high if high is not None else temp)
            current = _num(state.attributes.get("temperature"))
            if current is None or abs(current - wanted) > 0.01:
                await self._call("set_temperature", entity, temperature=wanted)
            fan_modes: list[str] = state.attributes.get("fan_modes") or []
            if FAN_SETBACK in fan_modes and state.attributes.get("fan_mode") != FAN_SETBACK:
                await self._call("set_fan_mode", entity, fan_mode=FAN_SETBACK)
        self.log("setback", f"on at {temp:.0f} °C")
        self._schedule_save()
        await self.async_refresh()
        return True

    async def async_end_setback(self) -> None:
        if self.setback_active:
            self.setback_active = False
            self.log("setback", "ended (nothing restored)")
            self._schedule_save()
            await self.async_refresh()

    async def async_heat_now(self) -> None:
        """Start a manual run with every controlled unit (ignores the schedule and the setback)."""
        local = dt_util.now()
        data = self.data
        units = self._control_units(data)
        if self.setback_active:
            # somebody is home: the house is not empty any more, whether or not an AC is on
            self.setback_active = False
            self.log("setback", "ended by heat now")
            self._schedule_save()
        if self.run is not None or not units:
            self.log("heat_now", "nothing to do: no unit in control mode that is on")
            if not units:
                await self.async_refresh()
            return
        self.run = {
            "deadline": (local + timedelta(minutes=RUN_TIMEOUT_MIN)).isoformat(),
            "started": local.isoformat(timespec="seconds"),
            "units": units,
            "t_start": data.zone_temp if data else None,
            "t_out": data.outdoor_temp if data else None,
            "predicted_at_deadline": None,
            "predicted_minutes": None,
            "model": self.engine.active_key,
            "reason": "manual",
            "applied": False,
            "retries": 0,
        }
        self.log("start", "manual heat now")
        await self.async_refresh()

    async def async_cancel_run(self) -> None:
        if self.run is not None:
            self.log("cancel", "run cancelled by the user")
            self.run = None
            self._schedule_save()
            await self.async_refresh()

    async def async_reset_model(self, model: str | None = None) -> None:
        if model:
            if model in self.engine.models:
                self.engine.models[model].reset()
                self.engine.errors[model].errors.clear()
        else:
            selected = self.engine.selected
            self.engine = Engine(len(self.climates), selected)
        self.log("reset", model or "all models")
        self._schedule_save()
        await self.async_refresh()

    # ------------------------------------------------------------------ history import
    async def async_import_history(self, days: int = HISTORY_DAYS) -> int:
        """Teach the models from the recorder so the first days are not blind."""
        self._importing = True
        try:
            end = dt_util.utcnow()
            start = end - timedelta(days=days)
            # templates have no history of their own: those sources start learning live
            entity_ids = [*self.climates, *(e for e in self.indoor_sensors if not is_template(e))]
            entity_ids.extend(e for e in self.outdoor_sensors if not is_template(e))
            history = await get_instance(self.hass).async_add_executor_job(
                partial(
                    get_significant_states,
                    self.hass,
                    start,
                    end,
                    entity_ids,
                    include_start_time_state=True,
                    significant_changes_only=False,
                    minimal_response=False,
                    no_attributes=False,
                )
            )
            samples = self._history_to_samples(history, start, end)
            learned = await self.hass.async_add_executor_job(self.engine.ingest_many, samples)
            self.history_imported = True
            self.log("history", f"{len(samples)} samples, {learned} windows learned")
            self._schedule_save()
            return learned
        except Exception as err:  # noqa: BLE001 - recorder trouble must not stop the integration
            _LOGGER.warning("History import failed: %s", type(err).__name__)
            self.log("history", f"failed: {type(err).__name__}")
            return 0
        finally:
            self._importing = False

    def _history_to_samples(
        self, history: dict[str, list[Any]], start: datetime, end: datetime
    ) -> list[Sample]:
        def series(entity_id: str | None) -> list[tuple[datetime, float | None]]:
            out: list[tuple[datetime, float | None]] = []
            for state in history.get(entity_id or "", []):
                bad = state.state.lower() in BAD_STATES
                value = state.state
                if (entity_id or "").startswith("weather."):  # its temperature is an attribute
                    value = state.attributes.get("temperature")
                out.append((state.last_updated, None if bad else _num(value)))
            return out

        def merged_series(
            parts: list[list[tuple[datetime, float | None]]],
        ) -> list[tuple[datetime, float | None]]:
            """Several outdoor sources become one series, combined as live (``first`` keeps the order)."""
            if len([p for p in parts if p]) < 2:
                return next((p for p in parts if p), cast("list[tuple[datetime, float | None]]", []))
            times = sorted({t for part in parts for t, _ in part})
            latest: list[float | None] = [None] * len(parts)
            index = [0] * len(parts)
            out: list[tuple[datetime, float | None]] = []
            for t in times:
                for i, part in enumerate(parts):
                    while index[i] < len(part) and part[index[i]][0] <= t:
                        latest[i] = part[index[i]][1]
                        index[i] += 1
                known = [v for v in latest if valid_outdoor(v)]
                out.append((t, combine(known, self.zone_method) if known else None))
            return out

        units: list[UnitHistory] = []
        for entity in self.climates:
            unit = UnitHistory()
            for state in history.get(entity, []):
                attrs = state.attributes
                bad = state.state.lower() in BAD_STATES
                # a bad row is kept: it ends the previous value and marks an outage
                unit.climate.append(
                    ClimateRow(
                        state.last_updated,
                        "unavailable" if bad else state.state,
                        None if bad else _num(attrs.get("temperature")),
                        None if bad else attrs.get("hvac_action"),
                    )
                )
                unit.temperature.append(
                    (state.last_updated, None if bad else _num(attrs.get("current_temperature")))
                )
            units.append(unit)
        return build_samples(
            start,
            end,
            HISTORY_STEP_MIN,
            [series(e) for e in self.indoor_sensors],
            merged_series([series(e) for e in self.outdoor_sensors]),
            units,
            self.zone_method,
            self.heating_gap,
        )
