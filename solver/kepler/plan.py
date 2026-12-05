"""Mutable schedule with per-satellite timelines kept in start order.

Feasibility of a placement depends only on its two neighbours on the same
satellite, the satellite's outages and the resource totals of one orbit, so
every check is a binary search plus a few comparisons. The rules mirror
EOS-Bench's ConstraintModel.is_feasible_assignment for scenarios without
ground stations; tests/test_upstream_equivalence.py checks the two agree.
"""

from __future__ import annotations

import math
from bisect import bisect_right

from kepler.problem import Problem

_EPS = 1e-9

# An urgent task observed the moment it arrives earns its full priority; the
# value then falls linearly, losing this fraction by the end of the horizon.
URGENT_DECAY = 0.5


class Plan:
    def __init__(self, problem: Problem) -> None:
        self.problem = problem
        self._h = problem.hot
        n_sats = problem.n_sats
        self.starts: list[list[int]] = [[] for _ in range(n_sats)]
        self.ends: list[list[int]] = [[] for _ in range(n_sats)]
        self.tasks: list[list[int]] = [[] for _ in range(n_sats)]
        self.outages: list[list[tuple[int, int]]] = [[] for _ in range(n_sats)]
        self.arrival: dict[int, int] = {}  # urgent task -> time it was revealed
        self.clouded: set[int] = set()  # windows known to be under cloud
        self.derated: dict[int, tuple[int, float]] = {}  # satellite -> (first orbit, budget factor)
        self.priority: dict[int, float] = {}  # operator overrides of task priority
        self.window: list[int] = [-1] * problem.n_tasks
        self.start: list[int] = [-1] * problem.n_tasks
        self.orbit_power: dict[tuple[int, int], float] = {}
        self.orbit_data: dict[tuple[int, int], float] = {}
        self.value = 0.0
        self.count = 0
        self._journal: list[tuple[int, int, int]] | None = None

    # ---- queries ---------------------------------------------------------

    def scheduled(self, task: int) -> bool:
        return self.window[task] >= 0

    def gain(self, task: int, start: int) -> float:
        """Objective contribution of observing `task` at `start`."""
        priority = self.priority.get(task, self._h.prio[task])
        arrived = self.arrival.get(task)
        if arrived is None:
            return priority
        left = self.problem.horizon - arrived
        return priority * (1.0 - URGENT_DECAY * (start - arrived) / left) if left > 0 else priority

    def prio(self, task: int) -> float:
        return self.priority.get(task, self._h.prio[task])

    def set_priority(self, task: int, priority: float) -> None:
        """Override a task's priority, keeping the plan's value in step."""
        held = self.gain(task, self.start[task]) if self.scheduled(task) else 0.0
        self.priority[task] = priority
        if self.scheduled(task):
            self.value += self.gain(task, self.start[task]) - held

    def orbit_members(self, window: int) -> list[int]:
        """Tasks drawing on the same satellite-orbit resource budget as `window`."""
        h = self._h
        orbit = h.worbit[window]
        return [t for t in self.tasks[h.wsat[window]] if h.worbit[self.window[t]] == orbit]

    def caps(self, sat: int, orbit: int) -> tuple[float, float]:
        """Power and data budget of one orbit; 0 means unlimited."""
        h = self._h
        power, data = h.max_power[sat], h.max_data[sat]
        derated = self.derated.get(sat)
        if derated is not None and orbit >= derated[0]:
            return power * derated[1], data * derated[1]
        return power, data

    def tasks_after(self, t: int) -> list[int]:
        """Scheduled tasks whose observation starts at or after `t`."""
        return [task for task, w in enumerate(self.window) if w >= 0 and self.start[task] >= t]

    def assignments(self) -> list[tuple[int, int, int]]:
        """(task, window, start) for every scheduled task, in task order."""
        return [(t, w, self.start[t]) for t, w in enumerate(self.window) if w >= 0]

    def fits(self, task: int, window: int, start: int) -> bool:
        """Whether `task` can be placed at `start` inside `window` right now."""
        h = self._h
        if self.window[task] >= 0 or h.wtask[window] != task or window in self.clouded:
            return False
        d = h.dur[task]
        if not h.wstart[window] <= start <= h.wend[window] - d or start != self.snap(window, start):
            return False
        sat = h.wsat[window]
        return self._orbit_ok(window, sat) and self._bump(sat, start, d) is None

    def first_fit(self, task: int, window: int, not_before: int = 0) -> int | None:
        """Earliest feasible start in `window` at or after `not_before`."""
        h = self._h
        sat = h.wsat[window]
        d = h.dur[task]
        last = h.wend[window] - d
        if last < h.wstart[window] or window in self.clouded or not self._orbit_ok(window, sat):
            return None
        if not h.agile[sat]:
            t = self.snap(window, h.wstart[window])
            return t if t >= not_before and self._bump(sat, t, d) is None else None
        t = self.snap(window, max(h.wstart[window], not_before))
        while t <= last:
            bump = self._bump(sat, t, d)
            if bump is None:
                return t
            t = self.snap(window, bump)
        return None

    def blacked_out(self, window: int, d: int, not_before: int = 0) -> bool:
        """Whether an outage covers every start of a `d`-second observation
        that `window` still allows at or after `not_before`."""
        h = self._h
        outages = self.outages[h.wsat[window]]
        if outages:
            soonest = max(h.wstart[window], not_before) + d
            last = h.wend[window] - d
            for a, b in outages:
                if a < soonest and b > last:
                    return True
        return False

    def neighbours(self, sat: int, lo: int, hi: int) -> list[int]:
        """Tasks on `sat` whose observation, padded by the slew gap, meets [lo, hi]."""
        tau = self._h.tau[sat]
        starts, ends, tasks = self.starts[sat], self.ends[sat], self.tasks[sat]
        i = bisect_right(starts, lo)
        if i > 0 and ends[i - 1] + tau > lo:
            i -= 1
        out = []
        while i < len(starts) and starts[i] - tau < hi:
            out.append(tasks[i])
            i += 1
        return out

    # ---- mutation --------------------------------------------------------

    def add(self, task: int, window: int, start: int) -> None:
        h = self._h
        sat = h.wsat[window]
        i = bisect_right(self.starts[sat], start)
        self.starts[sat].insert(i, start)
        self.ends[sat].insert(i, start + h.dur[task])
        self.tasks[sat].insert(i, task)
        self.window[task] = window
        self.start[task] = start
        key = (sat, h.worbit[window])
        self.orbit_power[key] = self.orbit_power.get(key, 0.0) + h.wpower[window]
        self.orbit_data[key] = self.orbit_data.get(key, 0.0) + h.wdata[window]
        self.value += self.gain(task, start)
        self.count += 1
        if self._journal is not None:
            self._journal.append((task, -1, 0))

    def remove(self, task: int) -> tuple[int, int]:
        h = self._h
        window, start = self.window[task], self.start[task]
        sat = h.wsat[window]
        i = bisect_right(self.starts[sat], start) - 1
        del self.starts[sat][i], self.ends[sat][i], self.tasks[sat][i]
        self.window[task] = -1
        self.start[task] = -1
        key = (sat, h.worbit[window])
        self.orbit_power[key] -= h.wpower[window]
        self.orbit_data[key] -= h.wdata[window]
        self.value -= self.gain(task, start)
        self.count -= 1
        if self._journal is not None:
            self._journal.append((task, window, start))
        return window, start

    def checkpoint(self) -> int:
        """Start (or continue) recording changes; returns a mark for rollback."""
        if self._journal is None:
            self._journal = []
        return len(self._journal)

    def rollback(self, mark: int) -> None:
        """Undo every change made since `mark`."""
        journal, self._journal = self._journal, None
        while len(journal) > mark:
            task, window, start = journal.pop()
            if window < 0:
                self.remove(task)
            else:
                self.add(task, window, start)
        self._journal = journal

    def commit(self) -> None:
        self._journal = None

    def copy(self) -> Plan:
        other = Plan.__new__(Plan)
        other.problem, other._h = self.problem, self._h
        other.starts = [x[:] for x in self.starts]
        other.ends = [x[:] for x in self.ends]
        other.tasks = [x[:] for x in self.tasks]
        other.outages = [x[:] for x in self.outages]
        other.arrival = dict(self.arrival)
        other.clouded, other.derated = set(self.clouded), dict(self.derated)
        other.priority = dict(self.priority)
        other.window, other.start = self.window[:], self.start[:]
        other.orbit_power, other.orbit_data = dict(self.orbit_power), dict(self.orbit_data)
        other.value, other.count = self.value, self.count
        other._journal = None
        return other

    # ---- internals -------------------------------------------------------

    def snap(self, window: int, t: int) -> int:
        """Smallest allowed start >= t. Agile satellites may start on any step
        from the window start; non-agile ones only at the centred position."""
        h = self._h
        ws, step = h.wstart[window], self.problem.step
        if h.agile[h.wsat[window]]:
            return ws + -(-(t - ws) // step) * step
        slack = h.wend[window] - ws - h.dur[h.wtask[window]]
        k = max(0, min(math.floor((slack + _EPS) / step), round(slack / 2.0 / step)))
        centred = ws + k * step
        return centred if t <= centred else h.wend[window] + 1

    def _bump(self, sat: int, t: int, d: int) -> int | None:
        """None if [t, t+d] is clear on `sat`, else the earliest time worth retrying."""
        tau = self._h.tau[sat]
        starts, ends = self.starts[sat], self.ends[sat]
        i = bisect_right(starts, t)
        if i > 0 and ends[i - 1] + tau > t + _EPS:
            return math.ceil(ends[i - 1] + tau - _EPS)
        if i < len(starts) and t + d + tau > starts[i] + _EPS:
            return math.ceil(ends[i] + tau - _EPS)
        for a, b in self.outages[sat]:
            if t < b and t + d > a:
                return b
        return None

    def _orbit_ok(self, window: int, sat: int) -> bool:
        h = self._h
        key = (sat, h.worbit[window])
        power, data = self.caps(*key)
        if power > 0 and self.orbit_power.get(key, 0.0) + h.wpower[window] - power > _EPS:
            return False
        return not (data > 0 and self.orbit_data.get(key, 0.0) + h.wdata[window] - data > _EPS)
