"""Full re-solve: optimise every observation that has not started yet.

A time-indexed integer programme over candidate placements (task, window,
start), solved with HiGHS. This is the "plan it all again" baseline, built to
be as strong as that idea allows:

- conflicts on a satellite are written as clique constraints, one per moment
  at which a candidate could start, which is far tighter (and far smaller)
  than one constraint per conflicting pair, the formulation EOS-Bench's MIP
  uses;
- the incumbent plan is passed as a starting solution;
- start times are sampled every `start_step` seconds inside each window, plus
  the window's ends and the task's current start, so the incumbent is always
  representable. The grid is the one approximation: a finer step can only
  raise the optimum.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import highspy
import numpy as np

from kepler.construct import greedy_insert
from kepler.dynamic import World


@dataclass
class MIPConfig:
    time_limit_s: float = 60.0
    start_step: int = 5
    rel_gap: float = 1e-4
    threads: int = 1


@dataclass
class MIPResult:
    status: str
    objective: float  # of the plan left in the world
    bound: float  # proven upper bound on the gridded problem
    candidates: int
    rows: int
    build_s: float
    solve_s: float


def resolve(world: World, pending: list[int], config: MIPConfig | None = None) -> MIPResult:
    cfg = config or MIPConfig()
    plan, now = world.plan, world.now
    p, h = world.problem, world.problem.hot
    started = time.perf_counter()

    greedy_insert(plan, pending, not_before=now)  # a complete incumbent to start from
    movable = plan.tasks_after(now)
    incumbent = {t: (plan.window[t], plan.start[t]) for t in movable}
    for t in movable:
        plan.remove(t)  # what is left is frozen: the fixed part of the problem
    frozen_value = plan.value
    open_tasks = [t for t, known in enumerate(world.known) if known and not plan.scheduled(t)]

    # ---- candidates --------------------------------------------------------
    c_task, c_win, c_start, c_gain = [], [], [], []
    for t in open_tasks:
        d = h.dur[t]
        for w in range(h.ptr[t], h.ptr[t + 1]):
            last = h.wend[w] - d
            first = plan.snap(w, max(h.wstart[w], now))
            if first > last:
                continue
            if h.agile[h.wsat[w]]:
                step = max(cfg.start_step, p.step) // p.step * p.step
                starts = set(range(first, last + 1, step))
                starts.add(first + (last - first) // p.step * p.step)
                if incumbent.get(t, (None,))[0] == w:
                    starts.add(incumbent[t][1])
            else:
                starts = {first}
            for s in sorted(starts):
                if plan.fits(t, w, s):  # against frozen observations and outages
                    c_task.append(t)
                    c_win.append(w)
                    c_start.append(s)
                    c_gain.append(plan.gain(t, s))
    n = len(c_task)
    if n == 0:
        return MIPResult("empty", plan.value, plan.value, 0, 0, time.perf_counter() - started, 0.0)

    # ---- rows --------------------------------------------------------------
    rows: list[list[int]] = []
    coefs: list[list[float] | None] = []
    upper: list[float] = []

    by_task: dict[int, list[int]] = {}
    for c, t in enumerate(c_task):
        by_task.setdefault(t, []).append(c)
    for members in by_task.values():
        rows.append(members)
        coefs.append(None)
        upper.append(1.0)

    by_sat: dict[int, list[int]] = {}
    by_orbit: dict[tuple[int, int], list[int]] = {}
    for c, w in enumerate(c_win):
        by_sat.setdefault(h.wsat[w], []).append(c)
        by_orbit.setdefault((h.wsat[w], h.worbit[w]), []).append(c)

    for sat, members in by_sat.items():
        tau = h.tau[sat]
        members.sort(key=lambda c: c_start[c])
        end = {c: c_start[c] + h.dur[c_task[c]] + tau for c in members}
        active: list[int] = []
        i = 0
        while i < len(members):
            theta = c_start[members[i]]
            active = [c for c in active if end[c] > theta + 1e-9]
            while i < len(members) and c_start[members[i]] == theta:
                active.append(members[i])
                i += 1
            # The clique at theta is maximal only if a member expires before
            # the next start; otherwise the next clique contains it.
            nxt = c_start[members[i]] if i < len(members) else math.inf
            if len(active) > 1 and any(end[c] <= nxt + 1e-9 for c in active):
                rows.append(active[:])
                coefs.append(None)
                upper.append(1.0)

    for (sat, _), members in by_orbit.items():
        key = (sat, h.worbit[c_win[members[0]]])
        power_cap, data_cap = plan.caps(*key)
        for cap, used, cost in (
            (power_cap, plan.orbit_power.get(key, 0.0), h.wpower),
            (data_cap, plan.orbit_data.get(key, 0.0), h.wdata),
        ):
            if cap <= 0:
                continue
            weights = [cost[c_win[c]] for c in members]
            # Only tasks, not candidates, can add up: one candidate per task at most.
            per_task: dict[int, float] = {}
            for c, wgt in zip(members, weights):
                per_task[c_task[c]] = max(per_task.get(c_task[c], 0.0), wgt)
            if sum(per_task.values()) <= cap - used + 1e-9:
                continue
            rows.append(members)
            coefs.append(weights)
            upper.append(cap - used + 1e-9)

    # ---- solve -------------------------------------------------------------
    lp = highspy.HighsLp()
    lp.num_col_, lp.num_row_ = n, len(rows)
    lp.sense_ = highspy.ObjSense.kMaximize
    lp.col_cost_ = np.asarray(c_gain, dtype=float)
    lp.col_lower_ = np.zeros(n)
    lp.col_upper_ = np.ones(n)
    lp.row_lower_ = np.full(len(rows), -highspy.kHighsInf)
    lp.row_upper_ = np.asarray(upper, dtype=float)
    lp.integrality_ = [highspy.HighsVarType.kInteger] * n
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_ = np.concatenate(([0], np.cumsum([len(r) for r in rows]))).astype(np.int32)
    lp.a_matrix_.index_ = np.fromiter((c for r in rows for c in r), dtype=np.int32)
    lp.a_matrix_.value_ = np.fromiter(
        (v for r, k in zip(rows, coefs) for v in (k if k is not None else [1.0] * len(r))),
        dtype=float,
    )

    solver = highspy.Highs()
    solver.setOptionValue("output_flag", False)
    solver.setOptionValue("threads", cfg.threads)
    solver.setOptionValue("mip_rel_gap", cfg.rel_gap)
    solver.passModel(lp)

    where = {(c_task[c], c_win[c], c_start[c]): c for c in range(n)}
    x0 = np.zeros(n)
    for t, (w, s) in incumbent.items():
        x0[where[(t, w, s)]] = 1.0
    start_solution = highspy.HighsSolution()
    start_solution.col_value = x0
    solver.setSolution(start_solution)

    build_s = time.perf_counter() - started
    solver.setOptionValue("time_limit", max(1.0, cfg.time_limit_s - build_s))
    solver.run()
    solve_s = time.perf_counter() - started - build_s

    info = solver.getInfo()
    values = np.asarray(solver.getSolution().col_value)
    chosen = np.flatnonzero(values > 0.5) if len(values) == n else np.flatnonzero(x0 > 0.5)
    if sum(c_gain[c] for c in chosen) < sum(c_gain[c] for c in np.flatnonzero(x0 > 0.5)) - 1e-6:
        chosen = np.flatnonzero(x0 > 0.5)  # the solver returned nothing better than the incumbent
    for c in sorted(chosen, key=lambda c: c_start[c]):
        plan.add(c_task[c], c_win[c], c_start[c])

    return MIPResult(
        status=solver.modelStatusToString(solver.getModelStatus()),
        objective=plan.value,
        bound=frozen_value + float(info.mip_dual_bound),
        candidates=n,
        rows=len(rows),
        build_s=build_s,
        solve_s=solve_s,
    )
