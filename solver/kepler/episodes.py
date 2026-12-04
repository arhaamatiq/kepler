"""Deterministic disruption episodes for an instance.

Everything is derived from (instance, seed): the urgent pool, the initial
plan, and each disruption. Two methods given the same episode see exactly the
same events.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass

from kepler.baselines.alns import ALNSConfig, alns
from kepler.dynamic import CloudReveal, Degradation, Event, Outage, UrgentRequest, World
from kepler.plan import Plan
from kepler.problem import Problem
from kepler.scenarios import DATA

URGENT_SHARE = 0.05
URGENT_PRIORITY = 100.0  # ten times the highest routine priority
ORBIT_S = 5700  # roughly one low-Earth orbit


def with_urgent_pool(problem: Problem, seed: int = 0) -> tuple[Problem, list[int]]:
    """Mark a seeded 5% of tasks as the urgent pool and give them urgent priority."""
    from dataclasses import replace

    rng = random.Random(f"urgent-{problem.scenario_id}-{seed}")
    observable = [
        t for t in range(problem.n_tasks) if problem.task_ptr[t + 1] > problem.task_ptr[t]
    ]
    pool = sorted(rng.sample(observable, max(1, round(URGENT_SHARE * problem.n_tasks))))
    priority = problem.task_priority.copy()
    priority[pool] = URGENT_PRIORITY
    return replace(problem, task_priority=priority), pool


def initial_world(
    problem: Problem, pool: list[int], iterations: int = 20000, seed: int = 0
) -> World:
    """Routine tasks planned offline by ALNS; urgent-pool tasks stay hidden.

    The plan is deterministic for a given (instance, iterations, seed) and is
    cached under data/plans, since a converged ALNS run takes about a minute.
    """
    known = [True] * problem.n_tasks
    for t in pool:
        known[t] = False
    world = World(problem, Plan(problem), now=0, known=known)

    cache = DATA / "plans" / f"{problem.scenario_id}_alns{iterations}_seed{seed}.json"
    if cache.exists():
        for task, window, start in json.loads(cache.read_text()):
            world.plan.add(task, window, start)
        return world
    # Offline planning keeps upstream's ALNS parameters; the tuned defaults are
    # for warm starts and were chosen on plans built this way.
    planner = ALNSConfig(max_iterations=iterations, seed=seed, neighbourhood=32, temperature=0.02)
    alns(world, config=planner)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(world.plan.assignments()))
    return world


@dataclass(frozen=True)
class Disruption:
    kind: str  # "outage" or "urgent"
    size: int  # satellites lost or requests revealed
    event: Event


def sample_outage(world: World, rng: random.Random, share: float, permanent: bool) -> Disruption:
    """Take `share` of the fleet out of service, starting mid-horizon."""
    p = world.problem
    t = rng.randrange(int(0.1 * p.horizon), int(0.6 * p.horizon))
    k = max(1, round(share * p.n_sats))
    sats = tuple(sorted(rng.sample(range(p.n_sats), k)))
    until = p.horizon if permanent else min(p.horizon, t + ORBIT_S)
    return Disruption("outage", k, Outage(t, sats, until))


def sample_urgent(world: World, pool: list[int], rng: random.Random, n: int) -> Disruption | None:
    """Reveal `n` urgent tasks that still have a window ahead of them."""
    p, h = world.problem, world.problem.hot
    t = rng.randrange(int(0.1 * p.horizon), int(0.6 * p.horizon))
    eligible = [
        task
        for task in pool
        if not world.known[task]
        and any(h.wend[w] - h.dur[task] >= t for w in range(h.ptr[task], h.ptr[task + 1]))
    ]
    if len(eligible) < n:
        return None
    return Disruption("urgent", n, UrgentRequest(t, tuple(sorted(rng.sample(eligible, n)))))


def severity(world: World, lost: list[int], gained: list[int]) -> float:
    """Value invalidated or added, as a share of the value still to be flown."""
    plan, h = world.plan, world.problem.hot
    ahead = sum(plan.gain(t, plan.start[t]) for t in plan.tasks_after(world.now))
    at_stake = sum(h.prio[t] for t in lost) + sum(h.prio[t] for t in gained)
    return at_stake / (ahead + at_stake) if ahead + at_stake > 0 else 0.0


def first_feasible_pass(world: World, tasks: list[int]) -> dict[int, int | None]:
    """Earliest window each urgent task could use if every routine observation
    that can still be moved were out of the way. What remains in the way is
    what no planner can change: outages, observations already under way, and
    the orbit budget those have consumed.
    """
    bare = world.plan.copy()
    for task in bare.tasks_after(world.now):
        bare.remove(task)
    h = world.problem.hot
    return {
        t: next(
            (
                w
                for w in range(h.ptr[t], h.ptr[t + 1])
                if bare.first_fit(t, w, world.now) is not None
            ),
            None,
        )
        for t in tasks
    }


def stability(before: Plan, after: Plan, now: int) -> float:
    """Share of not-yet-started assignments that kept their satellite and start."""
    kept = total = 0
    for task in before.tasks_after(now):
        total += 1
        kept += (after.window[task], after.start[task]) == (before.window[task], before.start[task])
    return kept / total if total else 1.0


def sample_episode(
    world: World, pool: list[int], seed: int, outages: int = 4, urgent: int = 12
) -> list[Event]:
    """A day in the life: outages and urgent requests spread over the horizon.

    Outages take one or two satellites out for an orbit, except the last, which
    is permanent. Urgent requests arrive one at a time, each chosen among pool
    tasks that still have a window ahead at their arrival time.
    """
    p, h = world.problem, world.problem.hot
    rng = random.Random(f"episode-{p.scenario_id}-{seed}")
    lo, hi = int(0.05 * p.horizon), int(0.85 * p.horizon)

    events: list[Event] = []
    times = sorted(rng.randrange(lo, hi) for _ in range(outages))
    for i, t in enumerate(times):
        sats = tuple(sorted(rng.sample(range(p.n_sats), rng.choice((1, 2)))))
        until = p.horizon if i == outages - 1 else min(p.horizon, t + ORBIT_S)
        events.append(Outage(t, sats, until))

    unused = set(pool)
    for t in sorted(rng.randrange(lo, hi) for _ in range(urgent)):
        eligible = sorted(
            task
            for task in unused
            if any(h.wend[w] - h.dur[task] >= t for w in range(h.ptr[task], h.ptr[task + 1]))
        )
        if not eligible:
            continue
        task = rng.choice(eligible)
        unused.discard(task)
        events.append(UrgentRequest(t, (task,)))
    return sorted(events, key=lambda e: (e.time, isinstance(e, UrgentRequest)))


def cloud_events(
    problem: Problem, fraction: float, seed: int, lead_s: int = 2700, batch_s: int = 900
) -> list[CloudReveal]:
    """Reveal EOS-Bench's cloud mask over time, as a forecast would.

    Each clouded window becomes known `lead_s` before it opens; reveals are
    grouped into one event per `batch_s`.
    """
    from kepler.eosbench import cloud_mask

    h = problem.hot
    batches: dict[int, list[int]] = {}
    for w in cloud_mask(problem, fraction, seed):
        known_at = max(0, h.wstart[w] - lead_s) // batch_s * batch_s
        batches.setdefault(known_at, []).append(w)
    return [CloudReveal(t, tuple(ws)) for t, ws in sorted(batches.items())]


def sample_degradation(world: World, rng: random.Random, factor: float = 0.5) -> Degradation:
    p = world.problem
    return Degradation(
        rng.randrange(int(0.1 * p.horizon), int(0.6 * p.horizon)), rng.randrange(p.n_sats), factor
    )


def main() -> None:
    """Build and cache the initial plan of every instance whose data is on disk."""
    import argparse
    import time

    from kepler import scenarios

    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--split", nargs="*", default=["dev", "heldout"])
    ap.add_argument("--tier", nargs="*")
    args = ap.parse_args()
    for spec in scenarios.available():
        if spec["split"] not in args.split or (args.tier and spec["tier"] not in args.tier):
            continue
        started = time.perf_counter()
        problem, pool = with_urgent_pool(scenarios.load(spec["id"]))
        world = initial_world(problem, pool)
        print(
            f"{spec['id']}: value {world.plan.value:.0f}, {world.plan.count} of "
            f"{sum(world.known)} routine tasks, {time.perf_counter() - started:.0f} s",
            flush=True,
        )


if __name__ == "__main__":
    main()
