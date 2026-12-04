"""Adaptive large neighbourhood search on the indexed Plan.

Operators, adaptive weights and acceptance follow EOS-Bench's ALNS
(algorithms/alns.py): random, worst and related removal; greedy, regret-2 and
randomised-greedy insertion; simulated-annealing acceptance on the normalised
objective; segment-wise weight updates with rewards 5/2/1/0.

Two things differ, both in the baseline's favour. Feasibility checks use
Plan's per-satellite index and rejected candidates are undone from a journal,
so an iteration is orders of magnitude cheaper than upstream's. And every
removed task is offered for reinsertion: upstream removes up to 32 tasks but
shortlists at most 16 of them once 16 others are waiting, so on a loaded
instance nearly every candidate is worse than the incumbent and the search
never improves on its starting plan.

Used two ways: from an empty world to build the initial plan, and warm-started
from the current plan after a disruption.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field

from kepler.construct import greedy_insert
from kepler.dynamic import World

DESTROY = ("random", "worst", "related")
REPAIR = ("greedy", "regret2", "randomised_greedy")


@dataclass
class ALNSConfig:
    max_iterations: int | None = 200
    time_limit_s: float | None = None
    removal_min: float = 0.05
    removal_max: float = 0.20
    # neighbourhood and temperature are the best of a grid on development
    # disruptions (results/dev/alns_tuning.json); upstream's are 32 and 0.02
    neighbourhood: int = 16  # cap on tasks removed per iteration
    waiting_quota: int = 16  # waiting tasks offered alongside the removed ones
    segment: int = 20
    reaction: float = 0.2
    temperature: float = 0.0005
    cooling: float = 0.99
    seed: int = 0
    stop_at: float | None = None  # stop as soon as the objective reaches this


@dataclass
class ALNSResult:
    iterations: int = 0
    improvements: int = 0
    trace: list[tuple[float, float]] = field(default_factory=list)  # (seconds, best objective)


def alns(
    world: World, pending: list[int] | None = None, config: ALNSConfig | None = None
) -> ALNSResult:
    """Improve world.plan in place. `pending` tasks are tried first; they exist so
    the warm start can begin, as upstream's does, from a greedy completion."""
    cfg = config or ALNSConfig()
    plan, now = world.plan, world.now
    h = world.problem.hot
    rng = random.Random(cfg.seed)
    started = time.perf_counter()
    deadline = math.inf if cfg.time_limit_s is None else started + cfg.time_limit_s
    limit = cfg.max_iterations if cfg.max_iterations is not None else 1 << 60
    scale = sum(h.prio[t] for t, k in enumerate(world.known) if k) or 1.0
    result = ALNSResult()

    # Where each observation sits on entry. A removed task goes back there when
    # that is as good as any other option, so a warm start does not reshuffle
    # the plan for no gain.
    home = {t: (plan.window[t], plan.start[t]) for t in plan.tasks_after(now)}
    greedy_insert(plan, pending or world.unscheduled(), not_before=now)
    best_value = plan.value
    best = plan.copy()
    result.trace.append((time.perf_counter() - started, best_value))

    weights = [[1.0] * len(DESTROY), [1.0] * len(REPAIR)]
    scores = [[0.0] * 3, [0.0] * 3]
    counts = [[0] * 3, [0] * 3]
    temperature = cfg.temperature

    while result.iterations < limit and time.perf_counter() < deadline:
        if cfg.stop_at is not None and best_value >= cfg.stop_at - 1e-9:
            break
        movable = plan.tasks_after(now)
        waiting = world.unscheduled()
        if not movable and not waiting:
            break
        di = rng.choices(range(3), weights[0])[0]
        ri = rng.choices(range(3), weights[1])[0]

        before = plan.value
        mark = plan.checkpoint()
        removed = _remove(world, movable, DESTROY[di], cfg, rng)
        # Waiting tasks compete with the removed ones for the freed capacity;
        # without them a full plan could only ever restore itself.
        rng.shuffle(waiting)
        _insert(world, removed + waiting[: cfg.waiting_quota], REPAIR[ri], rng, home)

        delta = (plan.value - before) / scale
        reward = 0.0
        if delta >= 0 or rng.random() < math.exp(delta / max(temperature, 1e-12)):
            reward = 2.0 if delta > 1e-12 else 1.0
            if plan.value > best_value + 1e-9:
                best_value, best = plan.value, plan.copy()
                result.improvements += 1
                result.trace.append((time.perf_counter() - started, best_value))
                reward = 5.0
        else:
            plan.rollback(mark)
        plan.commit()

        for group, index in enumerate((di, ri)):
            scores[group][index] += reward
            counts[group][index] += 1
        result.iterations += 1
        if result.iterations % cfg.segment == 0:
            for group in range(2):
                for i in range(3):
                    if counts[group][i]:
                        mean = scores[group][i] / counts[group][i]
                        weights[group][i] = max(
                            0.05, (1 - cfg.reaction) * weights[group][i] + cfg.reaction * mean
                        )
                    scores[group][i], counts[group][i] = 0.0, 0
        temperature *= cfg.cooling

    world.plan = best
    return result


