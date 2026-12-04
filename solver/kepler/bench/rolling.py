"""Rolling benchmark: a sequence of disruptions, each method keeping its own plan.

What counts is where a method ends up: the value it actually flew by the end
of the horizon, how quickly urgent requests were served, and how much of the
plan it churned along the way.

    python -m kepler.bench.rolling --split dev --tier S --seeds 0 1 --out results/dev/rolling.jsonl
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import json
import time
from collections.abc import Callable
from pathlib import Path

from kepler import eosbench, scenarios
from kepler.baselines.alns import ALNSConfig, alns
from kepler.baselines.dnss import DNSSConfig, dnss
from kepler.baselines.greedy import greedy_repair
from kepler.dynamic import Event, Outage, UrgentRequest, World, apply, violations
from kepler.episodes import (
    first_feasible_pass,
    initial_world,
    sample_episode,
    stability,
    with_urgent_pool,
)
from kepler.repair import repair

Replanner = Callable[[World, list[int]], object]


def describe_event(event: Event) -> dict:
    """An event as plain data, for whoever checks the schedules afterwards."""
    if isinstance(event, Outage):
        return {
            "type": "outage",
            "time": event.time,
            "satellites": list(event.satellites),
            "until": event.until,
        }
    return {"type": "urgent", "time": event.time, "tasks": list(event.tasks)}


def methods(alns_budget_s: float, seed: int) -> dict[str, Replanner]:
    def warm_alns(world: World, pending: list[int]) -> None:
        cfg = ALNSConfig(max_iterations=None, time_limit_s=alns_budget_s, seed=seed)
        alns(world, pending, cfg)

    return {
        "none": lambda world, pending: None,
        "greedy": greedy_repair,
        "dnss": lambda world, pending: dnss(world, pending, DNSSConfig(seed=seed)),
        "repair": repair,
        f"alns_warm_{alns_budget_s:g}s": warm_alns,
    }


def run_episode(base: World, events: list, replan: Replanner, plans: list | None = None) -> dict:
    """Play the events in order. If `plans` is given, the plan after each event
    is appended to it, for checking afterwards."""
    world = base.copy()
    times, cpu, kept, broken = [], [], [], 0
    urgent = on_first = 0
    delays = []
    arrivals: dict[int, int | None] = {}
    for event in events:
        pending = apply(world, event)
        before = world.plan.copy()
        if isinstance(event, UrgentRequest):
            arrivals |= first_feasible_pass(world, pending)
        c0 = time.process_time()
        t0 = time.perf_counter()
        replan(world, pending)
        times.append(time.perf_counter() - t0)
        cpu.append(time.process_time() - c0)
        if plans is not None:
            plans.append(world.plan.assignments())
        kept.append(stability(before, world.plan, world.now))
        broken += len(violations(world, before))
    plan = world.plan
    for task, first in arrivals.items():
        if first is None:
            continue
        urgent += 1
        if plan.scheduled(task):
            on_first += plan.window[task] == first
            delays.append(plan.start[task] - plan.arrival[task])
    broken += len(eosbench.upstream_violations(world.problem, plan.assignments()))
    return {
        "events": len(events),
        "realised_value": plan.value,
        "routine_value": sum(
            plan.gain(t, s) for t, _, s in plan.assignments() if t not in plan.arrival
        ),
        "scheduled": plan.count,
        "replan_s": times,
        "replan_cpu_s": cpu,
        "stability": kept,
        "urgent": urgent,
        "urgent_served": len(delays),
        "urgent_first_pass": on_first,
        "urgent_delay_s": delays,
        "violations": broken,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", default="dev", choices=("dev", "heldout"))
    ap.add_argument("--tier", nargs="*")
    ap.add_argument("--instances", nargs="*")
    ap.add_argument("--seeds", nargs="+", type=int, default=[0])
    ap.add_argument(
        "--alns-budget", type=float, default=1.0, help="seconds per replan for warm-started ALNS"
    )
    ap.add_argument(
        "--schedules",
        type=Path,
        help="also write the plan after every event here (gzipped JSON lines), for kepler.bench.validate",
    )
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    specs = [
        s
        for s in scenarios.available(args.split)
        if (not args.tier or s["tier"] in args.tier)
        and (not args.instances or s["id"] in args.instances)
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        f = stack.enter_context(open(args.out, "w"))
        kept = stack.enter_context(gzip.open(args.schedules, "wt")) if args.schedules else None
        for spec in specs:
            problem, pool = with_urgent_pool(scenarios.load(spec["id"]))
            base = initial_world(problem, pool)
            if kept:
                record = {"instance": spec["id"], "base": base.plan.assignments()}
                kept.write(json.dumps(record) + "\n")
            for seed in args.seeds:
                events = sample_episode(base, pool, seed)
                for name, replan in methods(args.alns_budget, seed).items():
                    plans: list | None = [] if kept else None
                    row = run_episode(base, events, replan, plans)
                    head = {
                        "instance": spec["id"],
                        "tier": spec["tier"],
                        "seed": seed,
                        "method": name,
                    }
                    f.write(json.dumps({**head, **row}) + "\n")
                    if kept:
                        record = {
                            **head,
                            "events": [describe_event(e) for e in events],
                            "plans": plans,
                            "objective": row["realised_value"],
                        }
                        kept.write(json.dumps(record) + "\n")
            f.flush()
            print(f"{spec['id']}: done", flush=True)


if __name__ == "__main__":
    main()
