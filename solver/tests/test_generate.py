"""The parallel generator must produce the windows EOS-Bench's own loop does."""

import random
from datetime import timedelta

import pytest

pytest.importorskip("orekit_jpype")

from kepler.data import generate as g


@pytest.mark.slow
def test_windows_match_upstream_generator(monkeypatch):
    g._init_worker("5_satellites")
    from core.models import Mission, ObservationRequirement, TargetLocation
    from main_generate import RANDOM_MISSION_INFOS
    from utils import visibility as vis

    # Upstream reads the epoch through a parser that falls back to "now";
    # pin it to the written epoch so both sides propagate the same orbits.
    sats = g._load_satellites("5_satellites")
    epoch = g._elements(sats[0])["epoch_dt"]
    monkeypatch.setattr(vis, "_parse_epoch", lambda _: epoch)

    rng = random.Random(3)
    targets = [(rng.uniform(-60, 60), rng.uniform(-180, 180)) for _ in range(6)]
    horizon = 4 * 3600
    start = g.EPOCH
    missions = [
        Mission(f"M{i}", TargetLocation(lat, lon, 0.0), 1.0, ObservationRequirement(duration=10.0))
        for i, (lat, lon) in enumerate(targets)
    ]
    observed, _, _ = vis.calculate_windows_orekit(
        scenario_name="check", start_time=start, end_time=start + timedelta(seconds=horizon),
        satellites=sats, missions=missions, ground_stations=[], mission_info=RANDOM_MISSION_INFOS[1],
        step_seconds=1.0, ensure_each_mission_has_window=False, progress=False,
    )  # fmt: skip
    sat_index = {s.id: i for i, s in enumerate(sats)}
    theirs = {
        (int(ow.mission_id[1:]), sat_index[ow.satellite_id],
         round((tw.start_time.replace(tzinfo=None) - start).total_seconds()),
         round((tw.end_time.replace(tzinfo=None) - start).total_seconds()), tw.orbit_number)
        for ow in observed for tw in ow.time_window
    }  # fmt: skip
    ours = {
        w
        for i, (lat, lon) in enumerate(targets)
        for w in g._windows_for_target((i, lat, lon, horizon))
    }

    assert theirs, "expected at least one window in the sample"
    assert ours == theirs
