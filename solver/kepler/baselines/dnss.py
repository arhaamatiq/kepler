"""Localised stochastic repair in the style of D-NSS.

D-NSS (Zilberstein and Chien, "Large-Scale Continual Scheduling and Execution
for Dynamic Distributed Satellite Constellation Observation Allocation",
AAMAS 2026) repairs a constellation schedule after requests change: obsolete
assignments are dropped, each satellite greedily re-inserts tasks in random
order, and then for a fixed number of rounds satellites stochastically take up
unserved requests, displacing the scheduled task closest in start time when a
request does not fit.

This is that idea transplanted, not a reimplementation. The original is
distributed and message-passing, partitions requests with a geometric
decomposition, and assumes equal priorities, fixed start times and mandatory
downlinks. Here one process plays every satellite in turn, a request's
neighbourhood is simply the satellites with a window for it, start times are
flexible, and because priorities differ a displacement is allowed only when
the incoming task is worth at least as much as the one it displaces. The best
plan seen is returned. Round count and the give-up probability are the paper's.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from kepler.dynamic import World


@dataclass
class DNSSConfig:
    max_iters: int = 20
    give_up: float = 0.7  # chance a satellite drops a request it failed to place
    seed: int = 0


def dnss(world: World, pending: list[int], config: DNSSConfig | None = None) -> None:
    cfg = config or DNSSConfig()
    plan, now = world.plan, world.now
    h = world.problem.hot
    rng = random.Random(cfg.seed)
    del pending  # every unserved request is treated alike, as in the paper

    def usable(task: int) -> list[int]:
        return [w for w in range(h.ptr[task], h.ptr[task + 1]) if h.wend[w] - h.dur[task] >= now]

    def place(task: int, windows: list[int]) -> bool:
        for w in windows:
            start = plan.first_fit(task, w, now)
            if start is not None:
                plan.add(task, w, start)
                return True
        return False

    # Repair: random order, first slot that satisfies the constraints.
    waiting = world.unscheduled()
    rng.shuffle(waiting)
    for task in waiting:
        windows = usable(task)
        rng.shuffle(windows)
        place(task, windows)

    best = plan.copy()
    holder: dict[int, int] = {}  # request -> satellite still trying to serve it
    for _ in range(cfg.max_iters):
        waiting = world.unscheduled()
        if not waiting:
            break
        rng.shuffle(waiting)
        for task in waiting:
            if task in holder and rng.random() < cfg.give_up:
                del holder[task]
            windows = usable(task)
            if not windows:
                continue
            rng.shuffle(windows)
            windows.sort(key=lambda w: h.wsat[w] != holder.get(task))  # the holder tries first
            if place(task, windows):
                holder.pop(task, None)
                continue
            # No room anywhere: one satellite displaces its observation nearest in time.
            w = windows[0]
            sat = h.wsat[w]
            movable = [t for t in plan.tasks[sat] if plan.start[t] >= now]
            if not movable:
                continue
            nearest = min(movable, key=lambda t: abs(plan.start[t] - h.wstart[w]))
            if plan.gain(nearest, plan.start[nearest]) > plan.prio(task):
                continue
            mark = plan.checkpoint()
            plan.remove(nearest)
            start = plan.first_fit(task, w, now)
            if start is None:
                plan.rollback(mark)
            else:
                plan.add(task, w, start)
                holder[nearest] = sat
            plan.commit()
        if plan.value > best.value + 1e-9:
            best = plan.copy()
    world.plan = best
