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

On a full plan most windows cannot win: taking one means evicting an
observation that has nowhere else to go, at a known cost. Those are bounded
and passed over (_Bounds), which changes how long the search takes and not
what it finds; RepairConfig.exhaustive keeps the plain search to check that.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

import numpy as np

from kepler.construct import best_slot
from kepler.dynamic import World
from kepler.plan import Plan

_EPS = 1e-9
_NONE, _SOME, _ALL = 0, 1, 2
_WIDE = 24  # windows a task needs before the open-orbit mask beats walking them


@dataclass
class RepairConfig:
    max_evictions: int = 2  # observations displaced to admit one task
    max_depth: int = 3  # links in a chain of displacements
    max_starts: int = 6  # start times tried per window
    orbit_swaps: int = 2  # candidates tried when the orbit budget is the blocker
    backfill: bool = True  # offer vacated slots to tasks that were already waiting
    exhaustive: bool = False  # try every window; the pruned search must reach the same plan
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


class _Bounds:
    """What a window can yield at best, kept current across accepted moves.

    A window whose orbit budget is spent can only be taken by evicting one of
    that orbit's observations. If none of them has anywhere else to go, the
    cheapest of them is the least the move can cost, and a window that cannot
    beat the best move so far is passed over without trying a single start.
    """

    def __init__(self, world: World, exhaustive: bool = False) -> None:
        self.plan, self.h, self.now = world.plan, world.problem.hot, world.now
        self.exhaustive = exhaustive
        self._live: dict[int, list[int]] = {}
        self._home: dict[tuple[int, int], list[int]] = {}
        self.stuck: dict[int, bool] = {}
        # satellite -> tasks last seen with a free slot on it
        self.witness: dict[int, set[int]] = {}
        # orbit key -> how many of its windows the budget still admits
        self.full: dict[int, int] = {}
        # orbit key -> least value lost and most regained by taking one of its windows
        self.cost: dict[int, tuple[float, float, float, float]] = {}
        self._freed: list[tuple[int, int, int]] = []
        # orbit key -> it may still take an observation; built on first use
        self._open: np.ndarray | None = None
        self._alive: np.ndarray | None = None
        self._stale: set[int] = set()
        self._walked = 0  # windows gone through to no effect before the mask exists
        self._peak: list[float] | None = None  # largest orbit totals seen, power and data
        self._near: dict[tuple[int, int], list[int]] = {}

    def live(self, task: int) -> list[int]:
        """Windows of `task` that are neither over nor wholly under an outage."""
        found = self._live.get(task)
        if found is None:
            h = self.h
            lo, hi = h.ptr[task], h.ptr[task + 1]
            if self._alive is None:
                found = self._usable(task, range(lo, hi))
            else:  # whole orbits are already known to be out of reach
                near = np.flatnonzero(self._alive[h.wkey_a[lo:hi]]) + lo
                found = self._usable(task, near.tolist())
            self._live[task] = found
        return found

    def _usable(self, task: int, windows: Iterable[int]) -> list[int]:
        plan, h, now = self.plan, self.h, self.now
        d, wstart, wend, wsat, outages = h.dur[task], h.wstart, h.wend, h.wsat, plan.outages
        found = []
        for w in windows:
            last = wend[w] - d
            if last < now:
                continue
            down = outages[wsat[w]]
            if down:
                soonest = max(wstart[w], now) + d
                if any(a < soonest and b > last for a, b in down):
                    continue
            found.append(w)
        return found

    def refresh(self) -> None:
        """Bring the open-orbit mask up to date with the plan. Only to be
        called when no trial move is in place."""
        if self._open is None or not self._stale:
            return
        h, mask, alive = self.h, self._open, self._alive
        for k in self._stale:
            mask[k] = alive[k] and not self.spent(k, h.ksat[k])
        self._stale.clear()

    def _build(self) -> None:
        plan, h, now = self.plan, self.h, self.now
        alive = h.kmax_a - h.min_dur >= now
        for sat, outages in enumerate(plan.outages):
            if outages:
                for k in h.sat_keys[sat]:
                    first = max(h.kmin[k], now)
                    if any(a <= first and b >= h.kmax[k] for a, b in outages):
                        alive[k] = False
        mask = alive.copy()
        key_of, max_power, kmin_power = h.key_of, h.max_power, h.kmin_power
        if plan.derated or any(c > 0 for c in h.max_data):
            for pair in plan.orbit_power:
                k = key_of[pair]
                if mask[k] and self.spent(k, pair[0]):
                    mask[k] = False
        else:
            for pair, used in plan.orbit_power.items():
                cap = max_power[pair[0]]
                if cap > 0:
                    k = key_of[pair]
                    if used + kmin_power[k] - cap > _EPS:
                        mask[k] = False
        self._open, self._alive = mask, alive
        self._stale.clear()

    def candidates(self, task: int, fruitless: bool = False) -> Iterable[int]:
        """Windows of `task` worth offering it as the plan stands, in start order.

        The mask of open orbits is built only once walking every window has
        cost more than building it would, and consulted only for tasks with
        enough windows to repay the lookup. `fruitless` says the caller expects
        the walk to find nothing. Not to be called with a trial move in place.
        """
        h = self.h
        lo, hi = h.ptr[task], h.ptr[task + 1]
        if hi - lo < _WIDE or self.exhaustive:
            return range(lo, hi)
        if self._open is None:
            if fruitless:
                self._walked += hi - lo
            if self._walked < len(h.kmin):
                return range(lo, hi)
            self._build()
        return self._candidates(task)

    def _candidates(self, task: int) -> list[int]:
        """Windows of `task` in orbits that may still take an observation."""
        h = self.h
        lo = h.ptr[task]
        return (np.flatnonzero(self._open[h.wkey_a[lo : h.ptr[task + 1]]]) + lo).tolist()

    def loose(self) -> bool:
        """Whether every orbit has budget to spare for any window, in which
        case no bound can bite and none is worth working out."""
        plan, h = self.plan, self.h
        if plan.derated:
            return False
        if self._peak is None:
            self._peak = [
                max(plan.orbit_power.values(), default=0.0),
                max(plan.orbit_data.values(), default=0.0),
            ]
        power, data = self._peak
        return power - h.power_floor <= _EPS and data - h.data_floor <= _EPS

    def spent(self, key: int, sat: int) -> bool:
        """Whether the orbit's budget rules out every one of its windows."""
        return self.room(key, sat) == _NONE

    def room(self, key: int, sat: int) -> int:
        """Whether the orbit's budget admits none, some or all of its windows."""
        plan, h = self.plan, self.h
        pair = h.kpair[key]
        if plan.derated:
            power, data = plan.caps(*pair)
        else:
            power, data = h.max_power[sat], h.max_data[sat]
        used = plan.orbit_power.get(pair, 0.0) - power if power > 0 else -math.inf
        held = plan.orbit_data.get(pair, 0.0) - data if data > 0 else -math.inf
        if used + h.kmax_power[key] <= _EPS and held + h.kmax_data[key] <= _EPS:
            found = _ALL
        elif used + h.kmin_power[key] > _EPS or held + h.kmin_data[key] > _EPS:
            found = _NONE
        else:
            found = _SOME
        self.full[key] = found
        return found

    def price(self, key: int, sat: int) -> tuple[float, float, float, float]:
        """What taking a window of this spent orbit must cost, and what the
        evicted could gain back: for interior windows, then for the others.

        Next to an orbit boundary a neighbour from the adjoining orbit may be
        evicted too, which can open that orbit to a task evicted from this
        one. The cost stands there only if no member has a window in it.
        """
        plan, wkey, now = self.plan, self.h.wkey, self.now
        on_sat = plan.tasks[sat]
        members = [t for t in on_sat if plan.start[t] >= now and wkey[plan.window[t]] == key]
        if not members:
            found = (math.inf, 0.0, math.inf, 0.0)
        else:
            gains = [plan.gain(t, plan.start[t]) for t in members]
            slack = around = 0.0
            if plan.arrival:
                urgent = plan.arrival
                slack = sum(plan.prio(t) - g for t, g in zip(members, gains) if t in urgent)
                around = sum(
                    plan.prio(t) - plan.gain(t, plan.start[t])
                    for t in on_sat
                    if t in urgent and plan.start[t] >= now
                )
            lost = min(gains) if all(self._stuck(t) for t in members) else 0.0
            edge = lost if lost and all(self._confined(t, key, sat) for t in members) else 0.0
            found = (lost, max(slack, 0.0), edge, max(around, 0.0))
        self.cost[key] = found
        return found

    def _confined(self, task: int, key: int, sat: int) -> bool:
        """Whether every window `task` still has on `sat` is in orbit `key`."""
        wkey = self.h.wkey
        return all(wkey[w] == key for w in self._on(task, sat))

    def _on(self, task: int, sat: int) -> list[int]:
        found = self._near.get((task, sat))
        if found is None:
            h = self.h
            wsat = h.wsat
            there = [w for w in range(h.ptr[task], h.ptr[task + 1]) if wsat[w] == sat]
            found = self._near[(task, sat)] = self._usable(task, there)
        return found

    def _stuck(self, task: int) -> bool:
        """Whether `task` has no slot outside the orbit it is in. Windows on
        its own satellite count as open whenever their budget has room."""
        found = self.stuck.get(task)
        if found is not None:
            return found
        self.refresh()
        plan, h, now = self.plan, self.h, self.now
        own = h.wkey[plan.window[task]]
        home = h.wsat[plan.window[task]]
        wkey, wsat, wend, d, outages = h.wkey, h.wsat, h.wend, h.dur[task], plan.outages
        found = True
        for w in self.candidates(task, fruitless=True):
            if wkey[w] == own or wend[w] - d < now:
                continue
            sat = wsat[w]
            if (outages[sat] and plan.blacked_out(w, d, now)) or not plan._orbit_ok(w, sat):
                continue
            if sat == home or plan.first_fit(task, w, now) is not None:
                self.witness.setdefault(sat, set()).add(task)
                found = False
                break
        self.stuck[task] = found
        return found

    def reseat(self, task: int, window: int) -> tuple[int, int] | None:
        """best_slot for a task just evicted to make room in `window`.

        A stuck task evicted from an interior window has nowhere to go but the
        orbit it came from, so only its windows there are tried. For any other
        the open-orbit mask, taken before the move, names every orbit off this
        satellite that could have room; this satellite's windows are all tried.
        """
        h = self.h
        if self.exhaustive:
            return best_slot(self.plan, task, self.now)
        if self.stuck and h.interior[window] and self.stuck.get(task):
            key = h.wkey[window]
            home = self._home.get((task, key))
            if home is None:
                wkey = h.wkey
                home = self._home[(task, key)] = [w for w in self.live(task) if wkey[w] == key]
            return best_slot(self.plan, task, self.now, home)
        if self._open is None or h.ptr[task + 1] - h.ptr[task] < _WIDE:
            return best_slot(self.plan, task, self.now)
        near = self._on(task, h.wsat[window])
        return best_slot(self.plan, task, self.now, sorted({*self._candidates(task), *near}))

    def _forget(self, task: int) -> None:
        if self.stuck.pop(task, None) is not None and self.plan.window[task] >= 0:
            self.cost.pop(self.h.wkey[self.plan.window[task]], None)

    def _touched(self, task: int, window: int) -> None:
        h = self.h
        key = h.wkey[window]
        self.stuck.pop(task, None)
        self.full.pop(key, None)
        self._stale.add(key)
        if self.plan.arrival:  # a price counts urgent tasks anywhere on the satellite
            for k in h.sat_keys[h.wsat[window]]:
                self.cost.pop(k, None)
        else:
            self.cost.pop(key, None)

    def vacated(self, task: int, window: int, start: int) -> None:
        """`task` has just left (window, start)."""
        self._touched(task, window)
        self._freed.append((window, start, start + self.h.dur[task]))

    def occupied(self, task: int, window: int) -> None:
        """`task` has just been placed in `window`."""
        self._touched(task, window)
        if self._peak is not None:
            pair, peak = self.h.kpair[self.h.wkey[window]], self._peak
            peak[0] = max(peak[0], self.plan.orbit_power[pair])
            peak[1] = max(peak[1], self.plan.orbit_data[pair])
        for t in self.witness.pop(self.h.wsat[window], ()):
            self._forget(t)

    def settle(self) -> None:
        """Forget what was concluded about tasks that may have gained a slot."""
        h = self.h
        if not self.stuck:
            self._freed.clear()
            return
        for window, lo, hi in self._freed:
            sat, key = h.wsat[window], h.wkey[window]
            pad = math.ceil(h.tau[sat]) + 1
            for k in h.sat_keys[sat]:
                if k != key and (h.kmax[k] <= lo - pad or h.kmin[k] >= hi + pad):
                    continue
                if self.spent(k, sat):
                    continue  # still no room for anything in this orbit
                for t in h.key_tasks[k]:
                    self._forget(t)
        self._freed.clear()


