"""Resolve the frozen scenario manifest into Problems.

scenarios/manifest.json lists every instance used for development and for
held-out reporting. Their source scenarios, in compact form, are committed
under scenarios/data, so nothing has to be downloaded or regenerated to rerun
a benchmark; fetching and generation remain available to rebuild them.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from kepler.problem import Problem, slice_problem

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "scenarios" / "manifest.json"
SOURCES = ROOT / "scenarios" / "data"
DATA = ROOT / "data"  # local caches, not committed


@lru_cache(maxsize=1)
def manifest() -> dict:
    return json.loads(MANIFEST.read_text())


def instances(split: str | None = None, tier: str | None = None) -> list[dict]:
    return [
        i
        for i in manifest()["instances"]
        if (split is None or i["split"] == split) and (tier is None or i["tier"] == tier)
    ]


def source_path(name: str) -> Path:
    src = manifest()["sources"][name]
    if src["kind"] == "eosbench":
        return SOURCES / f"{src['member']}.npz"
    stem = (
        f"gen_{src['constellation']}_m{src['tasks']}_{src['hours']:g}h"
        f"_dist{src['distribution']}_seed{src['seed']}"
    )
    return SOURCES / f"{stem}.npz"


def ensure_source(name: str, workers: int = 4) -> Path:
    """Fetch or generate a source scenario if it is not on disk yet."""
    path = source_path(name)
    if path.exists():
        return path
    src = manifest()["sources"][name]
    if src["kind"] == "eosbench":
        from kepler.data.fetch import fetch_archive

        fetch_archive(src["archive"], path.parent)
    else:
        from kepler.data.generate import generate

        problem = generate(
            src["constellation"], n_tasks=src["tasks"], hours=src["hours"],
            seed=src["seed"], distribution=src["distribution"], workers=workers,
        )  # fmt: skip
        path.parent.mkdir(parents=True, exist_ok=True)
        problem.save(path)
    return path


@lru_cache(maxsize=8)
def _source(name: str) -> Problem:
    return Problem.load(source_path(name))


def load(instance_id: str) -> Problem:
    spec = next(i for i in manifest()["instances"] if i["id"] == instance_id)
    master = _source(spec["source"])
    problem = slice_problem(
        master,
        start=spec["start_h"] * 3600,
        duration=spec["hours"] * 3600,
        n_tasks=spec["tasks"],
        seed=spec["seed"],
    )
    object.__setattr__(problem, "scenario_id", instance_id)
    return problem


def available(split: str | None = None, tier: str | None = None) -> list[dict]:
    """Instances whose source data is already on disk."""
    return [i for i in instances(split, tier) if source_path(i["source"]).exists()]


def main() -> None:
    """Fetch or generate the source data for the chosen tiers."""
    import argparse

    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--tier", nargs="+", default=["S"], choices=("S", "M", "L", "XL"))
    ap.add_argument("--workers", type=int, default=4, help="processes for scenario generation")
    args = ap.parse_args()
    wanted = sorted({i["source"] for i in manifest()["instances"] if i["tier"] in args.tier})
    for name in wanted:
        path = ensure_source(name, args.workers)
        print(f"{name}: {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
