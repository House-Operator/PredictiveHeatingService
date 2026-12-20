# Predictive Heating Controller --- Architecture

## 1. Overview

The system controls two Mitsubishi air conditioners serving one
open-plan living/dining space. It uses one shared thermal-zone model and
two independent actuator models.

Home Assistant remains the source of truth for sensor states, user
configuration and climate entities. A Python service performs telemetry
processing, model fitting, thermal simulation and actuator selection.

``` mermaid
flowchart TD
    HA[Home Assistant]
    S[Indoor and outdoor sensors]
    C1[Living-room AC climate entity]
    C2[Dining-room AC climate entity]
    H[HA helpers: target, deadline, enable, margin]
    T[Telemetry collector]
    DB[(Persistent telemetry and model store)]
    M[Shared-zone thermal model]
    P[Predictor and candidate simulator]
    O[Coordinator and safety checks]
    I[MQTT Discovery / HA integration]
    D[HA dashboard, sensors and alerts]

    S --> HA
    C1 --> HA
    C2 --> HA
    H --> HA
    HA --> T
    T --> DB
    DB --> M
    M --> P
    HA --> P
    P --> O
    O --> I
    I --> HA
    HA --> D
    O -->|validated climate commands| HA
```

## 2. Home Assistant entities

### Climate actuators

  ----------------------------------------------------------------------------------------------
  Zone actuator                       Entity
  ----------------------------------- ----------------------------------------------------------
  Living room                         `climate.living_room_living_room_ac_mhi_air_conditioner`

  Dining room                         `climate.dining_dining_room_ac_mhi_air_conditioner`
  ----------------------------------------------------------------------------------------------

The service must inspect the real entity attributes at runtime. Use
`hvac_action: heating` as evidence of active heating only if the
integration actually provides it. `hvac_mode: heat` means heating mode
is selected; it does not necessarily mean the compressor is currently
delivering heat.

### Temperature inputs

  ------------------------------------------------------------------------------------------------
  Role                                Entity
  ----------------------------------- ------------------------------------------------------------
  Living return air                   `sensor.living_room_living_room_ac_return_air_temperature`

  Dining return air                   `sensor.dining_dining_room_ac_return_air_temperature`

  Kitchen/presence sensor             `sensor.presense_kitchen_temperature`

  Outdoor aggregate                   `sensor.outside_temperature`
  ------------------------------------------------------------------------------------------------

The outdoor aggregate is already calculated by a Home Assistant template
from available AC outdoor sensors, rejecting values outside -40 to 50
°C. Keep this sensor as the controller's outdoor input. Record its
`sensors_used` attribute to help identify reduced input coverage.

### User configuration helpers

  Entity                                       Type                   Default
  -------------------------------------------- -------------------- ---------
  `input_number.heating_target_temperature`    Number                   23 °C
  `input_datetime.heating_target_time`         Time-only datetime       07:10
  `input_boolean.predictive_heating_enabled`   Boolean                     On
  `input_number.heating_safety_margin`         Number                  10 min
  `input_boolean.heating_force`                Boolean                    Off

The time is interpreted in the `Europe/Sofia` timezone. For a daily
schedule, if the configured time has already passed, the next deadline
is the following local day. Handle daylight-saving transitions using
timezone-aware date/time operations, not fixed UTC offsets.

## 3. Shared-zone sensing

The room is open-plan, so the first implementation models one thermal
mass and one target temperature.

Do not take a simple mean of the three indoor sensors without
validation. Return-air sensors can be biased by the AC's own airflow and
can react faster than the occupied part of the room.

The telemetry layer stores every raw reading. A separate zone estimator
produces `T_zone` using: - sensor availability and freshness; -
calibrated sensor offsets; - a configurable weighting or robust
estimator; - outlier rejection; - optional lag filtering.

Initially, use the kitchen/presence sensor as a candidate occupied-zone
reference and the two return-air sensors as supporting measurements.
This is a commissioning hypothesis, not a permanent assumption. Compare
the sensors with both ACs off and during each AC operating combination
before fixing weights.

Suggested initial validity policy: - reject `unknown`, `unavailable`,
non-numeric and physically implausible values; - mark readings stale
after a configurable interval (initially 10 minutes); - require at least
one valid representative indoor sensor and a valid outdoor value for
model-based control; - if the zone estimator cannot produce a
trustworthy value, inhibit automatic commands and raise an alert.

## 4. Thermal model

### 4.1 Model structure

Use a first-order lumped thermal model:

\[ `\frac{dT_z}{dt}`{=tex} = q_L u_L + q_D u_D - k(T_z - T_o) +
`\epsilon`{=tex} \]

Where: - (T_z): estimated shared-zone temperature (°C). - (T_o): outdoor
temperature (°C). - (u_L), (u_D): effective heating input from living
and dining ACs. - (q_L), (q_D): learned heating contribution
coefficients. - (k): heat-loss coefficient. - (`\epsilon`{=tex}):
unmodelled effects and measurement noise.

