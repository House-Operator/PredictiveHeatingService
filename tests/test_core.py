"""Tests of the pure-Python core (no Home Assistant needed)."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import random
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.predictive_heating.core import predictor as P
from custom_components.predictive_heating.core.engine import AUTO, Engine
from custom_components.predictive_heating.core.heating import infer_heating
from custom_components.predictive_heating.core.history import ClimateRow, Series, UnitHistory, build_samples
from custom_components.predictive_heating.core.linalg import nnls_normal, solve
from custom_components.predictive_heating.core.models import LumpedRC, PerUnitRC, Window
from custom_components.predictive_heating.core.schedule import next_deadline
from custom_components.predictive_heating.core.windows import Sample, WindowBuilder
from custom_components.predictive_heating.core.zone import zone_temperature

from .helpers import approx

SOFIA = ZoneInfo("Europe/Sofia")
T0 = datetime(2026, 12, 14, 0, 0, tzinfo=SOFIA)


# --- linalg -----------------------------------------------------------------
def test_solve_and_nnls():
    assert solve([[2.0, 0.0], [0.0, 4.0]], [2.0, 8.0]) == approx([1.0, 2.0])
    # unconstrained optimum is negative in x1 -> must be clipped to zero
    x = nnls_normal([[1.0, 0.9], [0.9, 1.0]], [1.0, -0.5])
    assert all(v >= 0 for v in x)
    assert x[1] == approx(0.0)


# --- zone -------------------------------------------------------------------
def test_zone_temperature_ignores_faults():
    assert zone_temperature([20.0, 22.0]) == (21.0, 2)
    assert zone_temperature([20.0, None]) == (20.0, 1)
    assert zone_temperature([20.0, 99.0]) == (20.0, 1)
    assert zone_temperature([None, None]) == (None, 0)
    assert zone_temperature([20.0, 22.0], "first") == (20.0, 2)
    assert zone_temperature([20.0, 22.0, 30.0], "median")[0] == 22.0


# --- heating detection --------------------------------------------------------
def test_infer_heating():
    assert infer_heating("heat", 27, 20, None) is True
    assert infer_heating("heat", 27, 26.8, None) is False
    assert infer_heating("off", 27, 20, None) is False
    assert infer_heating("cool", 18, 25, None) is False
    assert infer_heating("unavailable", 27, 20, None) is None
    assert infer_heating("heat", None, 20, None) is None
    assert infer_heating("heat", 27, 26.9, "heating") is True  # hvac_action wins
    assert infer_heating("heat", 27, 20, "idle") is False


# --- schedule -----------------------------------------------------------------
def test_next_deadline_weekdays_and_dst():
    fri_evening = datetime(2026, 12, 18, 20, 0, tzinfo=SOFIA)
    d = next_deadline(fri_evening, time(7, 10), {0, 1, 2, 3, 4}, SOFIA)
    assert d == datetime(2026, 12, 21, 7, 10, tzinfo=SOFIA)  # Monday
    # inside the grace period the finished deadline is still returned
    now = datetime(2026, 12, 21, 7, 20, tzinfo=SOFIA)
    assert next_deadline(now, time(7, 10), set(), SOFIA, grace_min=30) == datetime(2026, 12, 21, 7, 10, tzinfo=SOFIA)
    following = next_deadline(now, time(7, 10), set(), SOFIA)
    assert following is not None and following.day == 22
    # spring-forward night: 07:10 wall time stays 07:10
    sat = datetime(2027, 3, 27, 22, 0, tzinfo=SOFIA)
    d = next_deadline(sat, time(7, 10), set(), SOFIA)
    assert d is not None
    assert (d.hour, d.minute, d.day) == (7, 10, 28)
    assert d.utcoffset() == timedelta(hours=3)


# --- windows --------------------------------------------------------------------
def test_windows_split_on_pattern_change_and_drop_short():
    b = WindowBuilder()
    got: list[Window] = []
    for m in range(0, 61, 5):
        h: tuple[float, ...] = (1.0, 0.0) if m < 30 else (0.0, 0.0)
        got += b.add(Sample(T0 + timedelta(minutes=m), 20 + m * 0.05, 0.0, h))
    assert len(got) == 1 and got[0].heating == (1.0, 0.0)
    assert got[0].dt_min == 30


def test_windows_discard_on_invalid_sample_and_gap():
    b = WindowBuilder()
    for m in range(0, 20, 5):
        b.add(Sample(T0 + timedelta(minutes=m), 20.0, 0.0, (0.0,)))
    assert b.add(Sample(T0 + timedelta(minutes=20), None, 0.0, (0.0,))) == []
    assert b.open_minutes == 0
    b.add(Sample(T0 + timedelta(minutes=25), 20.0, 0.0, (0.0,)))
    # 60 minute hole: the earlier start must not be stretched over the gap
    assert b.add(Sample(T0 + timedelta(minutes=85), 20.0, 0.0, (0.0,))) == []


# --- learning -----------------------------------------------------------------------
TRUE_Q = (0.08, 0.05)  # living, dining (deg C/min)
TRUE_K = 0.006


def _simulate(days: int = 10, seed: int = 1, noise: float = 0.05) -> list[Sample]:
    """Synthetic house: random unit patterns, daily outdoor swing, quantised sensors."""
    rnd = random.Random(seed)
    t = 19.0
    heating: tuple[float, ...] = (0.0, 0.0)
    out: list[Sample] = []
    for step in range(days * 24 * 12):  # 5 minute steps
        ts = T0 + timedelta(minutes=5 * step)
        if step % 18 == 0:
            heating = rnd.choice([(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)])
        if t > 26.0:  # thermostat: a real house is never left to wander to extremes
            heating = (0.0, 0.0)
        elif t < 15.0:
            heating = (1.0, 1.0)
        t_out = 4.0 + 5.0 * __import__("math").sin(step / 288 * 6.283)
        measured = round((t + rnd.gauss(0, noise)) * 4) / 4  # 0.25 resolution
        # the sample carries the state *at* ts; the heating applies to the following interval
        out.append(Sample(ts, measured, t_out, heating))
        for _ in range(5):
            t += TRUE_Q[0] * heating[0] + TRUE_Q[1] * heating[1] - TRUE_K * (t - t_out)
    return out


def test_per_unit_model_recovers_true_parameters():
    engine = Engine(2)
    learned = engine.ingest_many(_simulate())
    assert learned > 100
    p = engine.models["per_unit_rc"].params()
    assert p["heating_per_unit"][0] == approx(TRUE_Q[0], abs=0.025)
    assert p["heating_per_unit"][1] == approx(TRUE_Q[1], abs=0.025)
    assert p["heat_loss"] == approx(TRUE_K, abs=0.003)


def test_comparison_prefers_better_models_and_auto_selects():
    engine = Engine(2)
    engine.ingest_many(_simulate())
    cmp = engine.comparison()
    family = [k for k in cmp if k.startswith("per_unit_rc")]
    assert len(family) == 3
    for key in family:  # units differ in power, so telling them apart wins
        assert cmp[key]["mae"] < cmp["lumped_rc"]["mae"]
        assert cmp[key]["mae"] < cmp["constant_rate"]["mae"]
    assert engine.best_key() in family
    assert engine.active_key == engine.best_key()
    engine.select("constant_rate")
    assert engine.active_key == "constant_rate"
    engine.select(AUTO)
    assert engine.active_key == engine.best_key()


def test_unit_models_mix_and_unit_override_wins():
    engine = Engine(2)
    engine.ingest_many(_simulate())
    engine.select("per_unit_rc")
    base = engine.models["per_unit_rc"]
    # same model everywhere reproduces the plain model
    same = engine.mixed(["per_unit_rc", "per_unit_rc"], [0, 1])
    for h in [(1.0, 0.0), (0.0, 1.0), (1.0, 1.0), (0.0, 0.0)]:
        assert same.rate(20.0, 5.0, h) == approx(base.rate(20.0, 5.0, h))
    # the unit override changes only that unit's contribution
    mixed = engine.mixed([None, "constant_rate"], [0, 1])
    solo_dining = mixed.rate(20.0, 5.0, (0.0, 1.0)) - mixed.rate(20.0, 5.0, (0.0, 0.0))
    const = engine.models["constant_rate"]
    expected = (const.rate(20.0, 5.0, (1.0, 1.0)) - const.rate(20.0, 5.0, (0.0, 0.0))) / 2
    assert solo_dining == approx(expected)
    solo_living = mixed.rate(20.0, 5.0, (1.0, 0.0)) - mixed.rate(20.0, 5.0, (0.0, 0.0))
    assert solo_living == approx(base.rate(20.0, 5.0, (1.0, 0.0)) - base.rate(20.0, 5.0, (0.0, 0.0)))
    # "default"/"auto"/unknown resolve to real models
    assert engine.resolve("default") == "per_unit_rc"
    assert engine.resolve(None) == "per_unit_rc"
    assert engine.resolve("nope") == "per_unit_rc"
    assert engine.resolve("auto") in engine.models


def test_plan_with_mixed_models_and_unavailable_unit():
    engine = Engine(2)
    engine.ingest_many(_simulate())
    engine.select("per_unit_rc")
    both = engine.plan([0, 1], 20.0, 6.0, 23.0, 240, 10.0, unit_keys=[None, None])
    only_living = engine.plan([0], 20.0, 6.0, 23.0, 240, 10.0, unit_keys=[None, None])
    assert both.status != P.STATUS_NO_UNITS and only_living.status != P.STATUS_NO_UNITS
    assert all(c.units == (0,) for c in only_living.candidates)  # the other unit is not considered
    assert engine.plan([], 20.0, 6.0, 23.0, 240, 10.0, unit_keys=[None, None]).status == P.STATUS_NO_UNITS


def test_persistence_roundtrip_and_layout_change():
    engine = Engine(2)
    engine.ingest_many(_simulate(days=4))
    restored = Engine.from_dict(engine.to_dict(), 2)
    a, b = engine.models["per_unit_rc"], restored.models["per_unit_rc"]
    assert b.params()["heat_loss"] == approx(a.params()["heat_loss"])
    assert restored.windows_seen == engine.windows_seen
    assert restored.errors["lumped_rc"].count == engine.errors["lumped_rc"].count
    # unit layout changed -> start fresh instead of mixing incompatible state
    assert Engine.from_dict(engine.to_dict(), 3).windows_seen == 0
    # garbage never raises
    assert Engine.from_dict({"n_units": 2, "models": {"per_unit_rc": {"state": {"a": "x"}}}}, 2)
    assert Engine.from_dict("junk", 2).windows_seen == 0  # pyright: ignore[reportArgumentType]


def test_model_state_survives_corruption():
    m = PerUnitRC(2)
    m.load_dict({"n_units": 2, "n_obs": 3, "state": {"a": [[1]], "b": [1]}})
    assert m.params()["heat_loss"] == approx(0.007)  # still the prior


# --- predictor -----------------------------------------------------------------------
class Fixed(LumpedRC):
    """Deterministic model: heats 0.1 C/min, loses 0.002 per degree and minute."""

    def __init__(self, n: int) -> None:
        super().__init__(n)
        self.theta = [0.1, 0.002]

    def observe(self, window: Window) -> None:
        pass


def test_plan_start_time_is_latest_feasible():
    m = Fixed(2)
    plan = P.plan(m, 2, [0, 1], t_zone=20.0, t_out=0.0, target=23.0, minutes_to_deadline=180, margin_min=10)
    assert plan.status == P.STATUS_WAITING
    c = plan.chosen
    assert c is not None and plan.start_in_min is not None
    # starting at the proposed time must reach the goal
    pattern = tuple(1.0 if u in c.units else 0.0 for u in range(2))
    ok, _ = P._simulate_start(m, 20.0, 0.0, pattern, (0.0, 0.0), int(plan.start_in_min), 170, 22.8)
    assert ok
    assert plan.predicted_at_deadline is not None and plan.predicted_at_deadline >= 22.8
    assert plan.heating_minutes is not None and plan.heating_minutes < 170


def test_plan_no_heating_needed_when_warm():
    plan = P.plan(Fixed(2), 2, [0, 1], 23.5, 21.0, 23.0, 60, 10)
    assert plan.status == P.STATUS_NO_HEATING_NEEDED and plan.start_in_min is None


def test_plan_at_risk_starts_now_with_everything():
    plan = P.plan(Fixed(2), 2, [0, 1], 10.0, 0.0, 23.0, 30, 10)
    assert plan.status in (P.STATUS_AT_RISK, P.STATUS_UNREACHABLE)
    assert plan.chosen is not None
    assert plan.at_risk and plan.start_in_min == 0 and plan.chosen.units == (0, 1)


def test_plan_no_units_and_single_unit_fallback():
    assert P.plan(Fixed(2), 2, [], 20, 0, 23, 120, 10).status == P.STATUS_NO_UNITS
    plan = P.plan(Fixed(2), 2, [1], 20.0, 0.0, 23.0, 240, 10)
    assert plan.chosen is not None and plan.chosen.units == (1,)


def test_plan_prefers_cheaper_combination():
    # plenty of time: one unit is enough and cheaper than two
    plan = P.plan(Fixed(2), 2, [0, 1], 22.0, 0.0, 23.0, 300, 10)
    assert plan.chosen is not None and len(plan.chosen.units) == 1


# --- history bootstrap -------------------------------------------------------------------
def test_build_samples_carries_values_forward_and_marks_outages():
    rows = [ClimateRow(T0, "heat", 27.0)]
    temps: Series = [(T0 + timedelta(minutes=m), 20.0 + m * 0.05) for m in range(0, 120, 10)]
    unit = UnitHistory(rows, temps)
    out: Series = [(T0, 3.0)]  # a flat outdoor sensor: one row, valid until it changes
    s = build_samples(T0, T0 + timedelta(minutes=100), 5, [temps], out, [unit])
    assert all(x.heating == (1.0,) for x in s)
    assert all(x.valid and x.t_out == 3.0 for x in s)

    # a safety net can still be requested
    short = build_samples(T0, T0 + timedelta(minutes=100), 5, [temps], out, [unit], max_age_min=30)
    assert short[0].valid and not short[-1].valid

    # an unavailable period (None row) invalidates exactly that period
    out2: Series = [(T0, 3.0), (T0 + timedelta(minutes=40), None), (T0 + timedelta(minutes=60), 3.0)]
    s2 = build_samples(T0, T0 + timedelta(minutes=100), 5, [temps], out2, [unit])
    flags = [x.valid for x in s2]
    assert flags[:8] == [True] * 8 and flags[8:12] == [False] * 4 and flags[12:] == [True] * 9

    # an unavailable unit invalidates the sample too
    unit.climate.append(ClimateRow(T0 + timedelta(minutes=50), "unavailable", None))
    s3 = build_samples(T0, T0 + timedelta(minutes=100), 5, [temps], out, [unit])
    assert not s3[-1].valid and s3[0].valid


# --- closed loop: learn, then hit the deadline ----------------------------------------
def test_closed_loop_reaches_target_on_time_without_heating_too_early():
    rnd = random.Random(7)
    engine = Engine(2)
    engine.ingest_many(_simulate(days=7, seed=3))
    assert engine.active.ready

    results: list[tuple[float, int | None, tuple[int, ...]]] = []
    for day in range(5):
        t_out = 4.0 + 1.5 * day  # warm enough that 23 C is physically reachable
        t = 19.5 + rnd.uniform(-0.5, 0.5)  # overnight temperature varies
        deadline_min = 6 * 60  # simulate from 01:10 to 07:10
        started_at: int | None = None
        units: tuple[int, ...] = ()
        for minute in range(deadline_min):
            left = deadline_min - minute
            if started_at is None:
                p = engine.plan([0, 1], t, t_out, 23.0, left, 10.0)
                if p.chosen is not None and (
                    p.status in (P.STATUS_START_NOW, P.STATUS_AT_RISK, P.STATUS_UNREACHABLE)
                    or (p.status == P.STATUS_WAITING and p.start_in_min is not None and p.start_in_min <= 1)
                ):
                    started_at, units = minute, p.chosen.units
            heating: tuple[float, ...] = (
                tuple(1.0 if i in units else 0.0 for i in range(2)) if started_at is not None else (0.0, 0.0)
            )
            t += TRUE_Q[0] * heating[0] + TRUE_Q[1] * heating[1] - TRUE_K * (t - t_out)
        results.append((t, started_at, units))

    for t_final, started_at, units in results:
        assert started_at is not None
        assert t_final >= 22.6, f"missed the target: {t_final:.2f}"  # within 0.4 C
        assert t_final <= 24.5, f"overshoot: {t_final:.2f}"
        assert started_at > 60, "started absurdly early"


# --- extension point: a new model needs only rate/observe/params/state -------------------
def test_custom_model_is_compared_and_selectable(monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.predictive_heating.core import models as M

    class AlwaysTwenty(M.ThermalModel):
        key = "always_twenty"
        label = "Always 20"

        def rate(self, t_in: float, t_out: float, heating: tuple[float, ...]) -> float:
            return 0.01 * (20.0 - t_in)

        def observe(self, window: Window) -> None:
            self.n_obs += 1

        def params(self) -> dict[str, Any]:
            return {}

        def _state(self) -> dict[str, Any]:
            return {}

        def _load(self, state: dict[str, Any]) -> None:
            pass

    monkeypatch.setitem(M.MODEL_REGISTRY, AlwaysTwenty.key, AlwaysTwenty)
    engine = Engine(2)
    engine.ingest_many(_simulate(days=3))
    assert "always_twenty" in engine.comparison()
    assert engine.comparison()["always_twenty"]["mae"] > engine.comparison()["per_unit_rc"]["mae"]
    engine.select("always_twenty")
    assert engine.active_key == "always_twenty"
    # and it survives persistence
    assert Engine.from_dict(engine.to_dict(), 2, "always_twenty").active_key == "always_twenty"


# --- thermostat floor: an AC that is on keeps the room from cooling below its setpoint ------
def test_floor_prevents_phantom_heating_when_the_ac_holds_the_room_warm():
    m = Fixed(2)
    # outdoors 0 C, room 24 C, deadline in 9 h: free cooling would drop it far below 23
    free = P.plan(m, 2, [0], 24.0, 0.0, 23.0, 540, 10)
    assert free.status != P.STATUS_NO_HEATING_NEEDED
    # the AC holds 27 C: the room never cools, nothing to do
    held = P.plan(m, 2, [0], 24.0, 0.0, 23.0, 540, 10, floor=26.8)
    assert held.status == P.STATUS_NO_HEATING_NEEDED


def test_floor_postpones_the_start_and_shortens_the_run():
    m = Fixed(2)
    free = P.plan(m, 2, [0], 24.0, 0.0, 23.0, 540, 10)
    setback = P.plan(m, 2, [0], 24.0, 0.0, 23.0, 540, 10, floor=17.8)
    assert setback.status in (P.STATUS_WAITING, P.STATUS_START_NOW)
    assert setback.start_in_min is not None and free.start_in_min is not None
    assert setback.start_in_min > free.start_in_min  # later: the room only falls to ~18
    # a room colder than the setpoint is already being heated by the AC: it does not fall further
    cold = P.plan(m, 2, [0], 15.0, 0.0, 23.0, 540, 10, floor=17.8)
    nofloor = P.plan(m, 2, [0], 15.0, 0.0, 23.0, 540, 10)
    assert cold.start_in_min is not None and nofloor.start_in_min is not None
    assert cold.start_in_min >= nofloor.start_in_min


def test_parse_days_accepts_full_and_short_names_and_rejects_the_rest() -> None:
    from custom_components.predictive_heating.core.schedule import parse_days

    assert parse_days(["Monday", "tue", "WEDNESDAY", "Thu."]) == ["mon", "tue", "wed", "thu"]
    assert parse_days("Sat, sunday  mon") == ["mon", "sat", "sun"]
    assert parse_days(["fri", "Friday"]) == ["fri"]
    assert parse_days([]) == []
    for bad in (["DSDsadas"], ["Mon", "Funday"], "Mon,xyz", 5):
        with pytest.raises(ValueError):
            parse_days(bad)
