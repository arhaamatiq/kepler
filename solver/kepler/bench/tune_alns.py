"""Pick warm-started ALNS parameters on the development split.

Each configuration replans the same development disruptions under a fixed
time budget and is scored by its mean objective relative to the best any
configuration reached on that disruption. The repair solver plays no part.

    python -m kepler.bench.tune_alns --budget 1.0 --out results/dev/alns_tuning.json
"""

from __future__ import annotations

import argparse
import itertools
import json
from collections import defaultdict
from pathlib import Path

from kepler import scenarios
from kepler.baselines.alns import ALNSConfig, alns
from kepler.bench.single_shot import disruptions
from kepler.dynamic import apply
from kepler.episodes import initial_world, with_urgent_pool

GRID = {
    "neighbourhood": (4, 8, 16, 32, 64),
    "temperature": (0.0005, 0.002, 0.02),
    "waiting_quota": (4, 16),
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--budget", type=float, default=1.0, help="seconds per replan")
    ap.add_argument("--tier", default="S")
    ap.add_argument("--every", type=int, default=3, help="use every n-th development instance")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    configs = [dict(zip(GRID, values)) for values in itertools.product(*GRID.values())]
    scores: dict[int, list[float]] = defaultdict(list)
    cases = 0
    for spec in scenarios.available("dev", args.tier)[:: args.every]:
        problem, pool = with_urgent_pool(scenarios.load(spec["id"]))
        base = initial_world(problem, pool)
        for d in disruptions(base, pool, spec["id"], seed=0):
            start = base.copy()
            pending = apply(start, d.event)
            reached = []
            for cfg in configs:
                w = start.copy()
                alns(
                    w,
                    pending,
                    ALNSConfig(max_iterations=None, time_limit_s=args.budget, seed=0, **cfg),
                )
                reached.append(w.plan.value)
            best = max(reached)
            for i, value in enumerate(reached):
                scores[i].append(value / best if best > 0 else 1.0)
            cases += 1
        print(f"{spec['id']}: {cases} disruptions so far", flush=True)

    table = sorted(
        ({**cfg, "score": sum(scores[i]) / len(scores[i])} for i, cfg in enumerate(configs)),
        key=lambda row: -row["score"],
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"budget_s": args.budget, "disruptions": cases, "configs": table}, indent=1)
        + "\n"
    )
    for row in table[:5]:
        print(row)


if __name__ == "__main__":
    main()
