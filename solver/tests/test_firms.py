from datetime import datetime

from kepler.data import firms

CSV = """latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight
-12.50,-55.10,340.1,0.4,0.4,2025-11-18,1305,N,VIIRS,n,2,290.1,12.5,D
-12.52,-55.12,355.0,0.4,0.4,2025-11-18,1310,N,VIIRS,h,2,291.0,48.0,D
8.20,20.40,330.0,0.4,0.4,2025-11-18,1242,N,VIIRS,n,2,289.0,30.0,D
8.90,21.90,320.0,0.4,0.4,2025-11-18,1243,N,VIIRS,l,2,288.0,99.0,D
40.00,-120.00,331.0,0.4,0.4,2025-11-18,945,N,VIIRS,h,2,280.0,70.0,N
"""


def test_parse_reads_position_time_and_power():
    rows = firms.parse(CSV)
    assert len(rows) == 5
    assert rows[0].time == datetime(2025, 11, 18, 13, 5)
    assert rows[4].time == datetime(2025, 11, 18, 9, 45)
    assert rows[1].frp == 48.0


def test_select_merges_nearby_detections_and_drops_weak_or_early_ones():
    epoch = datetime(2025, 11, 18, 12, 0)
    fires = firms.select(firms.parse(CSV), epoch, horizon=6 * 3600, limit=10)

    # The two Brazilian detections are one fire: first seen 13:05, peak 48 MW.
    # The low-confidence row and the 09:45 detection (before the epoch) are out.
    assert [(f.time.hour, f.time.minute, f.frp) for f in fires] == [(12, 42, 30.0), (13, 5, 48.0)]


def test_select_keeps_the_strongest_when_limited():
    epoch = datetime(2025, 11, 18, 12, 0)
    fires = firms.select(firms.parse(CSV), epoch, horizon=6 * 3600, limit=1)
    assert [f.frp for f in fires] == [48.0]
