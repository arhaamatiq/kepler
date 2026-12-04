"""Disruptions revealed over the planning horizon.

A World is everything a replanner may look at when a disruption arrives: the
current plan, the clock, and which tasks have been revealed so far. Applying
an event updates the world and returns the tasks that now need a slot.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field

from kepler.plan import Plan
from kepler.problem import Problem


@dataclass(frozen=True)
class Outage:
    """Satellites unavailable during [time, until)."""

    time: int
    satellites: tuple[int, ...]
    until: int


@dataclass(frozen=True)
class UrgentRequest:
    """Tasks from the urgent pool revealed at `time`."""

    time: int
    tasks: tuple[int, ...]


@dataclass(frozen=True)
class CloudReveal:
    """Windows now known to be under cloud; observing through them yields nothing."""

    time: int
    windows: tuple[int, ...]


@dataclass(frozen=True)
class Degradation:
    """A satellite's per-orbit power and storage budgets are scaled by `factor`
    from the orbit it is in at `time` onwards."""

    time: int
    satellite: int
    factor: float


@dataclass(frozen=True)
class PriorityChange:
    """An operator sets a task's priority."""

    time: int
    task: int
    priority: float


Event = Outage | UrgentRequest | CloudReveal | Degradation | PriorityChange


@dataclass
class World:
    problem: Problem
    plan: Plan
    now: int = 0
    known: list[bool] = field(default_factory=list)  # task visible to planning

    def frozen(self, task: int) -> bool:
        """Observations that have started can no longer be changed."""
        return self.plan.scheduled(task) and self.plan.start[task] < self.now

    def unscheduled(self) -> list[int]:
        return [t for t, k in enumerate(self.known) if k and not self.plan.scheduled(t)]

    def copy(self) -> World:
        return World(self.problem, self.plan.copy(), self.now, self.known[:])


def apply(world: World, event: Event) -> list[int]:
    """Advance the world to the event and return the tasks left needing a slot."""
    plan, h = world.plan, world.problem.hot
    world.now = event.time
    if isinstance(event, UrgentRequest):
        for task in event.tasks:
            world.known[task] = True
            plan.arrival[task] = event.time
        return list(event.tasks)

    if isinstance(event, CloudReveal):
        plan.clouded.update(event.windows)
        lost = [t for t in plan.tasks_after(event.time) if plan.window[t] in plan.clouded]
        for task in lost:
            plan.remove(task)
        return lost

    if isinstance(event, Degradation):
        return _derate(world, event)

    if isinstance(event, PriorityChange):
        return _reprioritise(world, event)

    lost = []
    for sat in event.satellites:
        plan.outages[sat].append((event.time, event.until))
        for task in list(plan.tasks[sat]):
            start = plan.start[task]
            if start < event.until and start + h.dur[task] > event.time:
                plan.remove(task)
                lost.append(task)
    return lost


def current_orbit(world: World, sat: int, time: int) -> int:
    """Orbit number `sat` is in at `time`, read off its visibility windows."""
    starts, windows = world.problem.hot.sat_windows[sat]
    if not windows:
        return 0
    i = max(0, bisect_right(starts, time) - 1)
    return world.problem.hot.worbit[windows[i]]


def _derate(world: World, event: Degradation) -> list[int]:
    """Shrink a satellite's orbit budgets and shed what no longer fits.

    Observations already under way stand. Among the rest of an over-budget
    orbit the least valuable go first; they are returned for replanning.
    """
    plan, h = world.plan, world.problem.hot
    sat = event.satellite
    plan.derated[sat] = (current_orbit(world, sat, event.time), event.factor)
    by_orbit: dict[int, list[int]] = {}
    for task in plan.tasks[sat]:
        by_orbit.setdefault(h.worbit[plan.window[task]], []).append(task)
    lost = []
    for orbit, members in by_orbit.items():
        power_cap, data_cap = plan.caps(sat, orbit)
        movable = sorted(
            (t for t in members if plan.start[t] >= event.time),
            key=lambda t: -plan.gain(t, plan.start[t]),
        )
        while movable and (
            (power_cap > 0 and plan.orbit_power[(sat, orbit)] - power_cap > 1e-9)
            or (data_cap > 0 and plan.orbit_data[(sat, orbit)] - data_cap > 1e-9)
        ):
            task = movable.pop()
            plan.remove(task)
            lost.append(task)
    return lost


def _reprioritise(world: World, event: PriorityChange) -> list[int]:
    """Record a new priority and return the tasks whose best placement it may change.

    A waiting task that now counts for more deserves another attempt. A
    scheduled one that now counts for less has become cheaper to displace, so
    the tasks still waiting for room in its orbit are offered the chance.
    """
    plan, h = world.plan, world.problem.hot
    task = event.task
    was = plan.prio(task)
    plan.set_priority(task, event.priority)
    if not plan.scheduled(task):
        return [task] if event.priority > was else []
    if event.priority >= was or plan.start[task] < event.time:
        return []
    sat, orbit = h.wsat[plan.window[task]], h.worbit[plan.window[task]]
    return [
        t
        for t in world.unscheduled()
        if any(
            h.wsat[w] == sat and h.worbit[w] == orbit and h.wend[w] - h.dur[t] >= event.time
            for w in range(h.ptr[t], h.ptr[t + 1])
        )
    ]


def violations(world: World, before: Plan | None = None) -> list[str]:
    """Check the dynamic rules EOS-Bench's static model knows nothing about.

    `before` is the plan as it stood when the disruption arrived; frozen
    observations must be identical in both.
    """
    plan, p, h = world.plan, world.problem, world.problem.hot
    out = []
    for task, window, start in plan.assignments():
        name = p.task_ids[task]
        if not world.known[task]:
            out.append(f"{name}: scheduled before it was revealed")
        if task in plan.arrival and start < plan.arrival[task]:
            out.append(f"{name}: observed before it arrived")
        for a, b in plan.outages[h.wsat[window]]:
            if start < b and start + h.dur[task] > a:
                out.append(f"{name}: observed during an outage")
        if window in plan.clouded and start >= world.now:
            out.append(f"{name}: scheduled into a window known to be clouded")
    for sat, (first_orbit, _) in plan.derated.items():
        usage: dict[int, list[int]] = {}
        for task in plan.tasks[sat]:
            usage.setdefault(h.worbit[plan.window[task]], []).append(task)
        for orbit, members in usage.items():
            if orbit < first_orbit or all(plan.start[t] < world.now for t in members):
                continue  # nothing here could still be changed
            power_cap, data_cap = plan.caps(sat, orbit)
            if (power_cap > 0 and plan.orbit_power[(sat, orbit)] - power_cap > 1e-9) or (
                data_cap > 0 and plan.orbit_data[(sat, orbit)] - data_cap > 1e-9
            ):
                out.append(f"{p.sat_ids[sat]} orbit {orbit}: over its derated budget")
    if before is not None:
        for task, window, start in before.assignments():
            if start < world.now and (plan.window[task], plan.start[task]) != (window, start):
                out.append(f"{p.task_ids[task]}: frozen observation was changed")
        for task, _, start in plan.assignments():
            if start < world.now and not before.scheduled(task):
                out.append(f"{p.task_ids[task]}: scheduled in the past")
    return out