For a simple initial fit, `u` can be 0/1 when a unit is confirmed to be
heating. A later version can estimate a fractional input from
compressor/operating state, fan mode or observed duty cycle if reliable
signals are available.

Fit the discrete-time form over each sample interval:

\[ `\Delta `{=tex}T_z = (q_L u_L + q_D u_D -
k(T_z-T_o))`\Delta `{=tex}t + `\epsilon`{=tex} \]

Use robust regression or constrained least squares. Constrain (q_L),
(q_D) and (k) to non-negative values. Do not fit on stale data, sensor
faults, manual interventions or intervals where actuator state is
unknown.

### 4.2 Identifiability and commissioning

The individual AC contributions cannot be learned reliably if both units
always turn on and off together. Collect periods with: - both off; -
living only; - dining only; - both heating.

Do this only when convenient and safe; do not create uncomfortable room
conditions just to generate training data. If the normal history does
not contain enough independent actuator combinations, report that
separate contributions are not yet identifiable and use a conservative
combined model until enough evidence exists.

### 4.3 Model persistence and evaluation

Persist: - model parameters and version; - training sample range and
count; - sensor estimator version; - training timestamp; - validation
MAE/RMSE; - excluded-sample counts and reasons.

Retrain periodically (e.g. daily) or after enough new valid samples.
Keep the last known-good model and revert if a new fit is invalid or
degrades validation error materially.

## 5. Prediction engine

At each evaluation cycle, simulate the temperature trajectory to the
configured deadline under each candidate actuator combination:

  Candidate       Living AC   Dining AC
  ------------- ----------- -----------
  Off                     0           0
  Living only             1           0
  Dining only             0           1
  Both                    1           1

The simulation must include outdoor heat loss and the learned response
of each AC. The initial implementation can assume a constant outdoor
temperature over the short preheat horizon; a later enhancement can
incorporate a weather forecast.

For each candidate: 1. Simulate no-heating heat loss until its proposed
start. 2. Simulate heating from that start until the deadline. 3.
Estimate deadline temperature. 4. Find the latest feasible start that
reaches the target plus configured safety margin. 5. Reject candidates
that violate minimum on/off dwell times or actuator availability.

Choose the candidate with the least estimated runtime/energy proxy that
meets the target. Without power measurements, runtime is only an energy
proxy; do not label it measured energy consumption.

If no candidate can reach the target, select the safest available
combination that maximizes predicted temperature by the deadline, start
immediately if permitted, and publish `deadline_at_risk`.

Recompute every 5 minutes and on meaningful changes to target, deadline,
sensor readings or AC state. Add a small deadband and minimum dwell
times to avoid rapid switching.

## 6. Coordinator and control policy

Only one coordinator is allowed to issue climate commands. The predictor
returns recommendations; it does not directly call climate services.

Responsibilities: - enforce global enable and manual override; -
validate sensor freshness and model status; - check climate entity
availability; - apply minimum on/off dwell and deadband; - choose the AC
combination; - issue idempotent commands; - verify resulting state; -
log decision and reason.

### Priority order

1.  User manual override / controller disabled.
2.  Safety and data validity checks.
3.  Climate entity availability and dwell-time checks.
4.  Deadline feasibility and candidate selection.
5.  Automatic commands.

A manual override should suspend automatic changes for a configurable
period or until explicitly returned to automatic mode. Do not assume a
manual change can be reliably detected from every integration; define
and test the detection mechanism.

### AC command behaviour

For an AC selected to heat: - set `hvac_mode` to `heat` if needed; - set
the configured heating setpoint, initially target temperature plus a
configurable control offset if commissioning proves necessary; - avoid
repeatedly sending identical commands; - verify the entity state after
the command.

For an AC not selected: - do not automatically turn it off if doing so
would override an existing manual state; - define whether the controller
owns both units during an active scheduled heating window. In automatic
ownership mode, it may return an unselected unit to the configured
idle/off state, subject to manual override and dwell constraints.

The exact Mitsubishi service calls and supported modes must be verified
against the installed integration before deployment.

## 7. Runtime components

Recommended first deployment: one Python application with separate
internal modules. Avoid microservices until there is a measured need.

Suggested package layout:

``` text
predictive-heating/
├── app/
│   ├── main.py                 # lifecycle and scheduler
│   ├── ha_client.py            # Home Assistant API client
│   ├── telemetry.py            # sampling, validation and persistence
│   ├── zone_estimator.py       # indoor sensor fusion
│   ├── thermal_model.py       # fitting and model persistence
│   ├── predictor.py            # forward simulation and start-time search
│   ├── coordinator.py          # candidate selection and climate control
│   ├── safety.py               # interlocks, freshness and dwell checks
│   ├── mqtt_discovery.py       # optional HA MQTT entities
│   └── config.py               # validated configuration
├── tests/
├── config/
├── Dockerfile
└── pyproject.toml
```

Run as a Kubernetes Deployment with: - non-root user; - read-only root
filesystem where practical; - CPU/memory requests and limits; -
liveness/readiness probes; - persistent storage for telemetry/model
state, or an existing durable database; - Kubernetes Secret for the HA
long-lived access token or other supported auth; - network policy
allowing only required HA, database and MQTT traffic; - structured logs
and graceful shutdown.

