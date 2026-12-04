"""Regression gate for the repair solver.

Replays a fixed set of disruptions on the scenario bundled with EOS-Bench and
compares against a committed baseline. A change fails if the objective drops
by more than 5% or replan work rises by more than 5%.

Replan time is gated through the thing it is made of: feasibility probes, the
neighbour checks every placement attempt performs. The count is exact and
repeatable, where wall time on a shared runner (or a busy laptop) was seen to
move by 45% between identical runs and would fail a 5% gate at random. Wall
time is still checked, as a ratio to a calibration workload run in the same
process, but only against a 2x bound: enough to catch a change that makes each
probe much slower without failing on noise.

    python -m kepler.bench.gate            # check against the baseline
    python -m kepler.bench.gate --update   # rewrite the baseline
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path

from kepler import eosbench
from kepler.baselines.alns import ALNSConfig, alns
from kepler.bench.single_shot import disruptions
from kepler.construct import greedy_insert
from kepler.dynamic import World, apply, violations
from kepler.episodes import with_urgent_pool
from kepler.plan import Plan
from kepler.repair import repair

BASELINE = Path(__file__).with_name("gate_baseline.json")
SCENARIO = eosbench.UPSTREAM_DIR / "docs" / "Scenario_S1_Sats20_M500_T0.5d_dist0.json"
TOLERANCE = 0.05
WALL_TOLERANCE = 1.0
SEEDS = (0, 1, 2)
PASSES = 7


def measure() -> dict:
    problem, pool = with_urgent_pool(eosbench.convert_scenario(SCENARIO))
    known = [t not in set(pool) for t in range(problem.n_tasks)]
    base = World(problem, Plan(problem), 0, known)
    alns(base, config=ALNSConfig(max_iterations=300, seed=0, neighbourhood=32, temperature=0.02))

    cases = []
    for seed in SEEDS:
        for d in disruptions(base, pool, "gate", seed):
            start = base.copy()
            cases.append((start, apply(start, d.event)))

    objective, broken, probes = 0.0, 0, 0
    bump = Plan._bump

    def counted(self, sat, t, d):
        nonlocal probes
        probes += 1
        return bump(self, sat, t, d)

    for start, pending in cases:
        world, before = start.copy(), start.plan
        Plan._bump = counted
        try:
            repair(world, pending)
        finally:
            Plan._bump = bump
        objective += world.plan.value
        broken += len(violations(world, before))
        broken += len(eosbench.upstream_violations(problem, world.plan.assignments()))

    def repair_pass() -> float:
        worlds = [start.copy() for start, _ in cases]
        t0 = time.perf_counter()
        for world, (_, pending) in zip(worlds, cases):
            repair(world, pending)
        return time.perf_counter() - t0

    def calibration_pass() -> float:
        t0 = time.perf_counter()
        for _ in range(20):
            greedy_insert(Plan(problem), range(problem.n_tasks))
        return time.perf_counter() - t0

    repair_s = min(repair_pass() for _ in range(PASSES))
    calibration_s = min(calibration_pass() for _ in range(PASSES))
    return {
        "disruptions": len(cases),
        "objective": round(objective, 6),
        "violations": broken,
        "probes": probes,
        "time_ratio": round(repair_s / calibration_s, 4),
        "repair_ms_per_disruption": round(1000 * repair_s / len(cases), 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--update", action="store_true", help="write the current numbers as the baseline"
    )
    args = ap.parse_args()

    # The time ratio depends on the interpreter build and CPU, so each platform
    # keeps its own; a platform without one is checked on objective only.
    machine = f"{platform.system()}-{platform.machine()}"
    now = measure()
    print(json.dumps({"platform": machine, **now}, indent=2))
    was = json.loads(BASELINE.read_text()) if BASELINE.exists() else {"time_ratio": {}}
    if args.update:
        ratios = {**was["time_ratio"], machine: now["time_ratio"]}
        BASELINE.write_text(json.dumps({**now, "time_ratio": ratios}, indent=2) + "\n")
        return

    failures = []
    if now["violations"]:
        failures.append(f"{now['violations']} constraint violations")
    if now["objective"] < was["objective"] * (1 - TOLERANCE):
        failures.append(f"objective {now['objective']} is more than 5% below {was['objective']}")
    if now["probes"] > was["probes"] * (1 + TOLERANCE):
        failures.append(f"{now['probes']} feasibility probes is more than 5% above {was['probes']}")
    ratio = was["time_ratio"].get(machine)
    if ratio is None:
        print(f"no wall-time baseline for {machine}; run with --update on this platform to add one")
    elif now["time_ratio"] > ratio * (1 + WALL_TOLERANCE):
        failures.append(f"time ratio {now['time_ratio']} is more than twice {ratio}")
    for line in failures:
        print(f"FAIL: {line}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
