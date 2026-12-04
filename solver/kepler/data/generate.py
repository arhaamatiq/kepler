"""Generate scenarios for constellations EOS-Bench does not ship data for.

Visibility is computed by EOS-Bench's own Orekit code (utils/visibility.py),
called once per satellite-target pair exactly as its generator does, so the
windows are the ones upstream would produce. Only the bookkeeping differs:
pairs are spread over worker processes and each window is reduced to
(satellite, start, end, orbit) as soon as it is found, because the upstream
JSON for a 1,000-satellite scenario would run to tens of gigabytes.

One deliberate difference: the orbit epoch. Upstream's epoch parser does not
recognise the format its own constellation files use and falls back to the
current time, so its output depends on when it is run. Here the epoch is
parsed as written, which makes generation reproducible but means windows
cannot be compared one-to-one with the released dataset.

    python -m kepler.data.generate 100_satellites --tasks 2000 --hours 12 --seed 1
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kepler.eosbench import UPSTREAM_DIR
from kepler.problem import Problem, build_problem

EPOCH = datetime(2025, 11, 18, 12, 0, 0)  # same scenario start as upstream's generator
MIN_ELEVATION_DEG = 5.0
COARSE_STEP_S = 60.0
STEP_S = 1.0

_SATS: list[
    tuple[dict, tuple[float, float, float], float]
] = []  # per-worker: elements, limits, period


def _upstream_path() -> None:
    if str(UPSTREAM_DIR) not in sys.path:
        sys.path.insert(0, str(UPSTREAM_DIR))


def _load_satellites(constellation: str) -> list:
    _upstream_path()
    from main_generate import build_satellites_from_json

    with open(UPSTREAM_DIR / "input" / f"{constellation}.json", encoding="utf-8") as f:
        return build_satellites_from_json(json.load(f))


def _elements(sat) -> dict:
    """Orbital elements in the keyword form upstream's visibility code takes."""
    op = sat.orbital_params
    epoch = datetime.strptime(op.initial_representation_Epoch, "%d %b %Y %H:%M:%S.%f")
    return {
        "a_m": float(op.semi_major_axis) * 1000.0,
        "e": float(op.eccentricity),
        "i_deg": float(op.inclination),
        "raan_deg": float(op.right_ascension_of_ascending_node),
        "argp_deg": float(op.argument_of_perigee),
        "m_deg": float(op.mean_anomaly),
        "epoch_dt": epoch.replace(tzinfo=UTC),
    }


def _init_worker(constellation: str) -> None:
    _upstream_path()
    from utils import visibility as vis

    vis.ensure_orekit(None)
    _SATS.clear()
    for sat in _load_satellites(constellation):
        elements = _elements(sat)
        limits = vis._get_sat_att_limits_deg(sat, (45.0, 45.0, 45.0))
        period = float(
            vis._build_keplerian_orbit(ctx=vis._CONTEXT, **elements).getKeplerianPeriod()
        )
        _SATS.append((elements, limits, period))


def _windows_for_target(job: tuple[int, float, float, int]) -> list[tuple[int, int, int, int, int]]:
    """All windows of one target over every satellite: (task, sat, start, end, orbit)."""
    from utils import visibility as vis

    task, lat, lon, horizon = job
    start = EPOCH.replace(tzinfo=UTC)
    end = start + timedelta(seconds=horizon)
    out = []
    for s, (elements, (yaw, pitch, roll), period) in enumerate(_SATS):
        spans, _, attitudes = vis.compute_visibility_and_attitude(
            **elements, start_dt=start, end_dt=end, step_s=STEP_S,
            target_lat_deg=lat, target_lon_deg=lon, target_alt_m=0.0,
            max_yaw_deg=yaw, max_pitch_deg=pitch, max_roll_deg=roll,
            min_elevation_deg=MIN_ELEVATION_DEG, coarse_step_min=COARSE_STEP_S,
        )  # fmt: skip
        if not spans:
            continue
        for tw in vis._build_time_windows_from_visible_attitudes(
            spans, attitudes, scenario_start_dt=start, orbit_period_s=period
        ):
            ws = round((tw.start_time - start).total_seconds())
            we = round((tw.end_time - start).total_seconds())
            if we > ws:
                out.append((task, s, ws, we, int(tw.orbit_number or 0)))
    return out


def compute_windows(
    constellation: str, targets: list[tuple[float, float]], horizon: int, workers: int = 4
) -> list[tuple[int, int, int, int, int]]:
    """Windows of every (lat, lon) target over the constellation: (target, sat, start, end, orbit)."""
    n_sats = len(_load_satellites(constellation))
    jobs = [(i, lat, lon, horizon) for i, (lat, lon) in enumerate(targets)]
    windows: list[tuple[int, int, int, int, int]] = []
    started = time.perf_counter()
    with ProcessPoolExecutor(workers, initializer=_init_worker, initargs=(constellation,)) as pool:
        for done, found in enumerate(pool.map(_windows_for_target, jobs, chunksize=1), start=1):
            windows.extend(found)
            if done % max(1, len(jobs) // 20) == 0:
                rate = done * n_sats / (time.perf_counter() - started)
                print(
                    f"  {done}/{len(jobs)} targets, {len(windows)} windows, {rate:.0f} pairs/s",
                    flush=True,
                )
    return windows


def generate(
    constellation: str,
    *,
    n_tasks: int,
    hours: float,
    seed: int,
    distribution: int = 0,
    workers: int = 4,
) -> Problem:
    _upstream_path()
    from core.scenario import generate_missions_dict
    from main_generate import RANDOM_MISSION_INFOS

    info = next(m for m in RANDOM_MISSION_INFOS if m.distribution_type == distribution)
    random.seed(seed)  # upstream draws targets from the global generator
    missions = generate_missions_dict(
        num_missions=n_tasks, mission_info=info, priority_range=(1, 10), duration_range=(5, 15)
    )
    tasks = [
        {"id": mid, "lat": lat, "lon": lon, "priority": priority, "duration": int(req.duration)}
        for mid, (lat, lon, priority, req) in missions.items()
    ]
    horizon = int(hours * 3600)
    return build_problem(
        scenario_id=f"gen_{constellation}_m{n_tasks}_{hours:g}h_dist{distribution}_seed{seed}",
        epoch=EPOCH.isoformat(),
        horizon=horizon,
        step=int(STEP_S),
        satellites=[s.to_dict() for s in _load_satellites(constellation)],
        tasks=tasks,
        windows=compute_windows(
            constellation, [(t["lat"], t["lon"]) for t in tasks], horizon, workers
        ),
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("constellation", help="file stem under eos-bench/input, e.g. 100_satellites")
    ap.add_argument("--tasks", type=int, required=True)
    ap.add_argument("--hours", type=float, default=12.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--distribution", type=int, default=0, choices=(0, 1))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", type=Path, default=Path("data/generated"))
    args = ap.parse_args()

    started = time.perf_counter()
    problem = generate(
        args.constellation, n_tasks=args.tasks, hours=args.hours, seed=args.seed,
        distribution=args.distribution, workers=args.workers,
    )  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{problem.scenario_id}.npz"
    problem.save(path)
    print(
        f"{path}: {problem.n_sats} satellites, {problem.n_tasks} tasks, {problem.n_windows} windows "
        f"in {time.perf_counter() - started:.0f} s"
    )


if __name__ == "__main__":
    main()
