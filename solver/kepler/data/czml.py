"""Export satellite ground tracks for the console's globe.

Positions come from EOS-Bench's own Orekit propagation
(draw/orekit_to_czml.py), sampled once a minute and written as CZML, the
format Cesium reads directly. The console interpolates between samples.

    python -m kepler.data.czml m100_seed1-t000h-12h-2000 --out ../console/public/czml
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kepler import scenarios
from kepler.eosbench import UPSTREAM_DIR


def export(instance: str, step_s: int = 60) -> list[dict]:
    problem = scenarios.load(instance)
    if str(UPSTREAM_DIR) not in sys.path:
        sys.path.insert(0, str(UPSTREAM_DIR))
    from draw import orekit_to_czml as upstream  # starts the JVM on import

    upstream.init_orekit(str(UPSTREAM_DIR / "utils" / "orekit-data.zip"))
    start = datetime.fromisoformat(problem.epoch).replace(tzinfo=UTC)
    end = start + timedelta(seconds=problem.horizon)
    iso = "%Y-%m-%dT%H:%M:%SZ"

    packets: list[dict] = [
        {
            "id": "document",
            "name": instance,
            "version": "1.0",
            "clock": {
                "interval": f"{start.strftime(iso)}/{end.strftime(iso)}",
                "currentTime": start.strftime(iso),
                "multiplier": 60,
                "range": "CLAMPED",
            },
        }
    ]
    for sat in problem.satellites:
        orbit = sat["orbital_params"]
        samples = upstream.propagate_satellite_groundtrack(
            a_m=orbit["semi_major_axis_km"] * 1000.0,
            e=orbit["eccentricity"],
            i_deg=orbit["inclination_deg"],
            raan_deg=orbit["right_ascension_of_ascending_node_deg"],
            argp_deg=orbit["argument_of_perigee_deg"],
            m_deg=orbit["mean_anomaly_deg"],
            epoch_dt=datetime.strptime(orbit["epoch"], "%d %b %Y %H:%M:%S.%f").replace(tzinfo=UTC),
            start_dt=start,
            end_dt=end,
            step_s=float(step_s),
        )
        track: list[float] = []
        for s in samples:
            track += [
                round((s["time"] - start).total_seconds()),
                round(s["lon_deg"], 4),
                round(s["lat_deg"], 4),
                round(s["alt_m"]),
            ]
        packets.append(
            {
                "id": sat["id"],
                "name": sat["id"],
                "availability": f"{start.strftime(iso)}/{end.strftime(iso)}",
                "position": {
                    "epoch": start.strftime(iso),
                    "interpolationAlgorithm": "LAGRANGE",
                    "interpolationDegree": 5,
                    "cartographicDegrees": track,
                },
            }
        )
    return packets


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("instance")
    ap.add_argument("--step", type=int, default=60, help="seconds between samples")
    ap.add_argument("--out", type=Path, default=Path("../console/public/czml"))
    args = ap.parse_args()
    packets = export(args.instance, args.step)
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{args.instance}.czml"
    path.write_text(json.dumps(packets, separators=(",", ":")))
    print(f"{path}: {len(packets) - 1} satellites, {path.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
