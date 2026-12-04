"""The solver as a service: stateless request handlers over plain data.

The plan of record lives in the backend's database, not here. Every request
therefore carries a Snapshot of the world (plan, clock, outages, revealed
tasks) and every reply carries the next one. The only thing this process
keeps is the static scenario data, which is large and never changes.

Because a reply is computed from the snapshot it was given, the backend can
tell a stale result from a current one by comparing versions before it commits.
"""

from __future__ import annotations

import time
from bisect import bisect_right
from dataclasses import asdict, dataclass, field
from functools import lru_cache

from kepler import eosbench, scenarios
from kepler.dynamic import (
    CloudReveal,
    Degradation,
    Event,
    Outage,
    PriorityChange,
    UrgentRequest,
    World,
    apply,
    current_orbit,
    violations,
)
from kepler.episodes import initial_world, with_urgent_pool
from kepler.explain import Change, describe, diff
from kepler.plan import Plan
from kepler.problem import Problem
from kepler.repair import repair


@dataclass
class Snapshot:
    """Everything that changes over a scenario's life, in JSON-friendly form."""

    scenario: str
    version: int = 0
    now: int = 0
    tasks: list[int] = field(default_factory=list)  # scheduled task indices...
    windows: list[int] = field(default_factory=list)  # ...the window each uses...
    starts: list[int] = field(default_factory=list)  # ...and its start time
    outages: list[tuple[int, int, int]] = field(default_factory=list)  # (satellite, from, until)
    arrivals: dict[int, int] = field(default_factory=dict)  # revealed urgent task -> time
    clouded: list[int] = field(default_factory=list)
    derated: list[tuple[int, int, float]] = field(
        default_factory=list
    )  # (satellite, first orbit, factor)
    priorities: dict[int, float] = field(default_factory=dict)  # operator overrides


@dataclass
class Reply:
    snapshot: Snapshot
    base_version: int  # the version this result was computed from
    event: str
    changes: list[Change]
    objective_before: float  # as the event left the plan, before repair
    objective_after: float
    solver_ms: float
    violations: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


@lru_cache(maxsize=4)
def scenario(scenario_id: str) -> tuple[Problem, tuple[int, ...]]:
    """Static data for an instance: the problem and its urgent pool."""
    problem, pool = with_urgent_pool(scenarios.load(scenario_id))
    return problem, tuple(pool)


def to_world(snap: Snapshot) -> World:
    problem, pool = scenario(snap.scenario)
    plan = Plan(problem)
    for sat, start, until in snap.outages:
        plan.outages[sat].append((start, until))
    plan.arrival = {int(t): at for t, at in snap.arrivals.items()}
    plan.clouded = set(snap.clouded)
    plan.derated = {sat: (orbit, factor) for sat, orbit, factor in snap.derated}
    plan.priority = {int(t): float(p) for t, p in snap.priorities.items()}
    # Insert in start order so each placement is checked against what precedes it.
    for start, task, window in sorted(zip(snap.starts, snap.tasks, snap.windows)):
        if start >= snap.now and not plan.fits(task, window, start):
            raise ValueError(
                f"snapshot v{snap.version}: {problem.task_ids[task]} does not fit its slot"
            )
        plan.add(task, window, start)
    known = [True] * problem.n_tasks
    for t in pool:
        known[t] = t in plan.arrival
    return World(problem, plan, snap.now, known)


def to_snapshot(world: World, scenario_id: str, version: int) -> Snapshot:
    plan = world.plan
    placed = plan.assignments()
    return Snapshot(
        scenario=scenario_id,
        version=version,
        now=world.now,
        tasks=[t for t, _, _ in placed],
        windows=[w for _, w, _ in placed],
        starts=[s for _, _, s in placed],
        outages=[(sat, a, b) for sat, spans in enumerate(plan.outages) for a, b in spans],
        arrivals=dict(plan.arrival),
        clouded=sorted(plan.clouded),
        derated=[(sat, orbit, factor) for sat, (orbit, factor) in sorted(plan.derated.items())],
        priorities=dict(plan.priority),
    )


def initial(scenario_id: str) -> Snapshot:
    """The offline plan every episode starts from."""
    problem, pool = scenario(scenario_id)
    world = initial_world(problem, list(pool))
    # Replans only re-validate the satellites they touch, so the plan they
    # start from has to be known good in full.
    rejected = eosbench.upstream_violations(problem, world.plan.assignments())
    if rejected:
        raise ValueError(f"offline plan of {scenario_id} is infeasible: {rejected[:3]}")
    return to_snapshot(world, scenario_id, version=0)


