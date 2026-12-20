# Predictive Heating Controller --- Implementation Plan

## 1. Goal

Build an adaptive Home Assistant heating controller for one open-plan
living/dining area. It should independently control two Mitsubishi air
conditioners and aim to reach a configurable indoor target temperature
(initially **23 °C**) by a configurable deadline (initially **07:10**,
Europe/Sofia).

The controller must predict the required warm-up time from measured
room/outdoor conditions and learned heating performance. It must not
rely on a fixed "turn on at 06:00" schedule.

## 2. Scope and assumptions

### Included

-   One shared thermal zone: open-plan living room + dining room.
-   Two independently controllable AC units:
    -   `climate.living_room_living_room_ac_mhi_air_conditioner`
    -   `climate.dining_dining_room_ac_mhi_air_conditioner`
-   Indoor measurements:
    -   `sensor.living_room_living_room_ac_return_air_temperature`
    -   `sensor.dining_dining_room_ac_return_air_temperature`
    -   `sensor.presense_kitchen_temperature`
-   Outdoor measurement:
    -   `sensor.outside_temperature`
-   Configurable target temperature, target time, enable switch and
    safety margin.
-   Historical measurement collection, model training/evaluation and
    prediction sensors.
-   Safe fallback to a conservative schedule if the model has
    insufficient data or reports invalid predictions.

### Not assumed

-   That the two AC units have equal heating capacity.
-   That return-air sensors represent the room's average temperature.
-   That a requested AC mode/setpoint means the unit is actually
    delivering heat.
-   That both AC units must always run together.

Validate the AC entity attributes and available actions before
implementing service calls. Confirm whether each climate entity exposes
`hvac_action` and whether it reports `heating`.

## 3. Delivery phases

### Phase 0 --- Entity and behaviour validation

1.  Inspect the state and attributes of all listed climate and
    temperature entities.
2.  Confirm temperature units, update frequency, availability and
    realistic ranges.
3.  Check whether each AC exposes:
    -   `hvac_mode`
    -   `hvac_action`
    -   `temperature`
    -   `current_temperature`
    -   fan mode and preset mode, if relevant.
4.  Verify that the ACs can be commanded independently.
5.  Establish the desired operating policy: heat mode, target setpoint,
    fan setting and whether the units should be allowed to modulate.

**Exit criteria:** all entities are valid and the controller can
distinguish commanded heating from actual heating where the integration
supports it.

### Phase 1 --- Home Assistant configuration and telemetry

Create helpers:

  Entity                                       Type        Initial value
  -------------------------------------------- --------- ---------------
  `input_number.heating_target_temperature`    Number              23 °C
  `input_datetime.heating_target_time`         Time                07:10
  `input_boolean.predictive_heating_enabled`   Boolean                On
  `input_number.heating_safety_margin`         Number         10 minutes
  `input_boolean.heating_force`                Boolean               Off

Recommended ranges: - Target temperature: 16--26 °C, step 0.5 °C. -
Safety margin: 0--45 minutes, step 1 minute.

Use a time-only `input_datetime` for the daily deadline. The controller
must interpret it in `Europe/Sofia`, including daylight-saving changes.

Collect a timestamped sample every 1--5 minutes containing: - Indoor
sensor values and their availability. - Outdoor temperature. - Both
climate states and relevant attributes. - Whether each AC is actually
heating, when available. - Current target temperature/time and
controller state.

Persist telemetry in a durable store. Prefer the existing Home Assistant
recorder/history initially; for model training and robust time-series
export, a dedicated PostgreSQL table or append-only CSV/Parquet volume
is also suitable. Avoid relying on short-lived pod filesystem storage.

**Exit criteria:** at least 24 hours of clean, timestamped telemetry and
verified AC state transitions. Continue collecting data while operating
in observation-only mode.

### Phase 2 --- Shared-zone temperature estimator

Treat the living/dining area as one thermal zone, but do not blindly
average all sensors.

Initial sensor roles: - Living-room AC return-air temperature: local
measurement near the living-room unit. - Dining-room AC return-air
temperature: local measurement near the dining-room unit. - Presence
kitchen temperature: candidate proxy for the occupied/shared-space
temperature.

During commissioning: 1. Compare sensor readings while both ACs are off
and the room is stable. 2. Compare readings during living-only heating,
dining-only heating and both-AC heating. 3. Identify sensor bias, lag
and local hot-air effects. 4. Select a representative room temperature
or implement a calibrated weighted estimator.

The model should retain all raw sensor readings even if it uses one
derived zone temperature for control. Mark stale/unavailable readings
and never treat them as zero.

**Exit criteria:** a documented zone-temperature estimator with sensor
validity checks.

### Phase 3 --- Baseline thermal model

Start with an interpretable first-order thermal model:

`dT/dt = q_living * u_living + q_dining * u_dining - k_loss * (T_inside - T_outside)`

Where: - `T_inside` is the estimated shared-zone temperature. -
`T_outside` is the outdoor temperature. - `u_living` and `u_dining`
represent each AC's heating contribution (initially 0/1; later use an
estimated duty/capacity factor). - `q_living` and `q_dining` are learned
heating-rate contributions. - `k_loss` is the learned heat-loss
coefficient.

