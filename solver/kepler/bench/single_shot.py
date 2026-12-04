"""Single-shot disruption benchmark.

For every instance in a split, apply one disruption at a time to the initial
plan and let each method replan from the same starting point. Rows go to a
JSONL file, one per (instance, disruption, method).

    python -m kepler.bench.single_shot --split dev --tier S --seeds 0 1 2 --out results/dev/single_shot.jsonl
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import json
import math
import random
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from kepler import eosbench, scenarios
from kepler.baselines.alns import ALNSConfig, alns
from kepler.baselines.dnss import DNSSConfig, dnss
from kepler.baselines.greedy import greedy_repair
from kepler.baselines.mip import MIPConfig, resolve
from kepler.dynamic import Outage, World, apply, violations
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
from kepler.plan import Plan
from kepler.repair import RepairConfig, repair

OUTAGE_SHARES = (0.05, 0.10, 0.25)
URGENT_SIZES = (1, 5, 20)
ALNS_MIN_CAP_S = 2.0


def disruptions(
    world: World,
    pool: list[int],
    instance: str,
    seed: int,
    shares: tuple[float, ...] = OUTAGE_SHARES,
    sizes: tuple[int, ...] = URGENT_SIZES,
) -> list[Disruption]:
    out = []
    for share in shares:
        for permanent in (False, True):
            rng = random.Random(f"{instance}|{seed}|outage|{share}|{permanent}")
            out.append(sample_outage(world, rng, share, permanent))
    for n in sizes:
        rng = random.Random(f"{instance}|{seed}|urgent|{n}")
        d = sample_urgent(world, pool, rng, n)
        if d is not None:
            out.append(d)
    return out


def reachable_value(world: World) -> float:
    """An upper bound on the value of any plan from here on.

    Every known task is credited with its best remaining pass as if nothing
    else were in the way: conflicts between tasks and orbit budgets are
    ignored, outages and the clock are not. Observations already under way
    count as flown. No feasible plan can be worth more.
    """
    plan, h, now = world.plan, world.problem.hot, world.now
    total = 0.0
    for task, known in enumerate(world.known):
        if not known:
            continue
        if plan.scheduled(task) and plan.start[task] < now:
            total += plan.gain(task, plan.start[task])
            continue
        best, d = 0.0, h.dur[task]
        for w in range(h.ptr[task], h.ptr[task + 1]):
            if w in plan.clouded:
                continue
            t, last = plan.snap(w, max(h.wstart[w], now)), h.wend[w] - d
            while t <= last:
                blocked = next((b for a, b in plan.outages[h.wsat[w]] if t < b and t + d > a), None)
                if blocked is None:
                    best = max(best, plan.gain(task, t))
                    break
                t = plan.snap(w, blocked)
        total += best
    return total


def describe_event(d: Disruption) -> dict:
    """The disruption as plain data, for whoever checks the schedules afterwards."""
    if isinstance(d.event, Outage):
        return {
            "type": "outage",
            "time": d.event.time,
            "satellites": list(d.event.satellites),
            "until": d.event.until,
        }
    return {"type": "urgent", "time": d.event.time, "tasks": list(d.event.tasks)}


class Case:
    """One disruption applied to the initial plan, ready to hand to each method."""

    def __init__(
        self,
        base: World,
        d: Disruption,
        spec: dict,
        seed: int,
        check: bool,
        keep: Callable[[dict], None] | None = None,
    ) -> None:
        self.start = base.copy()
        self.pending = apply(self.start, d.event)
        self.before: Plan = self.start.plan.copy()
        self.first = first_feasible_pass(self.start, self.pending) if d.kind == "urgent" else {}
        self.check = check
        self.keep = keep
        self.event = describe_event(d)
        lost = self.pending if d.kind == "outage" else []
        gained = self.pending if d.kind == "urgent" else []
        self.common = {
            "instance": spec["id"],
            "tier": spec["tier"],
            "seed": seed,
            "kind": d.kind,
            "size": d.size,
            "permanent": getattr(d.event, "until", 0) == base.problem.horizon,
            "time": d.event.time,
            "pending": len(self.pending),
            "severity": severity(self.start, lost, gained),
            "objective_start": base.plan.value,  # before the disruption
            "objective_before": self.before.value,  # as the disruption left it
            "reachable_value": reachable_value(self.start),
        }

    def run(self, method: str, replan) -> tuple[dict, object]:
        """Time `replan(world, pending)` on a fresh copy and measure the outcome."""
        world = self.start.copy()
        c0 = time.process_time()
        t0 = time.perf_counter()
        extra = replan(world, self.pending)
        seconds = time.perf_counter() - t0
        cpu = time.process_time() - c0
        row = {**self.common, "method": method, **self._measure(world, seconds)}
        row["cpu_seconds"] = cpu
        if self.keep is not None:
            keys = ("instance", "seed", "kind", "size", "permanent")
            self.keep(
                {
                    **{k: self.common[k] for k in keys},
                    "method": method,
                    "event": self.event,
                    "objective": world.plan.value,
                    "assignments": world.plan.assignments(),
                }
            )
        return row, extra

    def _measure(self, world: World, seconds: float) -> dict:
        plan, now = world.plan, world.now
        urgent = [t for t in self.pending if self.first.get(t) is not None]
        served = [t for t in urgent if plan.scheduled(t)]
        row = {
            "seconds": seconds,
            "objective": plan.value,
            "scheduled": plan.count,
            "pending_placed": sum(plan.scheduled(t) for t in self.pending),
            "stability": stability(self.before, plan, now),
            "dropped": sum(not plan.scheduled(t) for t in self.before.tasks_after(now)),
            "urgent": len(urgent),
            "urgent_first_pass": sum(plan.window[t] == self.first[t] for t in served),
            "urgent_delay_s": [plan.start[t] - plan.arrival[t] for t in served],
        }
        if self.check:
            replay = eosbench.upstream_violations(world.problem, plan.assignments())
            row["violations"] = len(replay) + len(violations(world, self.before))
        return row


def run_instance(
    spec: dict,
    seeds: list[int],
    alns_cfg: ALNSConfig,
    check: bool,
    mip_s: float,
    keep: Callable[[dict], None] | None = None,
) -> Iterator[dict]:
    problem, pool = with_urgent_pool(scenarios.load(spec["id"]))
    base = initial_world(problem, pool)
    if keep is not None:
        keep({"instance": spec["id"], "base": base.plan.assignments()})
    # An instance may ask for harsher disruptions than the default set.
    shares = tuple(spec.get("outage_shares", OUTAGE_SHARES))
    sizes = tuple(spec.get("urgent_sizes", URGENT_SIZES))
    for seed in seeds:
        for d in disruptions(base, pool, spec["id"], seed, shares, sizes):
            case = Case(base, d, spec, seed, check, keep)

            yield case.run("greedy", greedy_repair)[0]
            yield case.run("dnss", lambda w, p, seed=seed: dnss(w, p, DNSSConfig(seed=seed)))[0]

            row, stats = case.run("repair", lambda w, p: repair(w, p, RepairConfig()))
            yield {**row, "depth": stats.depth, "moved": stats.moved, "attempts": stats.attempts}
            reached, took = row["objective"], row["seconds"]

            # Warm-started ALNS gets at least 100x the repair's time; its trace
            # says when, if ever, it first matched the repair's objective.
            # An instance may bound that allowance where 100x would run for minutes.
            cap = min(max(100 * took, ALNS_MIN_CAP_S), spec.get("alns_cap_s", math.inf))
            cfg = ALNSConfig(
                **{**vars(alns_cfg), "max_iterations": None, "time_limit_s": cap, "seed": seed}
            )
            row, result = case.run("alns_warm", lambda w, p, cfg=cfg: alns(w, p, cfg))
            match = next((t for t, v in result.trace if v >= reached - 1e-6), None)
            # What ALNS held at the moment the repair finished; before its first
            # incumbent that is the plan as the disruption left it.
            by_then = [v for t, v in result.trace if t <= took]
            thin = max(1, len(result.trace) // 40)
            yield {
                **row,
                "cap_s": cap,
                "iterations": result.iterations,
                "time_to_repair_value": match,
                "objective_at_repair_time": by_then[-1]
                if by_then
                else case.common["objective_before"],
                "trace": result.trace[::thin],
            }

            if mip_s > 0:
                row, solved = case.run(
                    "mip", lambda w, p: resolve(w, p, MIPConfig(time_limit_s=mip_s))
                )
                yield {**row, "bound": solved.bound, "status": solved.status}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", default="dev", choices=("dev", "heldout"))
    ap.add_argument("--tier", nargs="*")
    ap.add_argument("--instances", nargs="*")
    ap.add_argument("--seeds", nargs="+", type=int, default=[0])
    ap.add_argument("--no-check", action="store_true", help="skip constraint replay (faster)")
    ap.add_argument(
        "--mip",
        type=float,
        default=0.0,
        help="also run the full re-solve, capped at this many seconds",
    )
    ap.add_argument(
        "--schedules",
        type=Path,
        help="also write every resulting schedule here (gzipped JSON lines), for kepler.bench.validate",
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
        keep = None
        if args.schedules:
            kept = stack.enter_context(gzip.open(args.schedules, "wt"))

            def keep(record: dict) -> None:
                kept.write(json.dumps(record) + "\n")

        for spec in specs:
            started = time.perf_counter()
            n = 0
            for row in run_instance(
                spec, args.seeds, ALNSConfig(), not args.no_check, args.mip, keep
            ):
                f.write(json.dumps(row) + "\n")
                n += 1
            f.flush()
            print(f"{spec['id']}: {n} rows in {time.perf_counter() - started:.0f} s", flush=True)


if __name__ == "__main__":
    main()
