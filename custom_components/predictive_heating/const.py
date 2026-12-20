"""Constants of the Predictive Heating integration."""

from __future__ import annotations

DOMAIN = "predictive_heating"
STORAGE_VERSION = 1

# --- wiring (config entry, changed in the options flow) ---------------------
CONF_CLIMATES = "climates"
CONF_INDOOR_SENSORS = "indoor_sensors"
CONF_OUTDOOR_SENSOR = "outdoor_sensor"
CONF_ZONE_METHOD = "zone_method"
CONF_WEEKDAYS = "weekdays"
CONF_SEASON_ENTITY = "season_entity"
CONF_SEASON_ATTRIBUTE = "season_attribute"
CONF_INHIBIT_ENTITY = "inhibit_entity"
CONF_HEATING_GAP = "heating_gap"

DEFAULT_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
WEEKDAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
DEFAULT_SEASON_ATTRIBUTE = "season"
DEFAULT_HEATING_GAP = 0.5

# --- runtime settings (entities, kept in the store) --------------------------
SETTING_TARGET = "target"
SETTING_MARGIN = "margin_min"
SETTING_SETPOINT = "setpoint"
SETTING_DEADLINE = "deadline"  # "HH:MM"
SETTING_ENABLED = "enabled"
SETTING_MODE = "mode"
SETTING_MODEL = "model"

MODE_OBSERVE = "observe"
MODE_CONTROL = "control"
MODES = [MODE_OBSERVE, MODE_CONTROL]

DEFAULT_SETTINGS = {
    SETTING_TARGET: 23.0,
    SETTING_MARGIN: 10.0,
    SETTING_SETPOINT: 25.0,
    SETTING_DEADLINE: "07:10",
    SETTING_ENABLED: True,
    SETTING_MODE: MODE_OBSERVE,  # nothing is ever switched until the user opts in
    SETTING_MODEL: "auto",
}

# --- behaviour ---------------------------------------------------------------
UPDATE_INTERVAL_MIN = 2
SAVE_DELAY_S = 30
RUN_TIMEOUT_MIN = 240  # a heating run is abandoned after this long
DEADLINE_GRACE_MIN = 30  # a run may continue this long past the deadline
HISTORY_DAYS = 14
HISTORY_STEP_MIN = 5
REQUIRED_SAMPLE_AGE_MIN = 30  # a reading older than this is not trusted

SERVICE_RESET_MODEL = "reset_model"
SERVICE_IMPORT_HISTORY = "import_history"
SERVICE_HEAT_NOW = "heat_now"
SERVICE_CANCEL = "cancel_run"

FAN_WHILE_HEATING = "low"
FAN_WHEN_REACHED = "quiet"