def _beaten(bound: float, earliest: int, best: _Move | None) -> bool:
    """Whether no move worth at most `bound`, evicting at least one task and
    starting no earlier than `earliest`, could replace `best`."""
    whole = bound.is_integer()
    if bound <= 0 if whole else bound < -1e-6:
        return True
    if best is None:
        return False
    if bound < best.key[0] - 1e-6:
        return True
    return whole and bound == best.key[0] and (-1, -earliest) <= best.key[1:]


def repair(world: World, pending: list[int], config: RepairConfig | None = None) -> RepairStats:
    cfg = config or RepairConfig()
    plan, now = world.plan, world.now
    deadline = math.inf if cfg.time_limit_s is None else time.perf_counter() + cfg.time_limit_s
    stats = RepairStats()
    origin = {t: (plan.window[t], plan.start[t]) for t in plan.tasks_after(now)}

    bounds = _Bounds(world, cfg.exhaustive)
    _insert(world, pending, bounds)

    queue = deque(
        (t, 1) for t in sorted(pending, key=lambda t: -plan.prio(t)) if _short(plan, t, now)
    )
    visited: set[int] = set()
    vacated: list[tuple[int, int, int]] = []
    while queue and time.perf_counter() < deadline:
        task, depth = queue.popleft()
        if task in visited:
            continue
        visited.add(task)
        move = _best_move(world, task, cfg, stats, bounds)
        if move is None:
            continue
        stats.depth = max(stats.depth, depth)
        for evicted in move.evict:
            stats.displaced_by[evicted] = task
        for evicted in _apply(world, task, move, vacated, bounds):
            if depth < cfg.max_depth:
                queue.append((evicted, depth + 1))

    if cfg.backfill and vacated:
        _backfill(world, vacated, bounds)

    plan.commit()
    stats.placed = sum(plan.scheduled(t) for t in pending)
    for task, where in origin.items():
        if not plan.scheduled(task):
            stats.dropped.append(task)
        elif (plan.window[task], plan.start[task]) != where:
            stats.moved += 1
    return stats