def parse_event(problem: Problem, data: dict) -> Event:
    """Events arrive naming satellites and tasks by id; the solver works on indices."""
    kind, at = data["type"], int(data["time"])
    if kind == "outage":
        sats = tuple(problem.sat_ids.index(s) for s in data["satellites"])
        return Outage(at, sats, int(data.get("until", problem.horizon)))
    if kind == "urgent":
        return UrgentRequest(at, tuple(problem.task_ids.index(t) for t in data["tasks"]))
    if kind == "cloud":
        return CloudReveal(at, tuple(int(w) for w in data["windows"]))
    if kind == "degradation":
        return Degradation(at, problem.sat_ids.index(data["satellite"]), float(data["factor"]))
    if kind == "priority":
        return PriorityChange(at, problem.task_ids.index(data["task"]), float(data["priority"]))
    raise ValueError(f"unknown event type {kind!r}")


def replan(snap: Snapshot, event_data: dict, check: bool = True) -> Reply:
    """Apply one event to a snapshot and repair the plan around it."""
    world = to_world(snap)
    problem = world.problem
    event = parse_event(problem, event_data)
    if event.time < snap.now:
        raise ValueError(f"event at t={event.time} is older than the snapshot clock t={snap.now}")
    if isinstance(event, UrgentRequest):
        _, pool = scenario(snap.scenario)
        unknown = [problem.task_ids[t] for t in event.tasks if t not in pool or world.known[t]]
        if unknown:
            raise ValueError(f"not unrevealed urgent tasks: {', '.join(unknown)}")

    if isinstance(event, PriorityChange):
        _, pool = scenario(snap.scenario)
        name = problem.task_ids[event.task]
        if not 0 < event.priority < float("inf"):
            raise ValueError(f"priority must be a positive number, not {event.priority!r}")
        if event.task in pool:
            raise ValueError(f"{name} is an urgent request; its priority is fixed")
        if world.plan.scheduled(event.task) and world.plan.start[event.task] < event.time:
            raise ValueError(f"{name} has already been observed")

    before = world.plan.copy()
    started = time.perf_counter()
    lost = apply(world, event)
    after_event = world.plan.copy()
    stats = repair(world, lost)
    solver_ms = 1000 * (time.perf_counter() - started)

    problems: list[str] = []
    if check:
        problems = violations(world, after_event)
        problems += eosbench.upstream_violations(problem, _retimed(before, world.plan))
    return Reply(
        snapshot=to_snapshot(world, snap.scenario, snap.version + 1),
        base_version=snap.version,
        event=describe(problem, event),
        changes=diff(before, world.plan, event, lost, stats.displaced_by),
        objective_before=after_event.value,
        objective_after=world.plan.value,
        solver_ms=solver_ms,
        violations=problems,
    )


def _retimed(before: Plan, after: Plan) -> list[tuple[int, int, int]]:
    """Assignments of every satellite whose timeline differs between two plans.

    EOS-Bench judges an assignment against the others on the same satellite
    only, so a satellite the repair left alone would be replayed to the same
    verdict it got when its timeline last changed. Checking the rest keeps the
    cost of validation in step with the size of the change, not of the plan.
    """
    return [
        (task, after.window[task], after.start[task])
        for sat in range(after.problem.n_sats)
        if before.tasks[sat] != after.tasks[sat] or before.starts[sat] != after.starts[sat]
        for task in after.tasks[sat]
    ]


def fleet_state(snap: Snapshot) -> list[dict]:
    """Readiness of each satellite at the snapshot's clock."""
    world = to_world(snap)
    plan, problem, h, now = world.plan, world.problem, world.problem.hot, snap.now
    rows = []
    for sat, name in enumerate(problem.sat_ids):
        down = next((until for start, until in plan.outages[sat] if start <= now < until), None)
        orbit = current_orbit(world, sat, now)
        power_cap, data_cap = plan.caps(sat, orbit)
        upcoming = bisect_right(plan.starts[sat], now - 1)
        next_task = plan.tasks[sat][upcoming] if upcoming < len(plan.tasks[sat]) else None
        starts, _ = h.sat_windows[sat]
        next_window = bisect_right(starts, now)
        rows.append(
            {
                "satellite": name,
                "state": "outage"
                if down is not None
                else ("derated" if sat in plan.derated else "nominal"),
                "outage_until": down,
                "orbit": orbit,
                "power_margin": _margin(power_cap, plan.orbit_power.get((sat, orbit), 0.0)),
                "storage_margin": _margin(data_cap, plan.orbit_data.get((sat, orbit), 0.0)),
                "observations_ahead": len(plan.tasks[sat]) - upcoming,
                "next_observation": None if next_task is None else plan.start[next_task],
                "next_pass": starts[next_window] if next_window < len(starts) else None,
            }
        )
    return rows


def _margin(cap: float, used: float) -> float | None:
    """Unused share of an orbit budget; None when the budget is unlimited."""
    return None if cap <= 0 else max(0.0, 1.0 - used / cap)
