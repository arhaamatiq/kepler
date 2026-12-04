"""Run EOS-Bench's own schedulers, unmodified, on a compact Problem.

Each algorithm runs in its own process so a wall-clock cap can be enforced:
several of them are quadratic or worse in the number of tasks and do not
finish on larger instances. A capped run is recorded as such, never dropped.

    python -m kepler.bench.upstream_baselines data/x.npz --cap 900 --out results.json
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import time
from pathlib import Path

from kepler import eosbench
from kepler.problem import Problem

ALGORITHMS = (
    "profit_first",
    "completion_first",
    "timeliness_first",
    "balance_first",
    "alns",
    "sa",
    "ga",
    "aco",
    "mip",
)


def _run(path: str, algo: str, seed: int, cap: float, queue: mp.Queue) -> None:
    problem = Problem.load(path)
    up = eosbench.upstream()
    ctx = eosbench.to_upstream(problem)
    from schedulers.engine import SchedulingEngine

    overrides: dict = {"seed": seed}
    if algo == "mip":
        overrides |= {"time_limit_sec": max(1, int(cap)), "verbose": False}
    model = up.cm.ConstraintModel(ctx.problem)
    scheduler = up.create_algorithm(algo, up.ObjectiveWeights(1.0, 0.0, 0.0, 0.0), overrides)

    started = time.perf_counter()
    schedule = SchedulingEngine(ctx.problem, model, scheduler).run()
    runtime = time.perf_counter() - started

    plan = eosbench.plan_from_upstream(problem, schedule)
    queue.put(
        {
            "runtime_s": round(runtime, 3),
            "value": plan.value,
            "scheduled": plan.count,
            "violations": len(eosbench.upstream_violations(problem, plan.assignments())),
        }
    )


def run_one(path: str, algo: str, seed: int, cap: float) -> dict:
    queue: mp.Queue = mp.Queue()
    proc = mp.Process(target=_run, args=(path, algo, seed, cap, queue))
    started = time.perf_counter()
    proc.start()
    # The cap bounds the search; MIP also spends unbounded time building its
    # pairwise conflict set before the solver starts, hence the hard kill.
    proc.join(cap * 1.25 + 30)
    if proc.is_alive():
        proc.terminate()
        proc.join()
        return {
            "algorithm": algo,
            "seed": seed,
            "status": "timeout",
            "cap_s": cap,
            "elapsed_s": round(time.perf_counter() - started, 1),
        }
    if queue.empty():
        return {"algorithm": algo, "seed": seed, "status": "error", "exit_code": proc.exitcode}
    return {"algorithm": algo, "seed": seed, "status": "ok", **queue.get()}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("problem", type=Path)
    ap.add_argument("--algos", nargs="+", default=list(ALGORITHMS))
    ap.add_argument("--cap", type=float, default=900.0, help="wall-clock cap per run, seconds")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    problem = Problem.load(args.problem)
    rows = []
    for algo in args.algos:
        row = run_one(str(args.problem), algo, args.seed, args.cap)
        rows.append(row)
        print(json.dumps(row), flush=True)
    result = {
        "scenario": problem.scenario_id,
        "satellites": problem.n_sats,
        "tasks": problem.n_tasks,
        "windows": problem.n_windows,
        "total_priority": float(problem.task_priority.sum()),
        "cap_s": args.cap,
        "runs": rows,
    }
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
