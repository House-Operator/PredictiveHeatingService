"""Coordinator: samples the house, learns, plans and (only if allowed) acts."""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from functools import partial
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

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
    DEADLINE_GRACE_MIN,
    DEFAULT_HEATING_GAP,
    DEFAULT_SEASON_ATTRIBUTE,
    DEFAULT_SETTINGS,
    DEFAULT_WEEKDAYS,
    DOMAIN,
    FAN_WHEN_REACHED,
    FAN_WHILE_HEATING,
    HISTORY_DAYS,
    HISTORY_STEP_MIN,
    MODE_CONTROL,
    MODES,
    REQUIRED_SAMPLE_AGE_MIN,
    RUN_TIMEOUT_MIN,
    SAVE_DELAY_S,
    SETTING_DEADLINE,
    SETTING_ENABLED,
    SETTING_MARGIN,
    SETTING_MODE,
    SETTING_MODEL,
    SETTING_SETPOINT,
    SETTING_TARGET,
    STORAGE_VERSION,
    UPDATE_INTERVAL_MIN,
    WEEKDAY_INDEX,
)
from .core.engine import AUTO, Engine
from .core.heating import HEAT_MODES, infer_heating
from .core.history import ClimateRow, UnitHistory, build_samples
from .core.predictor import (
    STATUS_AT_RISK,
    STATUS_NO_HEATING_NEEDED,
    STATUS_START_NOW,
    STATUS_UNREACHABLE,
    STATUS_WAITING,
    TOLERANCE,
    Plan,
)
from .core.schedule import next_deadline
from .core.windows import Sample
from .core.zone import valid_indoor, valid_outdoor, zone_temperature

_LOGGER = logging.getLogger(__name__)

BAD_STATES = ("unavailable", "unknown", "none", "")
UNTRUSTED_MARGIN_MIN = 30.0  # used instead of the margin while the model is still learning
STALE_SENSOR_MIN = 90.0  # a sensor that has not reported for this long is ignored
OUTDOOR_MEMORY_MIN = 180.0  # last known outdoor value is reused for this long

# controller states shown to the user
S_DISABLED = "disabled"
S_NO_DATA = "no_data"
S_NOT_WINTER = "not_winter"
S_NO_DEADLINE = "no_deadline"
S_HEATING = "heating"


@dataclass
class HeatingData:
    """Everything the entities show; rebuilt on every update."""

    now: datetime
    zone_temp: float | None = None
    zone_sensors_used: int = 0
    outdoor_temp: float | None = None
    heating: tuple[float, ...] = ()
    available: list[int] = field(default_factory=list)
    deadline: datetime | None = None
    minutes_to_deadline: float | None = None
    plan: Plan | None = None
    recommended_start: datetime | None = None
    status: str = S_NO_DATA
    problems: list[str] = field(default_factory=list)
    winter: bool = True
    inhibited: bool = False
    trusted: bool = False
    run: dict[str, Any] | None = None


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