A single replica is recommended initially to avoid duplicate
controllers. If high availability is later required, add leader election
or another single-writer mechanism before running multiple replicas.

## 8. Home Assistant integration

Two reasonable interfaces:

### Option A --- MQTT Discovery (recommended if MQTT already exists)

The service publishes: - state and attributes for prediction sensors; -
controller status; - recommended actuator combination; - optional
availability/health topic.

Use MQTT Discovery to create HA entities. Commands still go through the
Home Assistant API unless the architecture is deliberately changed to
use HA MQTT climate command paths.

### Option B --- Home Assistant REST API

The service reads entity states and calls supported HA services using an
authenticated API client. Publish results using MQTT or HA template/rest
sensors. Keep API calls centralized in `ha_client.py`.

Do not expose the service's control API publicly. Store credentials in
Kubernetes Secrets and redact them from logs.

## 9. Proposed Home Assistant output entities

  ----------------------------------------------------------------------------------------
  Entity                                               Meaning
  ---------------------------------------------------- -----------------------------------
  `sensor.heating_zone_temperature`                    Estimated open-plan temperature

  `sensor.heating_predicted_temperature_at_deadline`   Model prediction at target time

  `sensor.heating_predicted_duration`                  Estimated required warm-up duration

  `sensor.heating_recommended_start`                   Recommended start timestamp

  `sensor.heating_recommended_ac_combination`          Off / living / dining / both

  `sensor.heating_controller_status`                   Disabled / learning / waiting /
                                                       heating / target reached / deadline
                                                       at risk / sensor fault / model
                                                       fault

  `sensor.heating_model_sample_count`                  Number of valid training samples

  `sensor.heating_model_validation_mae`                Recent held-out temperature
                                                       prediction error

  `sensor.heating_model_last_trained`                  Last successful model fit

  `binary_sensor.heating_deadline_at_risk`             No feasible candidate reaches
                                                       target
  ----------------------------------------------------------------------------------------

Treat any confidence score as a quality indicator only. Prefer exposing
sample count and validation error rather than presenting an uncalibrated
probability.

## 10. Failure modes and safe behaviour

  -----------------------------------------------------------------------
  Failure                             Behaviour
  ----------------------------------- -----------------------------------
  Indoor sensor stale/unavailable     Inhibit model-driven commands;
                                      alert

  Outdoor sensor stale/unavailable    Inhibit model-driven start
                                      prediction or use explicitly
                                      configured conservative fallback

  One AC unavailable                  Evaluate remaining candidates;
                                      publish degraded capability

  Both ACs unavailable                No commands; alert

  Model has too little data           Observation/recommendation mode or
                                      conservative fallback

  Model fit invalid                   Retain last known-good model

  Service/API unavailable             HA automations should not assume a
                                      command succeeded

  HA restarts                         Re-read states and helpers; resume
                                      only after validation

  Deadline infeasible                 Start best permitted combination
                                      and mark deadline at risk

  User disables controller            Stop automatic commands; preserve
                                      manual state
  -----------------------------------------------------------------------

Fallback policy should be explicit and visible. A fixed conservative
fallback may be used only after its behaviour has been tested; it must
not be presented as a model prediction.

## 11. Security and observability

-   Keep HA credentials in Kubernetes Secrets.
-   Use least-privilege network access.
-   Do not log access tokens or sensitive request headers.
-   Log every decision with timestamp, target, deadline, zone
    temperature, outdoor temperature, model version, candidate
    predictions, chosen AC combination and reason.
-   Export health metrics: telemetry age, last successful prediction,
    model age, valid sample count, API errors and command verification
    failures.
-   Alert on stale sensors, repeated command failures, model faults and
    deadline misses.

## 12. Test strategy

Unit tests: - sensor validation and stale-data handling; - zone
estimator and bias correction; - local-time deadline calculations,
including midnight and daylight-saving transitions; - thermal model
fitting with synthetic data; - forward simulation and latest-start
search; - candidate selection and dwell-time enforcement; - manual
override and disabled-controller behaviour.

Integration tests: - mocked Home Assistant state/service API; -
unavailable climate entities; - sensor transitions to
`unknown`/`unavailable`; - service restart and persisted model
recovery; - MQTT Discovery entity availability, if used.

Operational rollout: 1. observation-only; 2. recommendation-only; 3.
supervised automatic operation; 4. normal automatic operation after
measured prediction quality is acceptable.

## 13. Key design decisions

-   **One thermal zone:** because the living and dining areas are
    open-plan.
-   **Two independent actuators:** each AC has its own learned
    contribution and can be selected independently.
-   **One coordinator:** prevents competing automations from fighting
    over the shared temperature.
-   **Interpretable first-order model:** suitable for a small thermal
    system and easier to validate.
-   **Prediction before control:** automatic commands are enabled only
    after observation and recommendation phases demonstrate acceptable
    performance.
