"""How much work a repair does, and how long that work takes.

    python -m kepler.bench.repair_work --split heldout --tier S M --seeds 1000 1001 1002 \\
        --out ../results/heldout/repair_work.jsonl

Replan time differs between tiers for two reasons that wall-clock numbers
from separate runs cannot tell apart: the repairs do different amounts of
work, and the runs happened under different load. This replays the same
disruptions as the single-shot benchmark and separates the two.

Work is counted exactly: feasibility probes (neighbour checks on a
satellite's timeline) and eviction sets tried. Time is measured in a second
pass without the counters, several times over, keeping the fastest wall time
and the CPU time of that run: the repair is deterministic, so the fastest of
several runs is the one least disturbed by whatever else the machine is doing.

One row per disruption, plus one per instance describing how loaded its
starting plan is.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from kepler import scenarios
from kepler.bench.single_shot import OUTAGE_SHARES, URGENT_SIZES, disruptions
from kepler.dynamic import World, apply
from kepler.episodes import initial_world, with_urgent_pool
from kepler.plan import Plan
from kepler.repair import repair

REPEATS = 7


def load_of(world: World) -> dict:
    """How full the starting plan is: the less room, the more a repair has to move."""
    plan, p, h = world.plan, world.problem, world.problem.hot
    known = sum(world.known)
    per_sat = [len(tasks) for tasks in plan.tasks]
    fill, full = [], 0
    for (sat, _), used in plan.orbit_power.items():
        cap = h.max_power[sat]
        if cap > 0 and used > 0:
            fill.append(used / cap)
            # No room for one more observation at this satellite's sensor draw.
            full += used + min(h.wpower[w] for w in h.sat_windows[sat][1]) > cap + 1e-9
    windows = [h.ptr[t + 1] - h.ptr[t] for t in range(p.n_tasks) if world.known[t]]
    return {
        "satellites": p.n_sats,
        "tasks_known": known,
        "scheduled": plan.count,
        "waiting": known - plan.count,
        "scheduled_share": plan.count / known,
        "observations_per_satellite": float(np.mean(per_sat)),
        "busiest_satellite": max(per_sat),
        "windows_per_task": float(np.mean(windows)),
        "orbits_in_use": len(fill),
        "orbit_power_fill_mean": float(np.mean(fill)) if fill else 0.0,
        "orbits_with_no_room_share": full / len(fill) if fill else 0.0,
    }


def counted(start: World, pending: list[int]) -> dict:
    """Run one repair with every feasibility probe counted."""
    probes = 0
    original = Plan._bump

    def bump(self, sat, t, d):
        nonlocal probes
        probes += 1
        return original(self, sat, t, d)

    world = start.copy()
    Plan._bump = bump
    try:
        stats = repair(world, pending)
    finally:
        Plan._bump = original
    return {
        "probes": probes,
        "eviction_sets_tried": stats.attempts,
        "depth": stats.depth,
        "moved": stats.moved,
        "placed": stats.placed,
        "objective": world.plan.value,
    }


def timed(start: World, pending: list[int]) -> dict:
    """Fastest of several identical runs, with the CPU time of that run."""
    best = (float("inf"), float("inf"))
    walls = []
    for _ in range(REPEATS):
        world = start.copy()
        c0 = time.process_time()
        t0 = time.perf_counter()
        repair(world, pending)
        wall = time.perf_counter() - t0
        cpu = time.process_time() - c0
        walls.append(wall)
        best = min(best, (wall, cpu))
    return {"seconds": best[0], "cpu_seconds": best[1], "seconds_median": float(np.median(walls))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--split", default="heldout", choices=("dev", "heldout"))
    ap.add_argument("--tier", nargs="*")
    ap.add_argument("--seeds", nargs="+", type=int, default=[1000, 1001, 1002])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    specs = [s for s in scenarios.available(args.split) if not args.tier or s["tier"] in args.tier]
    rows = []
    for spec in specs:
        problem, pool = with_urgent_pool(scenarios.load(spec["id"]))
        base = initial_world(problem, pool)
        head = {"instance": spec["id"], "tier": spec["tier"]}
        rows.append({**head, "row": "instance", **load_of(base)})
        for seed in args.seeds:
            for d in disruptions(
                base, pool, spec["id"], seed,
                tuple(spec.get("outage_shares", OUTAGE_SHARES)),
                tuple(spec.get("urgent_sizes", URGENT_SIZES)),
            ):  # fmt: skip
                start = base.copy()
                pending = apply(start, d.event)
                rows.append(
                    {
                        **head,
                        "row": "disruption",
                        "seed": seed,
                        "kind": d.kind,
                        "size": d.size,
                        "pending": len(pending),
                        **counted(start, pending),
                        **timed(start, pending),
                    }
                )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("".join(json.dumps(r) + "\n" for r in rows))

    by_tier = defaultdict(list)
    for r in rows:
        by_tier[r["tier"]].append(r)
    for tier, rs in sorted(by_tier.items()):
        cases = [r for r in rs if r["row"] == "disruption"]
        load = [r for r in rs if r["row"] == "instance"]

        def q(key, quantile, cases=cases):
            return float(np.percentile([r[key] for r in cases], quantile))

        per_probe = sum(r["cpu_seconds"] for r in cases) / max(1, sum(r["probes"] for r in cases))
        print(
            json.dumps(
                {
                    "tier": tier,
                    "instances": len(load),
                    "disruptions": len(cases),
                    "scheduled_share": float(np.mean([r["scheduled_share"] for r in load])),
                    "orbits_with_no_room_share": float(
                        np.mean([r["orbits_with_no_room_share"] for r in load])
                    ),
                    "needed_eviction_share": float(np.mean([r["depth"] > 0 for r in cases])),
                    "pending_p50": q("pending", 50),
                    "pending_p95": q("pending", 95),
                    "probes_p50": q("probes", 50),
                    "probes_p95": q("probes", 95),
                    "eviction_sets_p50": q("eviction_sets_tried", 50),
                    "eviction_sets_p95": q("eviction_sets_tried", 95),
                    "wall_ms_p50": 1000 * q("seconds", 50),
                    "wall_ms_p95": 1000 * q("seconds", 95),
                    "cpu_ms_p50": 1000 * q("cpu_seconds", 50),
                    "cpu_ms_p95": 1000 * q("cpu_seconds", 95),
                    "cpu_microseconds_per_probe": 1e6 * per_probe,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