def _insert(world: World, tasks: Iterable[int], bounds: _Bounds) -> None:
    """greedy_insert, offering each task only the windows worth trying."""
    plan, now, h = world.plan, world.now, world.problem.hot
    failed = False
    for task in sorted(tasks, key=lambda t: (-plan.prio(t), h.ptr[t + 1] - h.ptr[t], t)):
        if plan.scheduled(task):
            continue
        # after one task has found nothing the plan is taken to be full
        slot = best_slot(plan, task, now, bounds.candidates(task, fruitless=failed))
        if slot is not None:
            plan.add(task, slot[0], slot[1])
        else:
            failed = True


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


def _best_move(
    world: World, task: int, cfg: RepairConfig, stats: RepairStats, bounds: _Bounds
) -> _Move | None:
    """Best way to seat `task` by evicting blockers, or None if nothing gains."""
    plan, now = world.plan, world.now
    h = world.problem.hot
    d = h.dur[task]
    outer = plan.checkpoint()
    base = plan.value
    held, was = 0.0, None
    if plan.scheduled(task):
        was = plan.window[task]
        held = plan.gain(task, plan.start[task])
        bounds.vacated(task, was, plan.start[task])
        plan.remove(task)  # an urgent task looking for an earlier pass
        bounds.settle()
    bounds.refresh()
    # a bound needs value that never rises with a later start, and a full orbit
    bounded = not cfg.exhaustive and plan.prio(task) >= 0 and not bounds.loose()
    flat = None if task in plan.arrival else plan.prio(task) - held
    interior, wkey, wsat, wstart = h.interior, h.wkey, h.wsat, h.wstart
    full, cost = bounds.full, bounds.cost

    best: _Move | None = None
    floor = -1e-6  # no bound below this can displace `best`
    if cfg.exhaustive:
        wend = h.wend
        windows = [w for w in range(h.ptr[task], h.ptr[task + 1]) if wend[w] - d >= now]
    else:
        windows = bounds.live(task)
    for w in windows:
        sat = wsat[w]
        if bounded:
            k = wkey[w]
            room = full.get(k)
            if room is None:
                room = bounds.room(k, sat)
            if room == _NONE or (room == _SOME and not plan._orbit_ok(w, sat)):
                price = cost.get(k) or bounds.price(k, sat)
                lost, slack = price[:2] if interior[w] else price[2:]
                if lost == math.inf:
                    continue  # nothing in this orbit can still be moved
                earliest = max(wstart[w], now)
                bound = (plan.gain(task, earliest) - held if flat is None else flat) - lost + slack
                # the first two tests of _beaten, spared the call
                if bound < floor or _beaten(bound, earliest, best):
                    continue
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
                    for b in sorted(evict, key=lambda b: -plan.prio(b)):
                        slot = bounds.reseat(b, w)
                        if slot is not None:
                            plan.add(b, slot[0], slot[1])
                    key = (round(plan.value - base, 9), -len(evict), -s)
                    if key[0] > _EPS and (best is None or key > best.key):
                        best = _Move(key, w, s, tuple(evict))
                        floor = key[0] - 1e-6
                plan.rollback(mark)
    plan.rollback(outer)
    if was is not None:
        bounds.occupied(task, was)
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


