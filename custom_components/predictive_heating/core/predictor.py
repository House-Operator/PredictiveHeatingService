"""Forward simulation and start-time search."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

from .models import ThermalModel

MAX_SIM_MIN = 480
MAX_FULL_SEARCH = 6  # above this, not every subset of units is evaluated
TOLERANCE = 0.2  # degrees C below the target that still counts as reached


@dataclass
class Candidate:
    """One combination of heating units and what the model says about it."""

    units: tuple[int, ...]  # indexes of the units that heat
    heating_minutes: float | None  # minutes of heating needed from the start, None = unreachable
    latest_wait_min: float | None  # how long heating can be postponed from now
    feasible: bool
    predicted_at_deadline: float  # temperature at the deadline when started at the latest start
    cost: float  # unit-minutes: an energy proxy, not measured energy


@dataclass
class Plan:
    status: str  # see STATUS_*
    candidates: list[Candidate] = field(default_factory=list[Candidate])
    chosen: Candidate | None = None
    start_in_min: float | None = None  # minutes from now until heating should start
    heating_minutes: float | None = None
    predicted_at_deadline: float | None = None
    at_risk: bool = False


STATUS_NO_HEATING_NEEDED = "no_heating_needed"
STATUS_WAITING = "waiting"
STATUS_START_NOW = "start_now"
STATUS_AT_RISK = "deadline_at_risk"
STATUS_UNREACHABLE = "unreachable"
STATUS_NO_UNITS = "no_units"


def heating_vector(n_units: int, units: tuple[int, ...]) -> tuple[float, ...]:
    return tuple(1.0 if i in units else 0.0 for i in range(n_units))


def minutes_to_reach(
    model: ThermalModel,
    t_start: float,
    t_out: float,
    heating: tuple[float, ...],
    target: float,
    limit: float = MAX_SIM_MIN,
) -> float | None:
    """Minutes of heating until ``target - TOLERANCE`` is reached, None if never."""
    goal = target - TOLERANCE
    if t_start >= goal:
        return 0.0
    t = t_start
    for minute in range(1, int(limit) + 1):
        t += model.rate(t, t_out, heating)
        if t >= goal:
            return float(minute)
    return None


def _simulate_start(
    model: ThermalModel,
    t0: float,
    t_out: float,
    heating: tuple[float, ...],
    off: tuple[float, ...],
    wait: int,
    horizon: int,
    goal: float,
    floor: float | None = None,
) -> tuple[bool, float]:
    """Idle for ``wait`` minutes, heat for the rest.

    ``floor`` is the highest setpoint among the units that are on: while the plan
    waits their thermostats keep the room from cooling below it.  A room that is
    already colder than the setpoint is being heated by those units right now, so
    it is held at its current temperature instead (``min(floor, t0)``).

    Returns (temperature at the end is at or above the goal, that temperature).
    """
    t = t0
    hold = min(floor, t0) if floor is not None else None
    for _ in range(wait):
        nxt = t + model.rate(t, t_out, off)
        if hold is not None and nxt < hold:
            nxt = hold
        t = nxt
    for _ in range(horizon - wait):
        t += model.rate(t, t_out, heating)
    return t >= goal, t


def evaluate_candidate(
    model: ThermalModel,
    units: tuple[int, ...],
    n_units: int,
    t0: float,
    t_out: float,
    target: float,
    horizon_min: int,
    floor: float | None = None,
) -> Candidate:
    """Latest start (as a wait from now) for one unit combination."""
    heating = heating_vector(n_units, units)
    off = heating_vector(n_units, ())
    goal = target - TOLERANCE
    horizon = max(int(horizon_min), 0)

    need = minutes_to_reach(model, t0, t_out, heating, target)
    # already warm enough now and it stays that way until the deadline
    _, t_idle = _simulate_start(model, t0, t_out, heating, off, horizon, horizon, goal, floor)
    if t0 >= goal and t_idle >= goal:
        return Candidate(units, 0.0, float(horizon), True, t_idle, 0.0)

    feasible_now, t_now = _simulate_start(model, t0, t_out, heating, off, 0, horizon, goal, floor)
    if not feasible_now:
        return Candidate(units, need, None, False, t_now, float("inf") if need is None else need * len(units))

    lo, hi = 0, horizon  # lo is feasible, hi may not be
    while lo < hi:
        mid = (lo + hi + 1) // 2
        ok, _ = _simulate_start(model, t0, t_out, heating, off, mid, horizon, goal, floor)
        if ok:
            lo = mid
        else:
            hi = mid - 1
    _, t_end = _simulate_start(model, t0, t_out, heating, off, lo, horizon, goal, floor)
    duration = max(horizon - lo, 0)
    return Candidate(units, float(duration), float(lo), True, t_end, duration * len(units))


def plan(
    model: ThermalModel,
    n_units: int,
    available: list[int],
    t_zone: float,
    t_out: float,
    target: float,
    minutes_to_deadline: float,
    margin_min: float,
    floor: float | None = None,
) -> Plan:
    """Pick the cheapest unit combination that reaches the target in time.

    ``margin_min`` is subtracted from the time available, so the target is
    predicted to be reached ``margin_min`` before the deadline.
    """
    if not available:
        return Plan(status=STATUS_NO_UNITS)

    horizon = int(max(minutes_to_deadline - margin_min, 0))
    combos: list[tuple[int, ...]] = []
    if len(available) <= MAX_FULL_SEARCH:
        for flags in product((0, 1), repeat=len(available)):
            chosen = tuple(u for u, f in zip(available, flags) if f)
            if chosen:
                combos.append(chosen)
    else:  # many units: every single unit and all of them keeps the search small
        combos = [(u,) for u in available] + [tuple(available)]

    candidates = [
        evaluate_candidate(model, c, n_units, t_zone, t_out, target, horizon, floor) for c in combos
    ]
    feasible = [c for c in candidates if c.feasible]
    if feasible:
        # cheapest first; fewer units and a later start break ties
        best = min(
            feasible,
            key=lambda c: (round(c.cost, 3), len(c.units), -(c.latest_wait_min or 0.0)),
        )
        if best.heating_minutes == 0:
            return Plan(
                status=STATUS_NO_HEATING_NEEDED,
                candidates=candidates,
                chosen=best,
                start_in_min=None,
                heating_minutes=0.0,
                predicted_at_deadline=best.predicted_at_deadline,
            )
        wait = best.latest_wait_min or 0.0
        return Plan(
            status=STATUS_START_NOW if wait <= 0 else STATUS_WAITING,
            candidates=candidates,
            chosen=best,
            start_in_min=wait,
            heating_minutes=best.heating_minutes,
            predicted_at_deadline=best.predicted_at_deadline,
        )

    # nothing is feasible: heat with everything available, starting now
    best = max(candidates, key=lambda c: (round(c.predicted_at_deadline, 3), len(c.units)))
    return Plan(
        status=STATUS_AT_RISK if best.heating_minutes is not None else STATUS_UNREACHABLE,
        candidates=candidates,
        chosen=best,
        start_in_min=0.0,
        heating_minutes=best.heating_minutes,
        predicted_at_deadline=best.predicted_at_deadline,
        at_risk=True,
    )
