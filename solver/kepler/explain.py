"""Turn a replan into a list of changes, each with a stated reason.

A plan that changes without saying why cannot be audited. The diff is taken
between the plan before the disruption and the plan after the repair; the
reason for each entry comes from the event itself and from the repair's
record of which task displaced which.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from kepler.dynamic import (
    CloudReveal,
    Degradation,
    Event,
    Outage,
    PriorityChange,
    UrgentRequest,
)
from kepler.plan import Plan
from kepler.problem import Problem


@dataclass(frozen=True)
class Slot:
    satellite: str
    start: int
    end: int


@dataclass(frozen=True)
class Change:
    task: str
    kind: str  # "scheduled", "moved" or "dropped"
    before: Slot | None
    after: Slot | None
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def _clock(t: int) -> str:
    """Mission time as the console writes it."""
    return f"T+{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def describe(problem: Problem, event: Event) -> str:
    if isinstance(event, Outage):
        sats = ", ".join(problem.sat_ids[s] for s in event.satellites)
        if event.until >= problem.horizon:
            return f"outage of {sats} for the rest of the horizon"
        return f"outage of {sats} until {_clock(event.until)}"
    if isinstance(event, UrgentRequest):
        return "urgent request " + ", ".join(problem.task_ids[t] for t in event.tasks)
    if isinstance(event, CloudReveal):
        return f"cloud cover over {len(event.windows)} windows"
    if isinstance(event, Degradation):
        return (
            f"{problem.sat_ids[event.satellite]} derated to {event.factor:.0%} of its orbit budget"
        )
    if isinstance(event, PriorityChange):
        return f"priority of {problem.task_ids[event.task]} set to {event.priority:g}"
    raise TypeError(f"unknown event {event!r}")


def _slot(plan: Plan, task: int) -> Slot | None:
    if not plan.scheduled(task):
        return None
    h = plan.problem.hot
    start = plan.start[task]
    return Slot(plan.problem.sat_ids[h.wsat[plan.window[task]]], start, start + h.dur[task])


def diff(
    before: Plan,
    after: Plan,
    event: Event,
    lost: list[int],
    displaced_by: dict[int, int] | None = None,
) -> list[Change]:
    """Every task whose slot differs between `before` and `after`, with a reason.

    `before` is the plan as it stood when the event arrived, `lost` the tasks the
    event itself removed, `displaced_by` the repair's eviction record.
    """
    problem = before.problem
    names = problem.task_ids
    cause = describe(problem, event)
    urgent = set(event.tasks) if isinstance(event, UrgentRequest) else set()
    # After a priority change nothing has lost its slot: `lost` are tasks given another chance.
    repriced = event.task if isinstance(event, PriorityChange) else None
    lost_set = set() if repriced is not None else set(lost)
    displaced_by = displaced_by or {}
    took: dict[int, list[int]] = {}
    for evicted, by in displaced_by.items():
        took.setdefault(by, []).append(evicted)

    changes = []
    for task in range(problem.n_tasks):
        if before.window[task] == after.window[task] and before.start[task] == after.start[task]:
            continue
        was, now = _slot(before, task), _slot(after, task)
        if was == now:
            continue
        if task in urgent:
            reason = "urgent request placed" if now else "urgent request has no feasible pass left"
        elif task in lost_set and task in displaced_by:
            reason = (
                f"slot lost to {cause}; re-placed, then gave way to {names[displaced_by[task]]}"
            )
        elif task in lost_set:
            reason = f"slot lost to {cause}" + (
                "; re-planned" if now else "; no feasible slot remains"
            )
        elif task in displaced_by:
            by = names[displaced_by[task]]
            reason = (
                f"moved to make room for {by}"
                if now
                else f"displaced by higher-value {by}; no free slot"
            )
        elif task == repriced and was is None:
            reason = f"scheduled at its new priority of {event.priority:g}"
        elif was is None and task in took:
            reason = "scheduled ahead of lower-value " + ", ".join(names[t] for t in took[task])
        elif was is None:
            reason = "took a slot freed during the repair"
        else:
            reason = "re-optimised"
        kind = "scheduled" if was is None else ("dropped" if now is None else "moved")
        changes.append(Change(names[task], kind, was, now, reason))
    return changes