Fit parameters from observed data using robust regression or constrained
least squares. Constrain heating contributions and heat loss to
physically sensible non-negative values. Exclude periods with
missing/stale sensors, open-window anomalies if detectable, manual
setpoint changes, defrost behaviour and unreliable AC state.

Use a rolling training window and retain model version, training period,
sample count and error metrics.

Do not start with a neural network. A small, explainable model is easier
to validate and safer for controlling HVAC equipment.

### Phase 4 --- Prediction and start-time calculation

For each control cycle: 1. Read the next deadline and target
temperature. 2. Calculate minutes remaining until the next occurrence of
the configured local time. 3. Read the current estimated zone
temperature and outdoor temperature. 4. Simulate future temperature
under candidate AC combinations: - neither AC; - living-room AC only; -
dining-room AC only; - both ACs. 5. Find the latest start time and
least-energy feasible AC combination that is predicted to reach the
target by the deadline, including the safety margin. 6. Recalculate
every 5 minutes and whenever a significant input changes.

The controller should account for continued heat loss during warm-up and
should not use a constant heating rate alone once sufficient data is
available.

If the model predicts the target cannot be reached by the deadline,
start the best safe available combination immediately and publish an
"deadline at risk" status. Never claim the target is guaranteed.

### Phase 5 --- Independent AC selection and coordination

Although the room is one thermal zone, each AC must be independently
controllable.

Use a central coordinator to avoid two separate controllers fighting
over the same room temperature. The coordinator evaluates the four
possible actuator combinations and chooses the least-cost combination
that meets the deadline.

Initial policy: - Prefer one AC when it is sufficient. - Use both when
one cannot meet the deadline or the model indicates the additional
capacity is needed. - Consider each AC's learned contribution, not its
nameplate rating. - Apply minimum on/off dwell times and a temperature
deadband to prevent short cycling. - Respect manual operation and do not
override a user-selected off state unless an explicit override policy is
configured.

The exact selection policy should be configurable. During commissioning,
run in recommendation-only mode before allowing automatic switching.

### Phase 6 --- Home Assistant integration

Publish the following entities (names can be adjusted to the project's
naming convention):

-   `sensor.heating_zone_temperature`
-   `sensor.heating_predicted_temperature_at_deadline`
-   `sensor.heating_predicted_duration`
-   `sensor.heating_recommended_start`
-   `sensor.heating_model_confidence` (quality indicator, not a
    probability guarantee)
-   `sensor.heating_controller_status`
-   `sensor.heating_recommended_ac_combination`
-   `sensor.heating_model_last_trained`
-   `binary_sensor.heating_deadline_at_risk`

Expose configuration through HA helpers and controller status through
sensors. Use a documented interface such as MQTT Discovery or a small
authenticated HTTP API plus HA REST/command integration. Prefer MQTT
Discovery if MQTT is already deployed and available.

### Phase 7 --- Safety, manual control and fallback

Required safeguards: - Controller disabled means no automatic climate
commands. - Invalid/stale indoor or outdoor data means no model-driven
start-time decision. - Model unavailable or insufficient training data
means conservative fallback. - Never send commands to an unavailable
climate entity. - Enforce minimum on/off durations and a deadband. -
Bound setpoints and validate all API inputs. - Manual override takes
precedence. - Add a maximum continuous heating duration and an alert if
the target is not being approached as expected. - Record every
recommendation and every climate command with a reason. - On service
restart, recover state from HA and persisted telemetry; do not blindly
replay old commands.

### Phase 8 --- Validation and rollout

1.  **Observation-only:** collect data and publish predictions, no AC
    commands.
2.  **Recommendation mode:** show which ACs would run and when; compare
    against actual room warm-up.
3.  **Supervised control:** enable automatic control while monitoring
    the first several mornings.
4.  **Normal operation:** enable alerts for sensor/model failures and
    deadline misses.

Evaluate: - Mean absolute prediction error for temperature at
deadline. - Start-time error. - Percentage of mornings reaching target
within a chosen tolerance (e.g. ±0.5 °C). - Unnecessary heating
minutes. - AC runtime by unit. - Number of short cycles and manual
overrides.

Do not use a single "model confidence percentage" without a defined
calibration method. Publish sample count and recent prediction error
alongside any quality score.

## 4. Initial operating defaults

-   Target: 23 °C.
-   Deadline: 07:10 local time.
-   Re-evaluation interval: 5 minutes.
-   Safety margin: 10 minutes, configurable.
-   Temperature tolerance: initially ±0.5 °C.
-   Minimum on/off dwell: configure after checking Mitsubishi
    integration behaviour and manufacturer guidance.
-   One shared thermal zone; two independent actuators.

## 5. Acceptance criteria

The first production-capable release is complete when:

-   Target temperature and deadline can be changed from HA.
-   Both ACs are independently controllable through one coordinator.
-   The model uses actual indoor/outdoor history and learns separate AC
    contributions.
-   It publishes a predicted start time and predicted deadline
    temperature.
-   It has explicit stale-data, insufficient-data and model-failure
    behaviour.
-   It has an observation-only mode and a manual override.
-   It records decisions and can explain why an AC was started.
-   It can be restarted without losing learned parameters or telemetry.
-   Its prediction quality is measured over a representative period
    before automatic control is considered reliable.
