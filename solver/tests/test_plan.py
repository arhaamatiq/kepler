import random

import pytest
from conftest import synthetic_problem

from kepler.plan import Plan


def fill_randomly(plan: Plan, rng: random.Random, attempts: int = 400) -> None:
    p = plan.problem
    for _ in range(attempts):
        w = rng.randrange(p.n_windows)
        t = int(p.win_task[w])
        if plan.scheduled(t):
            continue
        start = plan.first_fit(t, w)
        if start is not None:
            plan.add(t, w, start)


@pytest.mark.parametrize("seed", range(25))
@pytest.mark.parametrize("agile", [True, False])
def test_first_fit_is_the_earliest_feasible_start(seed, agile):
    p = synthetic_problem(seed, agile=agile)
    rng = random.Random(seed)
    plan = Plan(p)
    plan.outages[0].append((100, 180))
    fill_randomly(plan, rng, attempts=60)
    for w in range(p.n_windows):
        t = int(p.win_task[w])
        if plan.scheduled(t):
            continue
        not_before = rng.choice([0, 0, int(p.win_start[w]) + 3])
        brute = [s for s in range(max(0, not_before), p.horizon) if plan.fits(t, w, s)]
        assert plan.first_fit(t, w, not_before) == (brute[0] if brute else None)


@pytest.mark.parametrize("seed", range(10))
def test_rollback_restores_the_plan(seed):
    p = synthetic_problem(seed)
    rng = random.Random(seed)
    plan = Plan(p)
    fill_randomly(plan, rng, attempts=40)
    before = (
        plan.assignments(),
        plan.value,
        plan.count,
        dict(plan.orbit_power),
        [x[:] for x in plan.starts],
    )

    mark = plan.checkpoint()
    for t, _, _ in rng.sample(before[0], k=len(before[0]) // 2):
        plan.remove(t)
    fill_randomly(plan, rng, attempts=80)
    plan.rollback(mark)
    plan.commit()

    assert plan.assignments() == before[0]
    assert plan.value == pytest.approx(before[1])
    assert plan.count == before[2]
    assert [x[:] for x in plan.starts] == before[4]
    for key, power in before[3].items():
        assert plan.orbit_power[key] == pytest.approx(power)


@pytest.mark.parametrize("seed", range(10))
def test_neighbours_are_exactly_the_tasks_that_block_a_span(seed):
    p = synthetic_problem(seed)
    rng = random.Random(seed)
    plan = Plan(p)
    fill_randomly(plan, rng)
    h = p.hot
    for _ in range(50):
        sat = rng.randrange(p.n_sats)
        lo = rng.randint(0, 560)
        hi = lo + rng.randint(1, 40)
        tau = h.tau[sat]
        expect = [
            t
            for t, w, s in plan.assignments()
            if h.wsat[w] == sat and s - tau < hi and s + h.dur[t] + tau > lo
        ]
        assert sorted(plan.neighbours(sat, lo, hi)) == sorted(expect)
