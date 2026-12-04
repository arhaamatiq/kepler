"""Turn a replan into a list of changes, each with a stated reason.

A plan that changes without saying why cannot be audited. The diff is taken
between the plan before the disruption and the plan after the repair; the
reason for each entry comes from the event itself and from the repair's
record of which task displaced which.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from kepler.dynamic import CloudReveal, Degradation, Event, Outage, UrgentRequest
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


def describe(problem: Problem, event: Event) -> str:
    if isinstance(event, Outage):
        sats = ", ".join(problem.sat_ids[s] for s in event.satellites)
        span = "the rest of the horizon" if event.until >= problem.horizon else f"t={event.until} s"
        return f"outage of {sats} until {span}"
    if isinstance(event, UrgentRequest):
        return "urgent request " + ", ".join(problem.task_ids[t] for t in event.tasks)
    if isinstance(event, CloudReveal):
        return f"cloud cover over {len(event.windows)} windows"
    if isinstance(event, Degradation):
        return (
            f"{problem.sat_ids[event.satellite]} derated to {event.factor:.0%} of its orbit budget"
        )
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
    lost_set = set(lost)
    urgent = set(event.tasks) if isinstance(event, UrgentRequest) else set()
    displaced_by = displaced_by or {}

    changes = []
    for task in range(problem.n_tasks):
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
        elif was is None:
            reason = "took a slot freed during the repair"
        else:
            reason = "re-optimised"
        kind = "scheduled" if was is None else ("dropped" if now is None else "moved")
        changes.append(Change(names[task], kind, was, now, reason))
    return changes
