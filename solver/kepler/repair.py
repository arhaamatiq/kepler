"""Localised plan repair.

After a disruption, only the tasks that lost their slot (or have just been
revealed) need attention. The repair works outwards from them and stops as
soon as nothing more can be gained:

  level 0  place each task directly in its earliest free slot;
  level 1  for a task that is still out, or an urgent task that missed an
           earlier pass, evict up to `max_evictions` blocking observations,
           take the slot, and re-place the evicted ones elsewhere;
  level 2+ an evicted task that found no free slot gets the same treatment,
           up to `max_depth` links from the original disruption.

Every accepted move strictly raises the objective, so the search terminates,
and a task is moved only when that is the price of a net gain, which is what
keeps the rest of the plan stable.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field

from kepler.construct import best_slot, greedy_insert
from kepler.dynamic import World
from kepler.plan import Plan

_EPS = 1e-9


@dataclass
class RepairConfig:
    max_evictions: int = 2  # observations displaced to admit one task
    max_depth: int = 3  # links in a chain of displacements
    max_starts: int = 6  # start times tried per window
    orbit_swaps: int = 2  # candidates tried when the orbit budget is the blocker
    backfill: bool = True  # offer vacated slots to tasks that were already waiting
    time_limit_s: float | None = None


@dataclass
class RepairStats:
    placed: int = 0  # pending tasks that ended up scheduled
    moved: int = 0  # previously scheduled tasks that changed slot
    dropped: list[int] = field(default_factory=list)  # tasks that lost their slot for good
    depth: int = 0  # deepest level that produced an accepted move
    attempts: int = 0
    # evicted task -> the task that took its slot; this is what lets every
    # change to the plan be explained afterwards
    displaced_by: dict[int, int] = field(default_factory=dict)


@dataclass
class _Move:
    key: tuple
    window: int
    start: int
    evict: tuple[int, ...]


def repair(world: World, pending: list[int], config: RepairConfig | None = None) -> RepairStats:
    cfg = config or RepairConfig()
    plan, now = world.plan, world.now
    h = world.problem.hot
    deadline = math.inf if cfg.time_limit_s is None else time.perf_counter() + cfg.time_limit_s
    stats = RepairStats()
    origin = {t: (plan.window[t], plan.start[t]) for t in plan.tasks_after(now)}

    greedy_insert(plan, pending, not_before=now)

    queue = deque((t, 1) for t in sorted(pending, key=lambda t: -h.prio[t]) if _short(plan, t, now))
    visited: set[int] = set()
    vacated: list[tuple[int, int, int]] = []
    while queue and time.perf_counter() < deadline:
        task, depth = queue.popleft()
        if task in visited:
            continue
        visited.add(task)
        move = _best_move(world, task, cfg, stats)
        if move is None:
            continue
        stats.depth = max(stats.depth, depth)
        for evicted in move.evict:
            stats.displaced_by[evicted] = task
        for evicted in _apply(world, task, move, vacated):
            if depth < cfg.max_depth:
                queue.append((evicted, depth + 1))

    if cfg.backfill and vacated:
        _backfill(world, vacated)

    plan.commit()
    stats.placed = sum(plan.scheduled(t) for t in pending)
    for task, where in origin.items():
        if not plan.scheduled(task):
            stats.dropped.append(task)
        elif (plan.window[task], plan.start[task]) != where:
            stats.moved += 1
    return stats


def _short(plan: Plan, task: int, now: int) -> bool:
    """Whether `task` is worth less than it could be: unplaced, or an urgent
    task sitting later than the first window it could physically use."""
    if not plan.scheduled(task):
        return True
    if task not in plan.arrival:
        return False
    h = plan.problem.hot
    first = next(
        (
            w
            for w in range(h.ptr[task], h.ptr[task + 1])
            if h.wend[w] - h.dur[task] >= now and _in_service(plan, w)
        ),
        None,
    )
    return first is not None and plan.window[task] != first


def _in_service(plan: Plan, window: int) -> bool:
    h = plan.problem.hot
    return window not in plan.clouded and all(
        not (h.wstart[window] < b and h.wend[window] > a) for a, b in plan.outages[h.wsat[window]]
    )


def _candidate_starts(plan: Plan, window: int, d: int, now: int, limit: int) -> list[int]:
    """Start times worth trying: the ends of the usable range, and positions
    flush against each neighbouring observation, where the fewest get in the way."""
    h = plan.problem.hot
    sat = h.wsat[window]
    first = plan.snap(window, max(h.wstart[window], now))
    last = h.wend[window] - d
    if first > last:
        return []
    if not h.agile[sat]:
        return [first]
    tau, step = h.tau[sat], plan.problem.step
    out = {first, first + (last - first) // step * step}
    for n in plan.neighbours(sat, h.wstart[window], h.wend[window]):
        after = plan.snap(window, math.ceil(plan.start[n] + h.dur[n] + tau - _EPS))
        before = math.floor(plan.start[n] - tau - d + _EPS)
        before = first + (before - first) // step * step
        for t in (after, before):
            if first <= t <= last:
                out.add(t)
    return sorted(out)[:limit]


def _best_move(world: World, task: int, cfg: RepairConfig, stats: RepairStats) -> _Move | None:
    """Best way to seat `task` by evicting blockers, or None if nothing gains."""
    plan, now = world.plan, world.now
    h = world.problem.hot
    d = h.dur[task]
    outer = plan.checkpoint()
    base = plan.value
    if plan.scheduled(task):
        plan.remove(task)  # an urgent task looking for an earlier pass

    best: _Move | None = None
    for w in range(h.ptr[task], h.ptr[task + 1]):
        if h.wend[w] - d < now:
            continue
        sat = h.wsat[w]
        for s in _candidate_starts(plan, w, d, now, cfg.max_starts):
            blockers = plan.neighbours(sat, s, s + d)
            if len(blockers) > cfg.max_evictions or any(plan.start[b] < now for b in blockers):
                continue
            for evict in _eviction_sets(world, w, blockers, cfg):
                stats.attempts += 1
                mark = plan.checkpoint()
                for b in evict:
                    plan.remove(b)
                if plan.fits(task, w, s):
                    plan.add(task, w, s)
                    for b in sorted(evict, key=lambda b: -h.prio[b]):
                        slot = best_slot(plan, b, now)
                        if slot is not None:
                            plan.add(b, slot[0], slot[1])
                    key = (round(plan.value - base, 9), -len(evict), -s)
                    if key[0] > _EPS and (best is None or key > best.key):
                        best = _Move(key, w, s, tuple(evict))
                plan.rollback(mark)
    plan.rollback(outer)
    return best


def _eviction_sets(
    world: World, window: int, blockers: list[int], cfg: RepairConfig
) -> list[list[int]]:
    """The blockers alone if that frees the orbit budget; otherwise the blockers
    plus one of the cheapest other observations charged to the same orbit."""
    plan, h = world.plan, world.problem.hot
    sat = h.wsat[window]
    key = (sat, h.worbit[window])
    same_orbit = [b for b in blockers if h.worbit[plan.window[b]] == h.worbit[window]]
    power = plan.orbit_power.get(key, 0.0) - sum(h.wpower[plan.window[b]] for b in same_orbit)
    data = plan.orbit_data.get(key, 0.0) - sum(h.wdata[plan.window[b]] for b in same_orbit)
    power_cap, data_cap = plan.caps(*key)
    power_ok = power_cap <= 0 or power + h.wpower[window] - power_cap <= _EPS
    data_ok = data_cap <= 0 or data + h.wdata[window] - data_cap <= _EPS
    if power_ok and data_ok:
        return [blockers]
    if len(blockers) >= cfg.max_evictions:
        return []
    members = [
        t for t in plan.orbit_members(window) if t not in blockers and plan.start[t] >= world.now
    ]
    members.sort(key=lambda t: plan.gain(t, plan.start[t]))
    return [[*blockers, m] for m in members[: cfg.orbit_swaps]]


def _apply(world: World, task: int, move: _Move, vacated: list[tuple[int, int, int]]) -> list[int]:
    """Carry out a move found by _best_move; returns evicted tasks left without a slot."""
    plan, now, h = world.plan, world.now, world.problem.hot
    if plan.scheduled(task):
        vacated.append(_span(plan, task))
        plan.remove(task)
    for b in move.evict:
        vacated.append(_span(plan, b))
        plan.remove(b)
    plan.add(task, move.window, move.start)
    homeless = []
    for b in sorted(move.evict, key=lambda b: -h.prio[b]):
        slot = best_slot(plan, b, now)
        if slot is None:
            homeless.append(b)
        else:
            plan.add(b, slot[0], slot[1])
    return homeless


def _span(plan: Plan, task: int) -> tuple[int, int, int]:
    h = plan.problem.hot
    return (h.wsat[plan.window[task]], plan.start[task], plan.start[task] + h.dur[task])


def _backfill(world: World, vacated: list[tuple[int, int, int]]) -> None:
    """Offer slots that moves left empty to waiting tasks with a window there."""
    from bisect import bisect_left, bisect_right

    plan, h = world.plan, world.problem.hot
    longest = 600  # windows are minutes long; look this far back for ones still open
    candidates: set[int] = set()
    for sat, lo, hi in vacated:
        starts, windows = h.sat_windows[sat]
        for i in range(bisect_left(starts, lo - longest), bisect_right(starts, hi)):
            w = windows[i]
            task = h.wtask[w]
            if h.wend[w] > lo and world.known[task] and not plan.scheduled(task):
                candidates.add(task)
    greedy_insert(plan, candidates, not_before=world.now)
