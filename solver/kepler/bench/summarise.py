"""Summarise single-shot benchmark rows.

python -m kepler.bench.summarise results/dev/single_shot.jsonl
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def pair_up(rows: list[dict]) -> list[dict[str, dict]]:
    """Group rows of the same disruption by method."""
    groups: dict[tuple, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        key = (r["instance"], r["seed"], r["kind"], r["size"], r.get("permanent"))
        groups[key][r["method"]] = r
    return list(groups.values())


def pct(xs, q) -> float:
    return float(np.percentile(xs, q)) if len(xs) else float("nan")


def summarise(rows: list[dict]) -> dict:
    cases = [c for c in pair_up(rows) if {"repair", "alns_warm"} <= c.keys()]
    out: dict = {"disruptions": len(cases)}
    for method in ("greedy", "dnss", "repair", "alns_warm", "mip"):
        rs = [c[method] for c in cases if method in c]
        if not rs:
            continue
        out[method] = {
            "p50_ms": 1000 * pct([r["seconds"] for r in rs], 50),
            "p95_ms": 1000 * pct([r["seconds"] for r in rs], 95),
            "objective_mean": float(np.mean([r["objective"] for r in rs])),
            "stability_mean": float(np.mean([r["stability"] for r in rs])),
            "stability_p05": pct([r["stability"] for r in rs], 5),
            "violations": int(sum(r.get("violations", 0) for r in rs)),
            "urgent_first_pass": float(
                sum(r["urgent_first_pass"] for r in rs) / max(1, sum(r["urgent"] for r in rs))
            ),
        }
    # Time warm ALNS needs to reach the repair's objective; never reaching it counts as the cap.
    t_equal = [
        c["alns_warm"]["time_to_repair_value"]
        if c["alns_warm"]["time_to_repair_value"] is not None
        else c["alns_warm"]["cap_s"]
        for c in cases
    ]
    out["alns_time_to_equal_value"] = {
        "p50_ms": 1000 * pct(t_equal, 50),
        "p95_ms": 1000 * pct(t_equal, 95),
        "never_reached": sum(c["alns_warm"]["time_to_repair_value"] is None for c in cases),
    }
    # Per disruption: how many times longer ALNS took to get where the repair got.
    # Cases the greedy first step already settles are a tie by construction, so
    # the contested ones (where the repair had to move something) are also shown.
    slower = np.array([t / c["repair"]["seconds"] for t, c in zip(t_equal, cases)])
    contested = np.array([c["repair"].get("depth", 0) > 0 for c in cases])
    out["alns_slowdown_at_equal_value"] = {
        "median": pct(slower, 50),
        "p05": pct(slower, 5),
        "alns_faster_share": float(np.mean(slower < 1.0)),
        "contested_cases": int(contested.sum()),
        "contested_median": pct(slower[contested], 50),
        "contested_p05": pct(slower[contested], 5),
        "contested_alns_faster_share": float(np.mean(slower[contested] < 1.0))
        if contested.any()
        else 0.0,
    }
    timed = [c for c in cases if "objective_at_repair_time" in c["alns_warm"]]
    if timed:
        at_time = [
            c["repair"]["objective"] / c["alns_warm"]["objective_at_repair_time"] for c in timed
        ]
        out["repair_vs_alns_at_equal_time"] = {
            "mean": float(np.mean(at_time)),
            "max": float(np.max(at_time)),
        }
    ratio = [c["repair"]["objective"] / c["alns_warm"]["objective"] for c in cases]
    out["repair_vs_alns_at_cap"] = {
        "mean": float(np.mean(ratio)),
        "min": float(np.min(ratio)),
        "ratio_of_means": out["repair"]["objective_mean"] / out["alns_warm"]["objective_mean"],
    }
    solved = [c for c in cases if "mip" in c]
    if solved:
        kept = [c["repair"]["objective"] / c["mip"]["objective"] for c in solved]
        speed = [c["mip"]["seconds"] / c["repair"]["seconds"] for c in solved]
        bounded = [c for c in solved if np.isfinite(c["mip"]["bound"])]
        out["repair_vs_full_resolve"] = {
            "disruptions": len(solved),
            "value_kept_mean": float(np.mean(kept)),
            "value_kept_min": float(np.min(kept)),
            "value_vs_bound_mean": float(
                np.mean([c["repair"]["objective"] / c["mip"]["bound"] for c in bounded])
            ),
            "speedup_p05": pct(speed, 5),
            "speedup_median": pct(speed, 50),
        }
    out["passes"] = {
        "faster_at_equal_value": out["repair"]["p95_ms"]
        < out["alns_time_to_equal_value"]["p95_ms"],
        "value_within_1pct": out["repair_vs_alns_at_cap"]["ratio_of_means"] >= 0.99,
    }
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rows", type=Path)
    ap.add_argument("--by", choices=("tier", "kind", "instance"), default=None)
    args = ap.parse_args()
    rows = load(args.rows)
    if args.by is None:
        print(json.dumps(summarise(rows), indent=2))
        return
    for value in sorted({r[args.by] for r in rows}):
        print(f"== {args.by} = {value}")
        print(json.dumps(summarise([r for r in rows if r[args.by] == value]), indent=2))


if __name__ == "__main__":
    main()
