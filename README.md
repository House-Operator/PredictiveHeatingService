# Predictive Heating

A Home Assistant custom integration that learns how one heated zone warms up and
starts the air conditioners **as late as possible** so the zone is at the target
temperature exactly at a deadline (for example 23 °C at 07:10).

It replaces the helper-based approach (`input_number` rates, `input_text`
model sums, one big script) with a single integration that **tracks everything
continuously**: it samples the house every 2 minutes, learns from every
stretch of heating or cooling (not just the morning), compares several models
against each other, and shows what it is thinking as entities.

Design background: [plan.md](plan.md), [architecture.md](architecture.md).

## Install

1. Copy `custom_components/predictive_heating` to `<config>/custom_components/predictive_heating`
   (on your Kubernetes install: into the config volume).
2. Restart Home Assistant.
3. *Settings → Devices & services → Add integration → Predictive Heating*, then pick:
   - the heating units (`climate.*`) — here the living-room and dining-room ACs,
   - the zone temperature sensors — here the two return-air sensors and the kitchen sensor,
   - the outdoor temperature sensor (`sensor.outside_temperature`),
   - optional: the season entity (`sensor.electrohold_tariffs_current_price`, attribute `season`) —
     control only runs in winter, calendar fallback Nov–Mar,
   - optional: an *inhibit* entity — while it is `on` the controller never starts a run
     (use `input_boolean.climate_setback_active_house_empty`).

On first start it replays the last 14 days of recorder history so the models are
not blind (`predictive_heating.import_history` repeats this).

## Safe rollout

| Mode | What happens |
|---|---|
| **observe** (default) | Learns, predicts, shows the recommended start. **Never sends a command.** |
| **control** | At the recommended start it sets the chosen units to heat, the *heating setpoint* and fan `low`; when the zone reaches the target it sets the fan to `quiet` and ends the run. |

Suggested path: run in *observe* for a week and compare **Recommended start**
with when your morning automation actually started; check **Model error (MAE)**;
then switch the *Mode* select to *control* and disable the old morning automation.
`Heat now` (switch/service) always works, in any mode.

Safety behaviour in control mode: commands only where a unit differs from the wanted state;
at most 3 attempts per run; a failing unit never aborts the run; never starts while the
inhibit entity is on, outside winter, or when disabled (an active run is aborted without
touching the units); one run per deadline; a run ends after 4 hours at the latest; while the
model has few observations the safety margin is raised to 30 minutes; a run survives a Home
Assistant restart (it is re-applied once, idempotently).

## Entities

Everything lives on one device, so no helpers are needed.

- Sensors: zone temperature, outdoor temperature, **predicted temperature at deadline**,
  **predicted heating duration**, **recommended start**, next deadline, **status**,
  active model, **model error (MAE)**, windows learned. Attributes of *status* show the
  four unit combinations the planner evaluated, problems (unavailable sensors …) and the last
  decisions; *model error* carries the comparison of all models; *windows learned* the
  outcome of the recent runs.
- Binary sensors: **deadline at risk**, heating run, data problem.
- Controls: target temperature, safety margin, heating setpoint, deadline time, enabled,
  mode (observe/control), model (auto or a specific one), heat now.
- Services: `predictive_heating.reset_model`, `import_history`, `heat_now`, `cancel_run`.
- Diagnostics download contains the settings, model comparison, outcomes and decision log.

## How it works

```
sensors ──> zone temperature (mean/median/first of valid sensors)
climates ─> which units are heating (hvac_action, else setpoint − unit temperature ≥ gap)
              │
              ▼
        samples every 2 min ──> windows (15–45 min, one heating pattern, first 4 min after a switch skipped)
              │
              ▼  every model first PREDICTS the window, then learns from it
      ┌── per_unit_rc : dT/dt = q_living·u_living + q_dining·u_dining − k·(T − T_out)
      ├── lumped_rc   : dT/dt = q·[any unit] − k·(T − T_out)
      └── constant_rate (baseline)         non-negative, forgetting 0.97/window, weak prior
              │
              ▼
   rolling out-of-sample error per model ──> "auto" picks the best
              │
              ▼
   planner: simulate every unit combination, latest start that still reaches the target
            `margin` minutes before the deadline, cheapest feasible combination wins
```

Because the error is measured on windows the model had **not** seen yet, the *Model error*
sensor is an honest forecast quality, not a fit quality.

## Adding a model

Subclass `ThermalModel` in `core/models.py` (`rate`, `observe`, `params`, `_state`, `_load`),
give it a `key` and `label` and add it to `MODEL_REGISTRY`. It is then trained on every
window, scored against the others, selectable in the *Model* select and persisted — nothing
in the Home Assistant glue changes. `tests/test_core.py::test_custom_model_is_compared_and_selectable`
shows the minimum.

scikit-learn / SysIdentPy / GEKKO are deliberately **not** dependencies: the Home Assistant
container does not ship them and installing compiled wheels at setup time can fail and take the
whole integration down. A model backed by them can be added through the same interface and
imported lazily (`try: import sklearn`) so the integration still loads without it. With a few
hundred windows of one house, the physics-based models are also the ones that extrapolate to
cold mornings the data has not seen.

## Tests

```
uv venv /tmp/phvenv && uv pip install -p /tmp/phvenv pytest-homeassistant-custom-component
/tmp/phvenv/bin/python -m pytest
```

- `tests/test_core.py` — pure Python: linear algebra, sensor fusion, windows, schedule (DST),
  learning on synthetic data with known parameters, model comparison, persistence,
  planner, and a **closed loop** (learn a week, then simulate mornings: the zone ends within
  ±0.4 °C of the target without starting absurdly early).
- `tests/test_integration.py` — Home Assistant: config flow, entities, observe mode sends
  nothing, control start/finish/fan, inhibit, winter gating, service failure and retries,
  restart resume, unavailable sensors.

Not tested: real air conditioners. Run *observe* first.

## Coexisting with the existing helpers and automations

The new integration does **not** know about presence. Keep these automations: they decide *whether
the house is occupied*:

- `heating_house_empty_setback` (18 °C when both are away) and `heating_return_warm_up`
  (restore before arrival) — set `input_boolean.climate_setback_active_house_empty` as the
  inhibit entity so the morning run never fights the setback.

Replace when you move to *control*: `heating_first_floor_morning_warm_up`,
`script.first_floor_warm_up`, `script.first_floor_warm_up_estimate`,
`heating_warm_up_restart_recovery` and the helpers `first_floor_warm_up_model`,
`first_floor_warm_up_running`, `first_floor_comfort_temperature`, `first_floor_ready_time`.
(`heating_return_warm_up` currently calls the estimate script for its lead time; switch it to
the *Predicted heating duration* sensor before deleting the script.)