class PredictiveHeatingCoordinator(DataUpdateCoordinator[HeatingData]):
    """Single place that owns the state of the controller."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=UPDATE_INTERVAL_MIN),
        )
        self.entry = entry
        conf = {**entry.data, **entry.options}
        self.climates: list[str] = list(conf.get(CONF_CLIMATES, []))
        self.indoor_sensors: list[str] = list(conf.get(CONF_INDOOR_SENSORS, []))
        self.outdoor_sensor: str | None = conf.get(CONF_OUTDOOR_SENSOR)
        self.zone_method: str = conf.get(CONF_ZONE_METHOD, "mean")
        self.weekdays: set[int] = {
            WEEKDAY_INDEX[d] for d in conf.get(CONF_WEEKDAYS, DEFAULT_WEEKDAYS) if d in WEEKDAY_INDEX
        }
        self.season_entity: str | None = conf.get(CONF_SEASON_ENTITY)
        self.season_attribute: str = conf.get(CONF_SEASON_ATTRIBUTE, DEFAULT_SEASON_ATTRIBUTE)
        self.inhibit_entity: str | None = conf.get(CONF_INHIBIT_ENTITY)
        self.heating_gap: float = float(conf.get(CONF_HEATING_GAP, DEFAULT_HEATING_GAP))

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.settings: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.engine = Engine(len(self.climates), self.settings[SETTING_MODEL])
        self.run: dict[str, Any] | None = None
        self.completed_deadline: str | None = None
        self.history_imported = False
        self.decisions: deque[dict[str, Any]] = deque(maxlen=60)
        self._last_outdoor: tuple[datetime, float] | None = None
        self._importing = False
        self._control_errors: list[str] = []

    # ------------------------------------------------------------------ lifecycle
    async def async_setup(self) -> None:
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            for key, default in DEFAULT_SETTINGS.items():
                value = (stored.get("settings") or {}).get(key, default)
                self.settings[key] = value if type(value) is type(default) else default
            if self.settings[SETTING_MODE] not in MODES:
                self.settings[SETTING_MODE] = DEFAULT_SETTINGS[SETTING_MODE]
            self.engine = Engine.from_dict(
                stored.get("engine"), len(self.climates), self.settings[SETTING_MODEL]
            )
            run = stored.get("run")
            self.run = run if isinstance(run, dict) else None
            self.completed_deadline = stored.get("completed_deadline")
            self.history_imported = bool(stored.get("history_imported"))
            for item in stored.get("decisions") or []:
                if isinstance(item, dict):
                    self.decisions.append(item)
        if self.run is not None:
            self.run["applied"] = False  # re-check the units once after a restart
            self.log("resume", f"restart: active run for {self.run.get('deadline')}")
        if not self.history_imported:
            await self.async_import_history()

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self._store.async_save(self._payload())

    def _payload(self) -> dict[str, Any]:
        return {
            "settings": self.settings,
            "engine": self.engine.to_dict(),
            "run": self.run,
            "completed_deadline": self.completed_deadline,
            "history_imported": self.history_imported,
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
    async def async_set_setting(self, key: str, value: Any) -> None:
        if key not in DEFAULT_SETTINGS:
            raise ValueError(f"unknown setting {key}")
        if key == SETTING_MODE and value not in MODES:
            raise ValueError(f"unknown mode {value}")
        if key == SETTING_MODEL:
            self.engine.select(value)
            value = self.engine.selected
        self.settings[key] = value
        self.log("setting", f"{key}={value}")
        self._schedule_save()
        await self.async_request_refresh()

    # ------------------------------------------------------------------ reading the house
    def _read_number(self, entity_id: str | None, now: datetime) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state.lower() in BAD_STATES:
            return None
        if (now - state.last_reported).total_seconds() > STALE_SENSOR_MIN * 60:
            return None
        return _num(state.state)

    def _outdoor(self, now: datetime) -> float | None:
        value = self._read_number(self.outdoor_sensor, now)
        if valid_outdoor(value):
            self._last_outdoor = (now, value)  # type: ignore[assignment]
            return value
        if self._last_outdoor and (now - self._last_outdoor[0]).total_seconds() <= OUTDOOR_MEMORY_MIN * 60:
            return self._last_outdoor[1]
        return None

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

    @staticmethod
    def _can_heat(state: State) -> bool:
        modes = state.attributes.get("hvac_modes") or []
        return any(m in modes for m in HEAT_MODES)

    def _is_winter(self, now: datetime) -> bool:
        if not self.season_entity:
            return True
        state = self.hass.states.get(self.season_entity)
        value = state.attributes.get(self.season_attribute) if state else None
        if isinstance(value, str) and value.strip():
            return value.strip().lower() == "winter"
        return now.month in (11, 12, 1, 2, 3)  # attribute missing: calendar fallback

    def _is_inhibited(self, problems: list[str]) -> bool:
        if not self.inhibit_entity:
            return False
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

        readings = [self._read_number(e, now) for e in self.indoor_sensors]
        for entity, reading in zip(self.indoor_sensors, readings):
            if not valid_indoor(reading):
                problems.append(f"indoor_unavailable:{entity}")
        data.zone_temp, data.zone_sensors_used = zone_temperature(readings, self.zone_method)
        data.outdoor_temp = self._outdoor(now)
        if data.outdoor_temp is None:
            problems.append("outdoor_unavailable")

        heating: list[float] = []
        heating_known = True
        for index, entity in enumerate(self.climates):
            state = self._unit_state(entity)
            is_heating = self._unit_heating(state)
            if state is None:
                problems.append(f"unit_unavailable:{entity}")
            elif self._can_heat(state):
                data.available.append(index)
            if is_heating is None:
                heating_known = False
            heating.append(1.0 if is_heating else 0.0)
        data.heating = tuple(heating)

        data.winter = self._is_winter(local)
        data.inhibited = self._is_inhibited(problems)
        data.trusted = self.engine.active.ready

        # learning: only from complete, valid samples
        if not self._importing:
            valid = heating_known and data.zone_temp is not None and data.outdoor_temp is not None
            self.engine.ingest(
                Sample(
                    now,
                    data.zone_temp if valid else None,
                    data.outdoor_temp if valid else None,
                    data.heating,
                )
            )

        # planning
        self._plan(data, local)

        # control
        self._control_errors = []
        if self.run is not None or self._should_start(data):
            await self._control(data, local)
        data.problems.extend(self._control_errors)
        data.run = self.run
        if self.run is not None:
            data.status = S_HEATING

        self._schedule_save()
        return data

    def _plan(self, data: HeatingData, local: datetime) -> None:
        tz = dt_util.get_default_time_zone()
        grace = DEADLINE_GRACE_MIN if self.run is not None else 0.0
        try:
            at = time.fromisoformat(str(self.settings[SETTING_DEADLINE]))
        except ValueError:
            at = time.fromisoformat(DEFAULT_SETTINGS[SETTING_DEADLINE])
        data.deadline = next_deadline(local, at, self.weekdays, tz, grace)
        if data.deadline is None:
            data.status = S_NO_DEADLINE
            return
        data.minutes_to_deadline = (data.deadline - local).total_seconds() / 60.0

        if not self.settings[SETTING_ENABLED]:
            data.status = S_DISABLED
            return
        if data.zone_temp is None or data.outdoor_temp is None:
            data.status = S_NO_DATA
            return

        margin = float(self.settings[SETTING_MARGIN])
        if not data.trusted:
            margin = max(margin, UNTRUSTED_MARGIN_MIN)
            data.problems.append("model_learning")
        data.plan = self.engine.plan(
            data.available,
            data.zone_temp,
            data.outdoor_temp,
            float(self.settings[SETTING_TARGET]),
            max(data.minutes_to_deadline, 0.0),
            margin,
        )
        plan = data.plan
        data.status = plan.status
        if plan.start_in_min is not None:
            data.recommended_start = local + timedelta(minutes=plan.start_in_min)
        if not data.winter:
            data.status = S_NOT_WINTER

    # ------------------------------------------------------------------ control
    def _should_start(self, data: HeatingData) -> bool:
        plan = data.plan
        if plan is None or data.deadline is None:
            return False
        if self.settings[SETTING_MODE] != MODE_CONTROL or not self.settings[SETTING_ENABLED]:
            return False
        if not data.winter or data.inhibited or data.zone_temp is None:
            return False
        if self.completed_deadline == data.deadline.isoformat():
            return False
        if plan.status in (STATUS_NO_HEATING_NEEDED,) or plan.chosen is None:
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
                "units": list(plan.chosen.units),
                "t_start": data.zone_temp,
                "t_out": data.outdoor_temp,
                "predicted_at_deadline": plan.predicted_at_deadline,
                "predicted_minutes": plan.heating_minutes,
                "model": self.engine.active_key,
                "reason": "schedule",
                "applied": False,
                "retries": 0,
            }
            self.log(
                "start",
                f"units={self.run['units']} from {data.zone_temp:.1f} predicted "
                f"{plan.predicted_at_deadline:.1f} at deadline ({self.engine.active_key})",
            )
        run = self.run
        assert run is not None
        target = float(self.settings[SETTING_TARGET])

        started = dt_util.parse_datetime(run["started"]) or local
        deadline = dt_util.parse_datetime(run["deadline"]) or local
        elapsed = (local - started).total_seconds() / 60.0

        manual = run.get("reason") == "manual"
        if not manual and (
            self.settings[SETTING_MODE] != MODE_CONTROL
            or not self.settings[SETTING_ENABLED]
            or data.inhibited
        ):
            await self._finish("aborted", data, local, restore_fan=False)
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
        for index in run["units"]:
            state = self._unit_state(self.climates[index])
            if state is None or state.state not in HEAT_MODES:
                return False
        return True

    async def _call(self, service: str, entity_id: str, **fields: Any) -> bool:
        try:
            await self.hass.services.async_call(
                "climate", service, {"entity_id": entity_id, **fields}, blocking=True
            )
        except HomeAssistantError as err:
            self._control_errors.append(f"control_failed:{entity_id}:{service}")
            self.log("error", f"{service} {entity_id}: {type(err).__name__}")
            return False
        return True

    async def _apply(self, run: dict[str, Any]) -> None:
        """Bring the chosen units to heat / setpoint / low fan, only where they differ."""
        setpoint = float(self.settings[SETTING_SETPOINT])
        for index in run["units"]:
            entity = self.climates[index]
            state = self._unit_state(entity)
            if state is None:
                self._control_errors.append(f"control_failed:{entity}:unavailable")
                continue
            if state.state not in HEAT_MODES:
                mode = "heat" if "heat" in (state.attributes.get("hvac_modes") or []) else "heat_cool"
                if not await self._call("set_hvac_mode", entity, hvac_mode=mode):
                    continue
                state = self._unit_state(entity) or state
            current = _num(state.attributes.get("temperature"))
            if current is None or abs(current - setpoint) > 0.01:
                await self._call("set_temperature", entity, temperature=setpoint)
            fan_modes = state.attributes.get("fan_modes") or []
            if FAN_WHILE_HEATING in fan_modes and state.attributes.get("fan_mode") != FAN_WHILE_HEATING:
                await self._call("set_fan_mode", entity, fan_mode=FAN_WHILE_HEATING)

    async def _quiet(self, run: dict[str, Any]) -> None:
        for index in run["units"]:
            entity = self.climates[index]
            state = self._unit_state(entity)
            if state is None:
                continue
            fan_modes = state.attributes.get("fan_modes") or []
            if (
                state.attributes.get("fan_mode") == FAN_WHILE_HEATING
                and FAN_WHEN_REACHED in fan_modes
            ):
                await self._call("set_fan_mode", entity, fan_mode=FAN_WHEN_REACHED)

    async def _finish(
        self, result: str, data: HeatingData, local: datetime, restore_fan: bool = True
    ) -> None:
        run = self.run
        assert run is not None
        if restore_fan:
            await self._quiet(run)
        started = dt_util.parse_datetime(run["started"]) or local
        outcome = {
            "deadline": run["deadline"],
            "result": result,
            "reason": run.get("reason"),
            "started": run["started"],
            "ended": local.isoformat(timespec="seconds"),
            "minutes": round((local - started).total_seconds() / 60.0, 1),
            "t_start": run.get("t_start"),
            "t_end": data.zone_temp,
            "t_out": run.get("t_out"),
            "predicted_minutes": run.get("predicted_minutes"),
            "predicted_at_deadline": run.get("predicted_at_deadline"),
            "model": run.get("model"),
        }
        self.engine.outcomes.add(outcome)
        if result in ("reached", "timeout") and run.get("reason") != "manual":
            self.completed_deadline = run["deadline"]
        self.log("finish", f"{result} after {outcome['minutes']} min at {data.zone_temp}")
        self.run = None

    # ------------------------------------------------------------------ user actions
    async def async_heat_now(self) -> None:
        """Start a manual run with everything available (ignores mode and schedule)."""
        local = dt_util.now()
        data = self.data
        available = list(data.available) if data else list(range(len(self.climates)))
        if self.run is not None or not available:
            return
        self.run = {
            "deadline": (local + timedelta(minutes=RUN_TIMEOUT_MIN)).isoformat(),
            "started": local.isoformat(timespec="seconds"),
            "units": available,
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
        await self.async_request_refresh()

    async def async_cancel_run(self) -> None:
        if self.run is not None:
            self.log("cancel", "run cancelled by the user")
            self.run = None
            self._schedule_save()
            await self.async_request_refresh()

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
        await self.async_request_refresh()

    # ------------------------------------------------------------------ history import
    async def async_import_history(self, days: int = HISTORY_DAYS) -> int:
        """Teach the models from the recorder so the first days are not blind."""
        self._importing = True
        try:
            end = dt_util.utcnow()
            start = end - timedelta(days=days)
            entity_ids = [*self.climates, *self.indoor_sensors]
            if self.outdoor_sensor:
                entity_ids.append(self.outdoor_sensor)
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
                out.append((state.last_updated, None if bad else _num(state.state)))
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
            series(self.outdoor_sensor),
            units,
            self.zone_method,
            self.heating_gap,
        )
