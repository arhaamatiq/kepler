"""Disruptions revealed over the planning horizon.

A World is everything a replanner may look at when a disruption arrives: the
current plan, the clock, and which tasks have been revealed so far. Applying
an event updates the world and returns the tasks that now need a slot.
"""

from __future__ import annotations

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


Event = Outage | UrgentRequest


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

    lost = []
    for sat in event.satellites:
        plan.outages[sat].append((event.time, event.until))
        for task in list(plan.tasks[sat]):
            start = plan.start[task]
            if start < event.until and start + h.dur[task] > event.time:
                plan.remove(task)
                lost.append(task)
    return lost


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
    if before is not None:
        for task, window, start in before.assignments():
            if start < world.now and (plan.window[task], plan.start[task]) != (window, start):
                out.append(f"{p.task_ids[task]}: frozen observation was changed")
        for task, _, start in plan.assignments():
            if start < world.now and not before.scheduled(task):
                out.append(f"{p.task_ids[task]}: scheduled in the past")
    return out
