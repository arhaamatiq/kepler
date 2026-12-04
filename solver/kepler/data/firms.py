"""Urgent requests replayed from NASA FIRMS active-fire detections.

FIRMS publishes satellite fire detections as CSV. A snapshot for the scenario's
own date turns into urgent tasks: each fire cluster is a target, revealed at
the moment it was detected, with visibility windows computed by the same
Orekit code as every other target. A given snapshot always yields the same
requests.

Fetching needs a free map key (https://firms.modaps.eosdis.nasa.gov/api/map_key/)
in the FIRMS_MAP_KEY environment variable. The snapshot is saved to
data/firms/ so later runs do not need the key or the network.

    python -m kepler.data.firms fetch --date 2025-11-18
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

API = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/world/1/{date}"
SOURCE = "VIIRS_SNPP_SP"  # standard-processing archive; covers past dates
CELL_DEG = 0.25  # detections closer than this are treated as one fire


@dataclass(frozen=True)
class Detection:
    lat: float
    lon: float
    time: datetime  # UTC
    frp: float  # fire radiative power, MW
    confidence: str


def snapshot_path(date: str, root: Path = Path("data/firms")) -> Path:
    return root / f"{SOURCE}_{date}.csv"


def fetch(date: str, root: Path = Path("data/firms")) -> Path:
    """Download one day of detections. The key is read from the environment and never stored."""
    key = os.environ.get("FIRMS_MAP_KEY")
    if not key:
        raise SystemExit("set FIRMS_MAP_KEY to a NASA FIRMS map key")
    path = snapshot_path(date, root)
    with urllib.request.urlopen(API.format(key=key, source=SOURCE, date=date), timeout=120) as r:
        body = r.read().decode("utf-8")
    if not body.lower().startswith("latitude"):
        raise SystemExit(f"unexpected FIRMS response: {body[:120]!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def parse(text: str) -> list[Detection]:
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        hhmm = row["acq_time"].zfill(4)
        when = datetime.strptime(f"{row['acq_date']} {hhmm}", "%Y-%m-%d %H%M")
        out.append(
            Detection(
                lat=float(row["latitude"]),
                lon=float(row["longitude"]),
                time=when,
                frp=float(row.get("frp") or 0.0),
                confidence=str(row.get("confidence", "")).strip().lower(),
            )
        )
    return out


def select(
    detections: list[Detection], epoch: datetime, horizon: int, limit: int
) -> list[Detection]:
    """The strongest fires first seen inside the scenario's horizon.

    Low-confidence detections are dropped, nearby detections are merged into
    one fire (earliest sighting, peak power), and the `limit` most powerful are
    kept. Ties break on position so the result is fully deterministic.
    """
    end = epoch + timedelta(seconds=horizon)
    fires: dict[tuple[int, int], Detection] = {}
    for d in detections:
        if d.confidence in ("l", "low") or not epoch <= d.time < end:
            continue
        cell = (round(d.lat / CELL_DEG), round(d.lon / CELL_DEG))
        seen = fires.get(cell)
        if seen is None:
            fires[cell] = d
        else:
            strongest = d if d.frp > seen.frp else seen
            fires[cell] = Detection(
                strongest.lat, strongest.lon, min(d.time, seen.time), strongest.frp, "n"
            )
    ranked = sorted(fires.values(), key=lambda d: (-d.frp, d.lat, d.lon))[:limit]
    return sorted(ranked, key=lambda d: (d.time, d.lat, d.lon))


def attach(
    problem, constellation: str, fires: list[Detection], workers: int = 4, duration: int = 10
):
    """Add fires to a generated scenario as urgent tasks.

    Returns the extended Problem and one UrgentRequest per fire, timed at its
    detection. Only meaningful for scenarios produced by kepler.data.generate
    for the same constellation: the released dataset's windows come from an
    unknown orbit epoch and would not line up with freshly computed ones.
    """
    from kepler.data.generate import compute_windows
    from kepler.dynamic import UrgentRequest
    from kepler.episodes import URGENT_PRIORITY
    from kepler.problem import build_problem

    epoch = datetime.fromisoformat(problem.epoch)
    h = problem.hot
    tasks = [
        {"id": tid, "priority": h.prio[t], "duration": h.dur[t], "lat": float(problem.task_lat[t]),
         "lon": float(problem.task_lon[t])}
        for t, tid in enumerate(problem.task_ids)
    ]  # fmt: skip
    windows = [
        (h.wtask[w], h.wsat[w], h.wstart[w], h.wend[w], h.worbit[w])
        for w in range(problem.n_windows)
    ]
    first = len(tasks)
    for i, fire in enumerate(fires):
        tasks.append({"id": f"FIRE{i + 1:04d}", "priority": URGENT_PRIORITY, "duration": duration,
                      "lat": fire.lat, "lon": fire.lon})  # fmt: skip
    found = compute_windows(
        constellation, [(f.lat, f.lon) for f in fires], problem.horizon, workers
    )
    windows += [(first + t, sat, start, end, orbit) for t, sat, start, end, orbit in found]

    extended = build_problem(
        scenario_id=f"{problem.scenario_id}+firms{len(fires)}", epoch=problem.epoch, horizon=problem.horizon,
        step=problem.step, satellites=list(problem.satellites), tasks=tasks, windows=windows,
    )  # fmt: skip
    events = [
        UrgentRequest(int((fire.time - epoch).total_seconds()), (first + i,))
        for i, fire in enumerate(fires)
    ]
    return extended, events


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    get = sub.add_parser("fetch", help="download one day of detections")
    get.add_argument("--date", default="2025-11-18", help="scenario date, YYYY-MM-DD")
    args = ap.parse_args()
    path = fetch(args.date)
    print(f"{path}: {len(parse(path.read_text()))} detections")


if __name__ == "__main__":
    main()
