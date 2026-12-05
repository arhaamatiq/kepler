"""Greedy schedule construction."""

from __future__ import annotations

from collections.abc import Iterable

from kepler.plan import Plan


def best_slot(
    plan: Plan, task: int, not_before: int = 0, windows: Iterable[int] | None = None
) -> tuple[int, int] | None:
    """Earliest feasible (window, start) for `task`, or None.

    `windows` narrows the search to some of the task's windows, in start order.
    """
    best = None
    h = plan.problem.hot
    for w in range(h.ptr[task], h.ptr[task + 1]) if windows is None else windows:
        if best is not None and h.wstart[w] >= best[1]:
            break  # windows are sorted by start; later ones cannot begin earlier
        start = plan.first_fit(task, w, not_before)
        if start is not None and (best is None or start < best[1]):
            best = (w, start)
    return best


def greedy_insert(plan: Plan, tasks: Iterable[int], not_before: int = 0) -> list[int]:
    """Insert tasks in descending priority, each at its earliest feasible start.

    Ties go to the task with fewer windows, which has fewer ways to fit later.
    Returns the tasks that were placed.
    """
    h = plan.problem.hot
    order = sorted(tasks, key=lambda t: (-plan.prio(t), h.ptr[t + 1] - h.ptr[t], t))
    placed = []
    for task in order:
        if plan.scheduled(task):
            continue
        slot = best_slot(plan, task, not_before)
        if slot is not None:
            plan.add(task, slot[0], slot[1])
            placed.append(task)
    return placed
