# Predictive Heating

<p align="center">
  <img src="branding/banners/github-readme-banner.png" alt="Predictive Heating: observe, predict, optimize, adapt" width="100%">
</p>

A Home Assistant custom integration that learns how one heated zone warms up and
starts the air conditioners **as late as possible** so the zone is at the target
temperature exactly at a deadline (for example 23 °C at 07:10).

It replaces the helper-based approach (`input_number` rates, `input_text`
model sums, one big script) with a single integration that **tracks everything
continuously**: it samples the house every 2 minutes, learns from every
stretch of heating or cooling (not just the morning), compares several models
against each other, and shows what it is thinking as entities.

Design background: [plan.md](plan.md), [architecture.md](architecture.md).

## Concepts

- **Zone** – a group of AC units that heat the same space, plus the temperature sensors that
  measure it. Every zone is its own entry (*Add integration* again for another zone), with its
  own device, models, deadline, target and history. An AC unit belongs to exactly one zone.
- **AC controller** – every AC unit in a zone has its own controller with two settings:
  - *Controller mode*: `disabled` (ignored completely), `observe` (part of the recommendation,
    never commanded – the default) or `control` (part of the recommendation and commanded).
  - *Model*: `default` (follow the zone's default model), `auto` (best model so far) or a
    specific model. **The unit setting overrides the zone default.**

### What it changes on an AC – and what it never does

The integration only writes two things: the **temperature setpoint** and the **fan speed**
(`climate.set_temperature`, `climate.set_fan_mode`; any other service is refused in code). It
**never powers a unit on or off and never changes its HVAC mode.** Consequences:

- Only units that are *already on in a heating mode* (`heat` / `heat_cool`) take part in the plan.
  A unit that is off, or in cool / dry / fan-only, has the role `not_on`, is left exactly as it is,
  and is planned around. If you switch it on, it joins the plan on the next update; if you switch it
  off during a run, it is not switched back on.
- It fits ACs that stay on all winter (for example at a setback setpoint) and are only nudged
  up before the deadline.

### Target temperature vs. heating setpoint

These are two different temperatures on two different devices:

| | Target temperature (zone) | Warm-up AC setpoint |
|---|---|---|
| What it is | What the **zone sensors** should show at the deadline (default 23 °C). | What is written into each **AC's own thermostat** while it warms the zone up (default 25 °C). |
| Used for | The goal of the prediction and of the start-time search. | Making the AC run at full power. |
| Why they differ | – | An AC measures the warm air next to itself, so with its setpoint at 23 °C it would throttle long before the *room* is 23 °C. A setpoint above the target keeps it at full power until the zone sensors reach the target. |

When the zone reaches the target the run ends, the fan goes to `quiet`, and – with the zone
option **When the target is reached = Hold the target temperature** (default) – the AC's
setpoint is set back to the target so it does not keep heating towards 25 °C. Choose *Keep the
warm-up setpoint* to leave the AC untouched.

## Install

1. Copy `custom_components/predictive_heating` to `<config>/custom_components/predictive_heating`
   and restart Home Assistant.
2. *Settings → Devices & services → Add integration → Predictive Heating*, then define a zone:
   - a name, the AC units (`climate.*`), the temperature sensors of this zone (one line each: an entity id or a template),
   - the outdoor temperature (one or several sources, one line each): a sensor, a weather entity (its `temperature` attribute is used,
     converted from °F if needed) or a template, see *Entities or templates* below,
   - optional season (control only runs in winter): an entity whose attribute is `winter`, or a
     template that gives `winter` or `summer`; calendar fallback Nov–Mar) and an *inhibit* source (an entity that is `on`, or a template that answers `true`/`on`/`yes`/`1`; the zone never starts a run meanwhile),
   - the days of the schedule (select one or more, or type them as `Monday` or `Mon`; wrong names are rejected; change later with *Configure* on the zone or with `predictive_heating.set_schedule_days`).
   - optional *price of one kWh* (an entity such as a tariff sensor, or a template) to switch on the
     [estimated savings](#estimated-savings), and the reference start used for them,
3. Repeat for further zones.

## Releases

Releases are automatic. A pull request needs one approval from the code owner; after it is
merged, [Auto release](.github/workflows/auto-release.yml) reads the pull request titles since
the last `v*` tag and, when something releasable landed, creates the tag and a GitHub Release
with `predictive_heating.zip` (the integration, with the released version in `manifest.json`).
The version of record is the git tag; `manifest.json` in the repository is not edited per release.

The pull request title (checked by [PR title](.github/workflows/pr-title.yml)) is a
Conventional Commit and decides the bump:

| Title | Release |
|---|---|
| `feat: ...` | minor |
| `fix:`, `perf:`, `revert:`, `security:`, `deps(security):` | patch |
| `feat!: ...`, `fix!: ...` or a `BREAKING CHANGE:` footer | major (minor while below 1.0.0) |
| `deps:`, `ci:`, `chore:`, `docs:`, `test:`, `build:`, `refactor:`, `style:` | no release |

Dry run: *Actions → Auto release → Run workflow* with `dry_run` prints the next version
without publishing anything. The first release is `v0.7.4`, the version already declared.

### Entities or templates

The indoor and the outdoor fields can each hold several lines. The setting *How to combine several sensors* (average, median or first valid sensor in the order of the lines) applies to both. A line that fails is skipped.

The *Temperature sensors*, *Outdoor temperature* (both can hold several lines), *Season* and *Inhibit* fields take either an entity id or a template. A value that
contains `{{` or `{%` is treated as a template, anything else as an entity id.

| Field | Example | Result |
|---|---|---|
| Outdoor temperature | `sensor.outside_temperature` | the state of the sensor |
| Outdoor temperature | `weather.home_2` | the `temperature` attribute of the weather entity |
| Outdoor temperature | `{{ state_attr('weather.home_2', 'temperature') }}` | the rendered number |
| Season | `sensor.season` + attribute `season` | `winter` means winter |
| Indoor sensor | `{{ state_attr('climate.living', 'current_temperature') }}` | the rendered number, averaged with the other sensors |
| Inhibit | `{{ is_state('input_boolean.away', 'on') }}` | `true` inhibits |
| Season | `{{ 'winter' if now().month in [11, 12, 1, 2, 3] else 'summer' }}` | `winter` or `summer` |

A template that cannot be parsed is rejected in the dialog. A template that renders nothing usable
(`unknown`, `unavailable`, empty, not a number) is handled like an unavailable sensor: the outdoor
value is remembered, then assumed (see below); the season falls back to the calendar. A template that
raises an error at run time adds the *problem* `template_error` and is logged once.

On first start each zone replays the last 14 days of recorder history so the models are not blind
(`predictive_heating.import_history` repeats this).

## Safe rollout

Every AC starts in **observe**. Nothing is ever commanded until you set an AC's *controller* to
`control`. Suggested path: run in observe for a week, compare *Recommended start* and each AC's
*start time* with what you would have done, check *Model error (MAE)*, then switch the units you
trust to `control`. `Heat now` and the setback only ever touch units in `control`.

In control mode: commands only where a unit differs from the wanted state; at most 3 attempts per
run; a failing unit never aborts the run; never starts while the inhibit entity is on, outside
winter or when the zone is disabled (an active run is aborted without touching the units); a unit
switched back to observe/disabled stops being managed immediately; one run per deadline; a run
ends after 4 hours at the latest; while the model has few observations the margin is raised to 30
minutes; a run survives a Home Assistant restart.

## Services

Every service takes an optional `zone` (the zone's name); without it, **all zones** are addressed.
Only ACs whose *controller* is `control` and that are on in a heating mode are ever commanded, by
any service.

| Service | What it does |
|---|---|
| `set_target` `temperature` | Target temperature of the zone (the same as the number entity). |
| `set_schedule_days` `days` | The days of the recurring deadline, e.g. `[Monday, tue, Friday]`. Full and short names, any case; anything else is rejected and nothing changes. The zone reloads (models are kept). |
| `set_deadline` `time` and/or `at` | `time`: the recurring daily deadline. `at`: a **one-off deadline** (for example the expected arrival time). It wins over the schedule until it has passed, is not limited to winter or weekdays, and **ends the setback**. The planner starts the warm-up at the latest moment that still reaches the target at that time. When the deadline passes, the ACs are left at the target. |
| `clear_one_off_deadline` | Cancel a pending one-off deadline. |
| `setback` `temperature` | House empty: set the controlled ACs that are on to the setback temperature (default 18 °C) with a quiet fan, abort a running warm-up and pause the schedule. **Ignored while a one-off deadline is pending** (somebody is on the way home), so a periodic "house is empty" automation cannot undo a return warm-up. |
| `end_setback` | Clear the setback state without changing any AC. |
| `heat_now` | Start warming immediately (ends the setback). The run ends at the target like any other. |
| `cancel_run`, `reset_model`, `import_history` | As the names say. |

### Building presence automations

The integration does the thermal part (when to start, how long, which ACs); your automations only
decide *whether the house is occupied and when somebody arrives*:

| Situation | Automation |
|---|---|
| Everybody has been away for N minutes (one person leaving changes nothing) | `predictive_heating.setback` |
| Somebody is heading home with an estimated travel time *T* | `predictive_heating.set_deadline` with `at: now + T` (repeat on every ETA update; harmless) |
| That person turns around / is no longer heading home | `clear_one_off_deadline`, then `setback` |
| Somebody is home and the zone is still in setback | `predictive_heating.heat_now` |
| Morning on weekdays | Nothing: the recurring deadline runs by itself unless the zone is in setback |
| One zone should only follow the schedule on some days (for example a bedroom) | *Configure* the zone and select its days; the *Schedule* switch stops the recurring deadline from being applied (the recommendation, predictions and learning keep running with the *Deadline* time and the zone target) |

Because a one-off deadline carries the arrival time, the warm-up starts when it must, not when
somebody first sets off; staying late or being out of town starts nothing until the ETA is close.

## Unavailable sensors and ACs

Failures degrade the result instead of stopping it:

| What fails | What happens |
|---|---|
| One zone sensor | The remaining sensors are combined (average, median or first valid, as configured). |
| All zone sensors | The ACs' own room temperature is used (*problem*: `zone_temperature_from_units`). |
| Outdoor sensor or template | The last known value is used; with none ever seen, 5 °C is assumed (*problem*: `outdoor_assumed`). |
| One AC unit | It is dropped from the plan (role `unavailable`; `not_on` if it is merely off); the others are planned alone. It rejoins automatically when it returns. |
| All ACs and all sensors | Nothing to recommend with: status `no_data`. |

Learning is stricter than planning: a sample is only learned from when the zone temperature comes
from the configured sensors, the outdoor value is fresh, and every AC's state is known. When the
set of contributing sensors changes (a sensor drops out and the average jumps) the current learning
window is discarded so the jump is never mistaken for heating.

## Entities

One device per zone.

- Zone sensors: **summary** (a sentence such as *"Living area: 19.4 °C, target 23.0 °C by Mon
  07:10. Start Living, Dining at 05:42 (in 1 h 20 min) …"*), zone temperature, outdoor
  temperature, predicted temperature at deadline, predicted heating duration, recommended start,
  next deadline, status, active model, model error (MAE), windows learned, and, when a price is
  set, **estimated savings** (one per zone).
- **Per AC unit**: *state* (off / heating / on at setpoint / other / unavailable, with hvac mode,
  setpoint, fan, its own temperature, role in the plan, model used, start times), *start time*
  (when the plan switches it on; empty if it is not needed), *controller* (disabled / observe /
  control) and *model* (default / auto / a model).
- Zone controls: target temperature, safety margin, warm-up AC setpoint, deadline, enabled,
  default model, heat now. Binary sensors: deadline at risk, heating run, data problem.
- Services: see [Services](#services). Extra zone entities: *Setback* and *Schedule*
  switches, *Setback temperature* number.

### Estimated savings

Set the *price of one kWh* in the zone options and the zone gets one entity, **Estimated savings**
(a monetary total in your Home Assistant currency). Nothing else about energy or cost is
exposed; the figures below are only kept inside the zone.

- **Measured:** while a *scheduled* warm-up runs, the energy counters of the zone's AC units that
  take part in it are read on every update. The counter is found on the same device as the
  `climate` entity (a sensor with device class *energy*, in Wh, kWh or MWh; a cumulative counter
  is preferred). A counter that drops (a daily counter at midnight) counts as a reset; an
  unavailable reading adds nothing and the energy used meanwhile is counted when it returns.
  Each increment is priced with the price at that moment, so a day/night tariff is handled.
- **Estimated:** the saving is the cost of a reference run minus the measured cost. The reference
  run starts *reference start* minutes before the deadline (default 60, change it to your usual
  lead time) at the same average power as the real run, and is never shorter than the real run.
  It is priced with the price when the real run started. The reference extra minutes are charged at the
  run's average power, which is higher than holding a warm room, so the figure leans optimistic.
  It is an estimate, not a measurement; the entity says so in its attributes (`estimate: true`).
- **Counted:** only finished scheduled warm-ups (and return deadlines) that reached the target or
  timed out. Manual *Heat now* runs, aborted runs, runs with no energy counter and runs
  without a readable price are not counted. With the **Schedule** switch off the zone only
  recommends, so nothing accrues until the schedule runs again.

### Diagnostics

*Settings → Devices & services → Predictive Heating → ⋮ → Download diagnostics* lists, per AC
unit and in the Home Assistant time zone: when it should be started **in the plan**
(`start_in_plan`) and when it would have to start **if it heated alone** (`start_if_alone`), whether
it can reach the target alone, its state, controller mode, model, plus the model comparison, run
outcomes, decision log and current problems.

## How it works

<p align="center">
  <img src="branding/docs/prediction-flow.svg" alt="Prediction pipeline: sensor data, state estimation, prediction, optimization, control, with a feedback loop back to the model" width="100%">
</p>

<p align="center">
  <img src="branding/docs/control-loop.svg" alt="Control loop between Home Assistant, the predictive service and the AC units" width="85%">
</p>

```
sensors ──> zone temperature (mean/median/first of valid sensors)
climates ─> which units are heating (hvac_action, else setpoint − unit temperature ≥ gap)
              │
              ▼
        samples every 2 min ──> windows (15–45 min, one heating pattern, first 4 min after a switch skipped)
              │
              ▼  every model first PREDICTS the window, then learns from it
      ┌── per_unit_rc (+ fast / stable variants) : dT/dt = Σ q_i·u_i − k·(T − T_out)
      ├── lumped_rc   : dT/dt = q·[any unit] − k·(T − T_out)
      └── constant_rate (baseline)         non-negative, forgetting per window, weak prior
              │
              ▼
   rolling out-of-sample error per model ──> "auto" picks the best
              │
              ▼
   planner: zone model = default model's heat loss + each AC's gain from ITS model;
            ACs that are on hold their own setpoint while the plan waits (thermostat floor);
            simulate every combination of the planned ACs, latest start that still reaches the target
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
- `tests/test_integration.py` — Home Assistant: zones and the one-zone-per-AC rule, per-AC modes
  and model overrides, observe sends nothing, control start/finish/fan/hold-target, inhibit, winter
  gating, service failure and retries, restart resume, unavailable sensors and ACs, sensor
  dropout, local-time diagnostics.

Not tested: real air conditioners. Run *observe* first.
