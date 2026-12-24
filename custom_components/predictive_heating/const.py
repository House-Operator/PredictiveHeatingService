"""Constants of the Predictive Heating integration."""

from __future__ import annotations

DOMAIN = "predictive_heating"
STORAGE_VERSION = 1

# --- wiring (config entry, changed in the options flow) ---------------------
CONF_NAME = "name"
CONF_CLIMATES = "climates"
CONF_INDOOR_SENSORS = "indoor_sensors"
CONF_OUTDOOR_SENSOR = "outdoor_sensor"
CONF_ZONE_METHOD = "zone_method"
CONF_WEEKDAYS = "weekdays"
CONF_SEASON_ENTITY = "season_entity"
CONF_SEASON_ATTRIBUTE = "season_attribute"
CONF_INHIBIT_ENTITY = "inhibit_entity"
CONF_HEATING_GAP = "heating_gap"
CONF_AFTER_REACHED = "after_reached"
CONF_PRICE_ENTITY = "price_entity"  # €/kWh now; switches the estimated savings on
CONF_BASELINE_LEAD = "baseline_lead"  # minutes before the deadline the reference run starts

AFTER_HOLD_TARGET = "hold_target"
AFTER_KEEP_SETPOINT = "keep_setpoint"

DEFAULT_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
WEEKDAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
DEFAULT_SEASON_ATTRIBUTE = "season"
DEFAULT_HEATING_GAP = 0.5
DEFAULT_BASELINE_LEAD = 60

# --- runtime settings (entities, kept in the store) --------------------------
SETTING_TARGET = "target"
SETTING_MARGIN = "margin_min"
SETTING_SETPOINT = "setpoint"
SETTING_DEADLINE = "deadline"  # "HH:MM"
SETTING_ENABLED = "enabled"
SETTING_SETBACK_TEMP = "setback_temperature"
SETTING_SCHEDULE = "schedule_enabled"  # the recurring weekday deadline
SETTING_MODEL = "model"  # the zone's default model
SETTING_UNIT_MODES = "unit_modes"
SETTING_UNIT_MODELS = "unit_models"

# What a single AC unit is allowed to do
UNIT_DISABLED = "disabled"  # ignored: not planned, never commanded
UNIT_OBSERVE = "observe"  # part of the recommendation, never commanded
UNIT_CONTROL = "control"  # part of the recommendation and commanded
UNIT_MODES = [UNIT_DISABLED, UNIT_OBSERVE, UNIT_CONTROL]
MODEL_DEFAULT = "default"  # a unit follows the zone's default model

DEFAULT_SETTINGS: dict[str, float | str | bool] = {
    SETTING_TARGET: 23.0,
    SETTING_MARGIN: 10.0,
    SETTING_SETPOINT: 25.0,
    SETTING_DEADLINE: "07:10",
    SETTING_ENABLED: True,
    SETTING_MODEL: "auto",
    SETTING_SETBACK_TEMP: 18.0,
    SETTING_SCHEDULE: True,
}
DEFAULT_UNIT_MODE = UNIT_OBSERVE  # nothing is ever switched until the user opts in per unit

# --- behaviour ---------------------------------------------------------------
UPDATE_INTERVAL_MIN = 2
# After an AC or sensor appears or disappears the zone refreshes this many seconds later,
# so several sources changing together (a restart) cause one refresh, not one each.
SOURCE_SETTLE_SECONDS = 3
SAVE_DELAY_S = 30
RUN_TIMEOUT_MIN = 240  # a heating run is abandoned after this long
DEADLINE_GRACE_MIN = 30  # a run may continue this long past the deadline
HISTORY_DAYS = 14
HISTORY_STEP_MIN = 5
REQUIRED_SAMPLE_AGE_MIN = 30  # a reading older than this is not trusted

SERVICE_SET_TARGET = "set_target"
SERVICE_SET_DEADLINE = "set_deadline"
SERVICE_CLEAR_ONE_OFF = "clear_one_off_deadline"
SERVICE_SETBACK = "setback"
SERVICE_END_SETBACK = "end_setback"
SERVICE_RESET_MODEL = "reset_model"
SERVICE_IMPORT_HISTORY = "import_history"
SERVICE_HEAT_NOW = "heat_now"
SERVICE_CANCEL = "cancel_run"

FAN_WHILE_HEATING = "low"
FAN_WHEN_REACHED = "quiet"
FAN_SETBACK = "quiet"
HOLD_DROOP = 0.2  # a thermostat holding 23 counts as holding a 23 target
