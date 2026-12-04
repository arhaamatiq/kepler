from collections import Counter

import numpy as np
from conftest import synthetic_problem

from kepler import scenarios
from kepler.construct import greedy_insert
from kepler.plan import Plan


def test_scarce_variant_repeats_requests_and_cuts_the_orbit_budget():
    base = synthetic_problem(3)
    p = scenarios.scarce(base, requests_per_site=3, orbit_power_w=50.0)

    assert p.n_tasks == 3 * base.n_tasks
    assert len(set(p.task_ids)) == p.n_tasks
    assert (np.diff(p.win_task) >= 0).all()
    for copy in range(3):
        for task in range(base.n_tasks):
            a, b = base.task_ptr[task], base.task_ptr[task + 1]
            c, d = (
                p.task_ptr[copy * base.n_tasks + task],
                p.task_ptr[copy * base.n_tasks + task + 1],
            )
            assert (p.win_task[c:d] == copy * base.n_tasks + task).all()
            for name in ("win_sat", "win_start", "win_end", "win_orbit"):
                assert (getattr(p, name)[c:d] == getattr(base, name)[a:b]).all()

    # 50 W buys one observation, so no satellite observes twice in an orbit.
    plan, h = Plan(p), p.hot
    greedy_insert(plan, range(p.n_tasks))
    per_orbit = Counter((h.wsat[w], h.worbit[w]) for _, w, _ in plan.assignments())
    assert plan.count > 0 and max(per_orbit.values()) == 1
