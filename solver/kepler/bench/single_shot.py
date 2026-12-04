"""Single-shot disruption benchmark.

For every instance in a split, apply one disruption at a time to the initial
plan and let each method replan from the same starting point. Rows go to a
JSONL file, one per (instance, disruption, method).

    python -m kepler.bench.single_shot --split dev --tier S --seeds 0 1 2 --out results/dev/single_shot.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

from kepler import eosbench, scenarios
from kepler.baselines.alns import ALNSConfig, alns
from kepler.baselines.greedy import greedy_repair
from kepler.dynamic import World, apply, violations
from kepler.episodes import (
    Disruption,
    first_feasible_pass,
    initial_world,
    sample_outage,
    sample_urgent,
    severity,
    stability,
    with_urgent_pool,
)
from kepler.repair import RepairConfig, repair

OUTAGE_SHARES = (0.05, 0.10, 0.25)
URGENT_SIZES = (1, 5, 20)
ALNS_MIN_CAP_S = 2.0


def disruptions(world: World, pool: list[int], instance: str, seed: int) -> list[Disruption]:
    out = []
    for share in OUTAGE_SHARES:
        for permanent in (False, True):
            rng = random.Random(f"{instance}|{seed}|outage|{share}|{permanent}")
            out.append(sample_outage(world, rng, share, permanent))
    for n in URGENT_SIZES:
        rng = random.Random(f"{instance}|{seed}|urgent|{n}")
        d = sample_urgent(world, pool, rng, n)
        if d is not None:
            out.append(d)
    return out


def measure(
    world: World, before, pending: list[int], first: dict, seconds: float, check: bool
) -> dict:
    """Outcome of one replan: objective, stability, urgent timeliness, validity."""
    plan = world.plan
    urgent = [t for t in pending if first.get(t) is not None]
    hits, delays = 0, []
    for t in urgent:
        if plan.scheduled(t):
            hits += plan.window[t] == first[t]
            delays.append(plan.start[t] - plan.arrival[t])
    row = {
        "seconds": seconds,
        "objective": plan.value,
        "scheduled": plan.count,
        "pending_placed": sum(plan.scheduled(t) for t in pending),
        "stability": stability(before, plan, world.now),
        "dropped": sum(not plan.scheduled(t) for t in before.tasks_after(world.now)),
        "urgent": len(urgent),
        "urgent_first_pass": hits,
        "urgent_delay_s": delays,
    }
    if check:
        row["violations"] = len(
            eosbench.upstream_violations(world.problem, plan.assignments())
        ) + len(violations(world, before))
    return row


def run_instance(
    spec: dict, seeds: list[int], repair_cfg: RepairConfig, alns_cfg: ALNSConfig, check: bool
):
    problem, pool = with_urgent_pool(scenarios.load(spec["id"]))
    base = initial_world(problem, pool)
    for seed in seeds:
        for d in disruptions(base, pool, spec["id"], seed):
            start = base.copy()
            pending = apply(start, d.event)
            before = start.plan.copy()
            first = first_feasible_pass(start, pending) if d.kind == "urgent" else {}
            common = {
                "instance": spec["id"], "tier": spec["tier"], "seed": seed, "kind": d.kind, "size": d.size,
                "time": d.event.time, "pending": len(pending),
                "permanent": getattr(d.event, "until", 0) == problem.horizon,
                "severity": severity(start, pending if d.kind == "outage" else [], pending if d.kind == "urgent" else []),
                "objective_before": before.value,
            }  # fmt: skip

            w = start.copy()
            t0 = time.perf_counter()
            greedy_repair(w, pending)
            yield {
                **common,
                "method": "greedy",
                **measure(w, before, pending, first, time.perf_counter() - t0, check),
            }

            w = start.copy()
            t0 = time.perf_counter()
            stats = repair(w, pending, repair_cfg)
            t_repair = time.perf_counter() - t0
            row = measure(w, before, pending, first, t_repair, check)
            v_repair = row["objective"]
            yield {**common, "method": "repair", **row, "depth": stats.depth, "moved": stats.moved}

            # Warm-started ALNS gets at least 100x the repair's time; its trace
            # tells us when, if ever, it first matched the repair's objective.
            w = start.copy()
            cap = max(100 * t_repair, ALNS_MIN_CAP_S)
            cfg = ALNSConfig(
                **{**alns_cfg.__dict__, "max_iterations": None, "time_limit_s": cap, "seed": seed}
            )
            t0 = time.perf_counter()
            result = alns(w, pending, cfg)
            row = measure(w, before, pending, first, time.perf_counter() - t0, check)
            match = next((t for t, v in result.trace if v >= v_repair - 1e-6), None)
            yield {
                **common, "method": "alns_warm", **row, "cap_s": cap, "iterations": result.iterations,
                "time_to_repair_value": match, "trace": result.trace[:: max(1, len(result.trace) // 40)],
            }  # fmt: skip


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", default="dev", choices=("dev", "heldout"))
    ap.add_argument("--tier", nargs="*")
    ap.add_argument("--instances", nargs="*")
    ap.add_argument("--seeds", nargs="+", type=int, default=[0])
    ap.add_argument("--no-check", action="store_true", help="skip constraint replay (faster)")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    specs = [
        s
        for s in scenarios.available(args.split)
        if (not args.tier or s["tier"] in args.tier)
        and (not args.instances or s["id"] in args.instances)
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w") as f:
        for spec in specs:
            started = time.perf_counter()
            n = 0
            for row in run_instance(
                spec, args.seeds, RepairConfig(), ALNSConfig(), not args.no_check
            ):
                f.write(json.dumps(row) + "\n")
                n += 1
            f.flush()
            print(f"{spec['id']}: {n} rows in {time.perf_counter() - started:.0f} s", flush=True)


if __name__ == "__main__":
    main()
