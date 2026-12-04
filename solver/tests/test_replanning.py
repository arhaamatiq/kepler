"""Invariants every replanner must keep, checked on random small worlds."""

import random

import pytest
from conftest import synthetic_problem

from kepler import eosbench
from kepler.baselines.alns import ALNSConfig, alns
from kepler.baselines.greedy import greedy_repair
from kepler.construct import greedy_insert
from kepler.dynamic import Outage, UrgentRequest, World, apply, violations
from kepler.plan import Plan
from kepler.repair import repair


def make_world(seed: int, agile: bool = True) -> tuple[World, list[int]]:
    problem = synthetic_problem(seed, n_sats=4, n_tasks=60, agile=agile)
    rng = random.Random(seed)
    pool = rng.sample(range(problem.n_tasks), 6)
    known = [t not in pool for t in range(problem.n_tasks)]
    world = World(problem, Plan(problem), 0, known)
    greedy_insert(world.plan, world.unscheduled())
    return world, pool


def disruption(world: World, pool: list[int], seed: int):
    rng = random.Random(seed)
    t = rng.randrange(60, 360)
    if seed % 2:
        return UrgentRequest(t, tuple(rng.sample(pool, 3)))
    sats = tuple(rng.sample(range(world.problem.n_sats), rng.choice([1, 2])))
    return Outage(t, sats, rng.choice([t + 120, world.problem.horizon]))


REPLANNERS = {
    "greedy": lambda w, pending: greedy_repair(w, pending),
    "repair": lambda w, pending: repair(w, pending),
    "alns": lambda w, pending: alns(w, pending, ALNSConfig(max_iterations=60, seed=1)),
}


@pytest.mark.parametrize("name", REPLANNERS)
@pytest.mark.parametrize("agile", [True, False])
@pytest.mark.parametrize("seed", range(20))
def test_replanned_world_is_valid(name, agile, seed):
    world, pool = make_world(seed, agile)
    pending = apply(world, disruption(world, pool, seed))
    before = world.plan.copy()

    REPLANNERS[name](world, pending)

    assert violations(world, before) == []
    assert eosbench.upstream_violations(world.problem, world.plan.assignments()) == []
    assert world.plan.value == pytest.approx(
        sum(world.plan.gain(t, s) for t, _, s in world.plan.assignments())
    )


@pytest.mark.parametrize("seed", range(20))
def test_repair_never_does_worse_than_greedy(seed):
    world, pool = make_world(seed)
    pending = apply(world, disruption(world, pool, seed))
    greedy_world = world.copy()

    greedy_repair(greedy_world, pending)
    repair(world, pending)

    assert world.plan.value >= greedy_world.plan.value - 1e-9


@pytest.mark.parametrize("seed", range(10))
def test_outage_removes_exactly_the_overlapping_observations(seed):
    world, pool = make_world(seed)
    event = Outage(100, (0,), 260)
    h = world.problem.hot
    expected = {
        t for t, w, s in world.plan.assignments() if h.wsat[w] == 0 and s < 260 and s + h.dur[t] > 100
    }
    assert set(apply(world, event)) == expected
    assert all(not world.plan.scheduled(t) for t in expected)


def test_urgent_tasks_are_invisible_until_revealed():
    world, pool = make_world(3)
    assert all(not world.plan.scheduled(t) for t in pool)
    apply(world, UrgentRequest(200, (pool[0],)))
    repair(world, [pool[0]])
    if world.plan.scheduled(pool[0]):
        assert world.plan.start[pool[0]] >= 200
    assert all(not world.plan.scheduled(t) for t in pool[1:])