def _apply(
    world: World, task: int, move: _Move, vacated: list[tuple[int, int, int]], bounds: _Bounds
) -> list[int]:
    """Carry out a move found by _best_move; returns evicted tasks left without a slot."""
    plan = world.plan
    if plan.scheduled(task):
        vacated.append(_span(plan, task))
        bounds.vacated(task, plan.window[task], plan.start[task])
        plan.remove(task)
    for b in move.evict:
        vacated.append(_span(plan, b))
        bounds.vacated(b, plan.window[b], plan.start[b])
        plan.remove(b)
    plan.add(task, move.window, move.start)
    bounds.occupied(task, move.window)
    bounds.refresh()
    homeless = []
    for b in sorted(move.evict, key=lambda b: -plan.prio(b)):
        slot = bounds.reseat(b, move.window)
        if slot is None:
            homeless.append(b)
        else:
            plan.add(b, slot[0], slot[1])
            bounds.occupied(b, slot[0])
    bounds.settle()
    return homeless


def _span(plan: Plan, task: int) -> tuple[int, int, int]:
    h = plan.problem.hot
    return (h.wsat[plan.window[task]], plan.start[task], plan.start[task] + h.dur[task])


def _backfill(world: World, vacated: list[tuple[int, int, int]], bounds: _Bounds) -> None:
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
    bounds.refresh()
    _insert(world, candidates, bounds)
