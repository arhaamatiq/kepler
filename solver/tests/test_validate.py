"""The independent validator must accept what the solvers produce and catch
each kind of fault when one is planted. A checker that cannot fail proves
nothing about the schedules it passes."""

import random

import pytest
from conftest import synthetic_problem

from kepler.bench.validate import History, static_violations
from kepler.construct import greedy_insert
from kepler.dynamic import Outage, UrgentRequest, World, apply
from kepler.plan import Plan
from kepler.repair import repair


def planned(seed: int):
    problem = synthetic_problem(seed, n_sats=4, n_tasks=60)
    rng = random.Random(seed)
    pool = rng.sample(range(problem.n_tasks), 6)
    world = World(problem, Plan(problem), 0, [t not in pool for t in range(problem.n_tasks)])
    greedy_insert(world.plan, world.unscheduled())
    return world, pool


def outage_event(world: World, at: int) -> tuple[Outage, dict]:
    """An outage of the busiest satellite, as an event and as plain data."""
    sat = max(range(world.problem.n_sats), key=lambda s: len(world.plan.tasks[s]))
    event = Outage(at, (sat,), at + 150)
    return event, {"type": "outage", "time": at, "satellites": [sat], "until": at + 150}


@pytest.mark.parametrize("seed", range(20))
def test_plans_the_solvers_produce_pass(seed):
    world, pool = planned(seed)
    p, before = world.problem, world.plan.assignments()
    assert static_violations(p, before) == []

    if seed % 2:
        event, data = outage_event(world, 200)
    else:
        event = UrgentRequest(200, tuple(pool[:3]))
        data = {"type": "urgent", "time": 200, "tasks": list(pool[:3])}
    repair(world, apply(world, event))
    after = world.plan.assignments()

    history = History(p, pool)
    assert history.step(data, before, after) == []
    assert static_violations(p, after) == []
    assert history.objective(after) == pytest.approx(world.plan.value)


def test_static_faults_are_caught():
    world, _ = planned(3)
    p, h, plan = world.problem, world.problem.hot, world.plan
    good = plan.assignments()

    # Two observations on one satellite with no gap between them.
    sat = max(range(p.n_sats), key=lambda s: len(plan.tasks[s]))
    first, second = plan.tasks[sat][0], plan.tasks[sat][1]
    crowded = [(t, w, plan.start[first] if t == second else s) for t, w, s in good]
    assert any("closer than" in v for v in static_violations(p, crowded))

    # An observation that runs past the end of its window.
    task, window, _ = good[0]
    late = [(task, window, h.wend[window] - h.dur[task] + 1), *good[1:]]
    assert any("leaves its visibility window" in v for v in static_violations(p, late))

    # A window that belongs to a different task.
    other = next(w for w in range(p.n_windows) if h.wtask[w] != task)
    assert any("another task's window" in v for v in static_violations(p, [(task, other, 0)]))

    # The same task twice.
    assert any("scheduled twice" in v for v in static_violations(p, [good[0], good[0]]))

    # More observations in one orbit than the satellite's power budget covers.
    by_orbit: dict[tuple[int, int], list[int]] = {}
    for w in range(p.n_windows):
        by_orbit.setdefault((h.wsat[w], h.worbit[w]), []).append(w)
    full = next(ws for ws in by_orbit.values() if len({h.wtask[w] for w in ws}) >= 4)
    seen, greedy = set(), []
    for w in full:
        if h.wtask[w] not in seen:
            seen.add(h.wtask[w])
            greedy.append((h.wtask[w], w, h.wstart[w]))
    assert any("power" in v for v in static_violations(p, greedy[:4]))


def test_faults_against_what_happened_are_caught():
    world, pool = planned(5)
    p, h = world.problem, world.problem.hot
    before = world.plan.assignments()
    event, data = outage_event(world, 200)
    sat = event.satellites[0]
    repair(world, apply(world, event))
    after = world.plan.assignments()
    assert History(p, pool).step(data, before, after) == []

    # An observation left inside the outage.
    inside = next(
        (t, w, s) for t, w, s in before if h.wsat[w] == sat and s >= 200 and s + h.dur[t] <= 350
    )
    found = History(p, pool).step(data, before, [*after, inside])
    assert any("during its outage" in v for v in found)

    # An observation that had already started, moved afterwards.
    task = next(t for t, w, s in before if s < 200 and h.wsat[w] != sat and (t, w, s) in after)
    moved = [(t, w, s + 1 if t == task else s) for t, w, s in after]
    found = History(p, pool).step(data, before, moved)
    assert any("already started was changed" in v for v in found)
    dropped = [a for a in after if a[0] != task]
    found = History(p, pool).step(data, before, dropped)
    assert any("already started was changed" in v for v in found)

    # An urgent task nobody has asked for yet.
    hidden = pool[0]
    w = h.ptr[hidden]
    found = History(p, pool).step(data, before, [*after, (hidden, w, max(h.wstart[w], 200))])
    assert any("before it was requested" in v for v in found)


def test_urgent_timing_and_value_are_checked():
    world, pool = planned(7)
    p, h = world.problem, world.problem.hot
    before = world.plan.assignments()
    task = next(t for t in pool if h.wstart[h.ptr[t]] < 300)
    window = h.ptr[task]
    data = {"type": "urgent", "time": 300, "tasks": [task]}

    # Observed in a pass that began before the request arrived.
    history = History(p, pool)
    found = history.step(data, before, [*before, (task, window, h.wstart[window])])
    assert any("observed before it was requested" in v or "in the past" in v for v in found)

    # Its value falls with the delay: half is gone by the end of the horizon.
    history = History(p, pool)
    history.step(data, before, before)
    priority = float(p.task_priority[task])
    at = history.objective([(task, window, 450)])
    assert at == pytest.approx(priority * (1 - 0.5 * (450 - 300) / (p.horizon - 300)))
