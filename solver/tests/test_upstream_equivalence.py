"""The fast feasibility rules must give the same verdicts as EOS-Bench's own."""

import random

import pytest
from conftest import as_non_agile

from kepler import eosbench
from kepler.plan import Plan


def _window_lookup(problem):
    h = problem.hot
    return {
        (problem.task_ids[h.wtask[w]], problem.sat_ids[h.wsat[w]], h.wstart[w], h.wend[w]): w
        for w in range(problem.n_windows)
    }


def _compare(problem, upstream_problem, trials, seed):
    """Offer the same random placements to both models and compare every verdict."""
    up = eosbench.upstream()
    from algorithms.candidate_pool import enumerate_task_candidates

    model = up.cm.ConstraintModel(upstream_problem)
    schedule = up.cm.Schedule()
    plan = Plan(problem)
    lookup = _window_lookup(problem)
    task_index = {tid: i for i, tid in enumerate(problem.task_ids)}
    epoch = upstream_problem.start_time
    by_id = {w.window_id: w for t in upstream_problem.tasks.values() for w in t.windows}

    rng = random.Random(seed)
    pool = []
    for i, task in enumerate(upstream_problem.tasks.values()):
        pool += enumerate_task_candidates(upstream_problem, task, max_candidates=24, seed=seed + i)
    accepted = rejected = 0
    for a in rng.choices(pool, k=trials):
        tw = by_id[a.sat_window_id]
        key = (
            a.task_id,
            a.satellite_id,
            (tw.start_time - epoch).total_seconds(),
            (tw.end_time - epoch).total_seconds(),
        )
        task, window = task_index[a.task_id], lookup[key]
        start = int((a.sat_start_time - epoch).total_seconds())

        theirs = model.is_feasible_assignment(a, schedule)
        ours = plan.fits(task, window, start)
        assert ours == theirs, (
            f"{a.task_id} on {a.satellite_id} at {start}: ours={ours} theirs={theirs}"
        )
        if theirs:
            schedule.assignments.append(a)
            plan.add(task, window, start)
            accepted += 1
        else:
            rejected += 1
    return plan, accepted, rejected


def test_agile_verdicts_match_with_real_attitude_data(bundled_problem, bundled_upstream):
    plan, accepted, rejected = _compare(bundled_problem, bundled_upstream, trials=6000, seed=1)
    assert accepted > 200 and rejected > 3000
    assert eosbench.upstream_violations(bundled_problem, plan.assignments()) == []


def test_non_agile_verdicts_match(bundled_problem, bundled_upstream):
    import copy

    theirs = copy.copy(bundled_upstream)
    theirs.satellites = {k: copy.copy(v) for k, v in bundled_upstream.satellites.items()}
    for sat in theirs.satellites.values():
        sat.maneuverability_type = "non_agile"
    _, accepted, rejected = _compare(as_non_agile(bundled_problem), theirs, trials=4000, seed=2)
    assert accepted > 200 and rejected > 1000


def test_converted_problem_matches_upstream_loader(bundled_problem, bundled_upstream):
    assert bundled_problem.n_tasks == len(bundled_upstream.tasks)
    assert bundled_problem.n_sats == len(bundled_upstream.satellites)
    assert bundled_problem.n_windows == sum(len(t.windows) for t in bundled_upstream.tasks.values())
    assert (
        bundled_problem.horizon
        == (bundled_upstream.end_time - bundled_upstream.start_time).total_seconds()
    )


def test_upstream_replay_flags_a_broken_plan(bundled_problem):
    p, h = bundled_problem, bundled_problem.hot
    # Two observations on one satellite closer together than the slew gap.
    by_sat = {}
    for w in range(p.n_windows):
        by_sat.setdefault(h.wsat[w], []).append(w)
    for windows in by_sat.values():
        for a in windows:
            for b in windows:
                if h.wtask[a] != h.wtask[b] and abs(h.wstart[a] - h.wstart[b]) < 5:
                    bad = [(h.wtask[a], a, h.wstart[a]), (h.wtask[b], b, h.wstart[b])]
                    assert len(eosbench.upstream_violations(p, bad)) == 1
                    return
    pytest.skip("no overlapping window pair in scenario")