def _remove(
    world: World, movable: list[int], how: str, cfg: ALNSConfig, rng: random.Random
) -> list[int]:
    plan, h = world.plan, world.problem.hot
    if not movable:
        return []
    share = rng.uniform(cfg.removal_min, cfg.removal_max)
    count = min(max(1, math.ceil(len(movable) * share)), len(movable), cfg.neighbourhood)
    if how == "random":
        chosen = rng.sample(movable, count)
    elif how == "worst":
        # With a profit objective the marginal loss of dropping an observation
        # is its own value, so "worst" is simply the least valuable.
        chosen = sorted(movable, key=lambda t: (plan.gain(t, plan.start[t]), rng.random()))[:count]
    else:
        anchor = rng.choice(movable)
        sat, at = h.wsat[plan.window[anchor]], plan.start[anchor]
        horizon = world.problem.horizon

        def distance(t: int) -> float:
            return (h.wsat[plan.window[t]] != sat) + abs(plan.start[t] - at) / horizon

        chosen = sorted(movable, key=lambda t: (distance(t), rng.random()))[:count]
    for t in chosen:
        plan.remove(t)
    rng.shuffle(chosen)
    return chosen


def _options(world: World, task: int, home: dict) -> list[tuple[float, int, int, int]]:
    """(gain, away, start, window) per window: the earliest feasible start, or
    the task's original start where that is still free (away = 0)."""
    plan, h = world.plan, world.problem.hot
    was = home.get(task)
    out = []
    for w in range(h.ptr[task], h.ptr[task + 1]):
        if was is not None and was[0] == w and plan.fits(task, w, was[1]):
            out.append((plan.gain(task, was[1]), 0, was[1], w))
            continue
        start = plan.first_fit(task, w, world.now)
        if start is not None:
            out.append((plan.gain(task, start), 1, start, w))
    return out


def _preferred(options: list[tuple[float, int, int, int]]) -> tuple[float, int, int, int]:
    """Highest gain; then the original slot; then the earliest start."""
    return min(options, key=lambda o: (-o[0], o[1], o[2]))


def _insert(world: World, tasks: list[int], how: str, rng: random.Random, home: dict) -> None:
    plan, h = world.plan, world.problem.hot
    tasks = [t for t in tasks if not plan.scheduled(t)]
    if how != "regret2":
        # Priorities are fixed up front, so one pass in order is enough.
        noise = {t: rng.uniform(0.5, 1.5) if how == "randomised_greedy" else 1.0 for t in tasks}
        for task in sorted(tasks, key=lambda t: (-h.prio[t] * noise[t], rng.random())):
            options = _options(world, task, home)
            if not options:
                continue
            if how == "randomised_greedy":
                best = max(o[0] for o in options)
                _, _, start, window = rng.choice([o for o in options if o[0] >= best - 1e-9])
            else:
                _, _, start, window = _preferred(options)
            plan.add(task, window, start)
        return

    # Regret-2: the task that loses most by waiting goes first. Declining to
    # insert is the zero-gain alternative, so a task with a single option has
    # regret equal to its whole gain.
    pending = {t: _options(world, t, home) for t in tasks}
    while pending:
        choice = None
        for task, options in pending.items():
            if not options:
                continue
            gains = sorted((o[0] for o in options), reverse=True)
            key = (gains[0] - (gains[1] if len(gains) > 1 else 0.0), gains[0], rng.random())
            if choice is None or key > choice[0]:
                choice = (key, task)
        if choice is None:
            return
        task = choice[1]
        _, _, start, window = _preferred(pending.pop(task))
        plan.add(task, window, start)
        sat = h.wsat[window]
        for other, options in pending.items():
            if any(h.wsat[o[3]] == sat for o in options):  # only these can have changed
                pending[other] = _options(world, other, home)
