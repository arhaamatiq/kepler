"""Compact, immutable description of a scheduling scenario.

EOS-Bench scenario files store per-second attitude samples for every
observation window, which makes them 50-100x larger than the scheduling
problem needs. A Problem keeps only what the constraint model reads: task
priorities and durations, window bounds and orbit numbers, and per-satellite
resource limits. All times are whole seconds from the scenario epoch.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import numpy as np

# EOS-Bench derives agile slew time from the attitude change between two
# observations, but at the pinned commit the lookup never matches the keys its
# generator writes, so every agile transition evaluates to this fallback.
# docs/design.md covers the evidence and why we keep the released behaviour.
AGILE_TRANSITION_S = 11.66
NON_AGILE_TRANSITION_S = 10.0

MBIT_PER_GB = 8.0 * 1024.0


@dataclass(frozen=True, eq=False)
class Problem:
    scenario_id: str
    epoch: str  # ISO-8601 UTC time of t=0
    horizon: int  # seconds
    step: int  # start times are aligned to window start + k * step

    sat_ids: tuple[str, ...]
    sat_agile: np.ndarray  # bool
    sat_tau: np.ndarray  # minimum gap between observations on one satellite, s
    sat_max_power: np.ndarray  # per-orbit cap in W; 0 means unlimited
    sat_max_data: np.ndarray  # per-orbit cap in GB; 0 means unlimited

    task_ids: tuple[str, ...]
    task_priority: np.ndarray
    task_duration: np.ndarray  # s
    task_lat: np.ndarray
    task_lon: np.ndarray

    # Windows are sorted by (task, start); task_ptr is the CSR index into them.
    win_task: np.ndarray
    win_sat: np.ndarray
    win_start: np.ndarray
    win_end: np.ndarray
    win_orbit: np.ndarray
    win_power: np.ndarray  # W drawn by one observation in this window
    win_rate: np.ndarray  # sensor data rate, Mbps
    task_ptr: np.ndarray

    # Source satellite records (orbital elements etc.), kept for visualisation.
    satellites: tuple[dict, ...] = field(default=(), compare=False)

    @property
    def n_sats(self) -> int:
        return len(self.sat_ids)

    @property
    def n_tasks(self) -> int:
        return len(self.task_ids)

    @property
    def n_windows(self) -> int:
        return len(self.win_task)

    @cached_property
    def hot(self) -> SimpleNamespace:
        """Plain-list copies of the arrays for per-element access in search loops,
        where indexing numpy scalars one at a time is several times slower."""
        dur = self.task_duration.tolist()
        wtask = self.win_task.tolist()
        rate = self.win_rate.tolist()
        return SimpleNamespace(
            dur=dur,
            prio=self.task_priority.tolist(),
            ptr=self.task_ptr.tolist(),
            wtask=wtask,
            wsat=self.win_sat.tolist(),
            wstart=self.win_start.tolist(),
            wend=self.win_end.tolist(),
            worbit=self.win_orbit.tolist(),
            wpower=self.win_power.tolist(),
            wdata=[rate[w] * dur[wtask[w]] / MBIT_PER_GB for w in range(len(wtask))],
            sat_windows=self._windows_by_satellite(),
            agile=self.sat_agile.tolist(),
            tau=self.sat_tau.tolist(),
            max_power=self.sat_max_power.tolist(),
            max_data=self.sat_max_data.tolist(),
        )

    def _windows_by_satellite(self) -> list[tuple[list[int], list[int]]]:
        """Per satellite: (window starts, window indices), both in start order."""
        order = np.lexsort((self.win_start, self.win_sat))
        bounds = np.searchsorted(self.win_sat[order], np.arange(self.n_sats + 1))
        return [
            (self.win_start[order[a:b]].tolist(), order[a:b].tolist())
            for a, b in pairwise(bounds.tolist())
        ]

    def save(self, path: str | Path) -> None:
        meta = {
            "scenario_id": self.scenario_id,
            "epoch": self.epoch,
            "horizon": self.horizon,
            "step": self.step,
            "sat_ids": self.sat_ids,
            "task_ids": self.task_ids,
            "satellites": self.satellites,
        }
        arrays = {
            name: getattr(self, name)
            for name in self.__dataclass_fields__
            if isinstance(getattr(self, name), np.ndarray)
        }
        np.savez_compressed(path, meta=np.array(json.dumps(meta)), **arrays)

    @staticmethod
    def load(path: str | Path) -> Problem:
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(str(z["meta"]))
            arrays = {k: z[k] for k in z.files if k != "meta"}
        return Problem(
            scenario_id=meta["scenario_id"],
            epoch=meta["epoch"],
            horizon=int(meta["horizon"]),
            step=int(meta["step"]),
            sat_ids=tuple(meta["sat_ids"]),
            task_ids=tuple(meta["task_ids"]),
            satellites=tuple(meta["satellites"]),
            **arrays,
        )


def build_problem(
    *,
    scenario_id: str,
    epoch: str,
    horizon: int,
    step: int,
    satellites: list[dict],
    tasks: list[dict],
    windows: list[tuple[int, int, int, int, int]],
) -> Problem:
    """Assemble a Problem from parsed records.

    satellites: EOS-Bench satellite dicts.
    tasks: dicts with id, priority, duration, lat, lon.
    windows: (task index, satellite index, start, end, orbit) tuples.
    """
    n_sats = len(satellites)
    agile = np.zeros(n_sats, dtype=bool)
    max_power = np.zeros(n_sats)
    max_data = np.zeros(n_sats)
    sensor_power = np.zeros(n_sats)
    sensor_rate = np.zeros(n_sats)
    for i, sat in enumerate(satellites):
        kind = str(
            (sat.get("maneuverability_capability") or {}).get("maneuverability_type", "agile")
        )
        agile[i] = "non" not in kind.lower()
        specs = sat.get("satellite_specs") or {}
        max_power[i] = float(specs.get("max_power_W") or 0.0)
        max_data[i] = float(specs.get("max_data_storage_GB") or 0.0)
        sensors = (sat.get("observation_capability") or {}).get("sensors") or []
        if len(sensors) != 1:
            raise ValueError(f"{sat['id']}: expected exactly one sensor, found {len(sensors)}")
        sensor_power[i] = float(sensors[0].get("power_consumption_W") or 0.0)
        sensor_rate[i] = float(sensors[0].get("data_rate_Mbps") or 0.0)

    order = sorted(range(len(windows)), key=lambda k: (windows[k][0], windows[k][2], windows[k][1]))
    w = np.array([windows[k] for k in order], dtype=np.int32).reshape(-1, 5)
    counts = np.bincount(w[:, 0], minlength=len(tasks))
    task_ptr = np.concatenate(([0], np.cumsum(counts))).astype(np.int32)

    return Problem(
        scenario_id=scenario_id,
        epoch=epoch,
        horizon=int(horizon),
        step=int(step),
        sat_ids=tuple(s["id"] for s in satellites),
        sat_agile=agile,
        sat_tau=np.where(agile, AGILE_TRANSITION_S, NON_AGILE_TRANSITION_S),
        sat_max_power=max_power,
        sat_max_data=max_data,
        task_ids=tuple(t["id"] for t in tasks),
        task_priority=np.array([t["priority"] for t in tasks], dtype=float),
        task_duration=np.array([t["duration"] for t in tasks], dtype=np.int32),
        task_lat=np.array([t["lat"] for t in tasks], dtype=float),
        task_lon=np.array([t["lon"] for t in tasks], dtype=float),
        win_task=w[:, 0].copy(),
        win_sat=w[:, 1].copy(),
        win_start=w[:, 2].copy(),
        win_end=w[:, 3].copy(),
        win_orbit=w[:, 4].copy(),
        win_power=sensor_power[w[:, 1]],
        win_rate=sensor_rate[w[:, 1]],
        task_ptr=task_ptr,
        satellites=tuple(satellites),
    )


def slice_problem(
    master: Problem, *, start: int, duration: int, n_tasks: int, seed: int
) -> Problem:
    """Cut a shorter instance out of a master scenario.

    Follows EOS-Bench's input/scenario_splitter.py: sample task ids with
    random.Random(seed), keep only windows that lie fully inside the slice,
    and leave orbit numbers as they were in the master.
    """
    ids = list(master.task_ids)
    chosen = ids if n_tasks >= len(ids) else random.Random(seed).sample(ids, n_tasks)
    chosen_set = set(chosen)
    keep_task = np.array([tid in chosen_set for tid in ids])
    new_index = np.cumsum(keep_task) - 1

    end = start + duration
    keep_win = keep_task[master.win_task] & (master.win_start >= start) & (master.win_end <= end)
    win_task = new_index[master.win_task[keep_win]].astype(np.int32)
    counts = np.bincount(win_task, minlength=int(keep_task.sum()))

    def pick(a: np.ndarray) -> np.ndarray:
        return a[keep_win].copy()

    return Problem(
        scenario_id=f"{master.scenario_id}_t{start}_d{duration}_m{len(chosen)}_seed{seed}",
        epoch=_shift_epoch(master.epoch, start),
        horizon=duration,
        step=master.step,
        sat_ids=master.sat_ids,
        sat_agile=master.sat_agile,
        sat_tau=master.sat_tau,
        sat_max_power=master.sat_max_power,
        sat_max_data=master.sat_max_data,
        task_ids=tuple(tid for tid, k in zip(ids, keep_task) if k),
        task_priority=master.task_priority[keep_task].copy(),
        task_duration=master.task_duration[keep_task].copy(),
        task_lat=master.task_lat[keep_task].copy(),
        task_lon=master.task_lon[keep_task].copy(),
        win_task=win_task,
        win_sat=pick(master.win_sat),
        win_start=pick(master.win_start) - start,
        win_end=pick(master.win_end) - start,
        win_orbit=pick(master.win_orbit),
        win_power=pick(master.win_power),
        win_rate=pick(master.win_rate),
        task_ptr=np.concatenate(([0], np.cumsum(counts))).astype(np.int32),
        satellites=master.satellites,
    )


def _shift_epoch(epoch: str, seconds: int) -> str:
    return (datetime.fromisoformat(epoch) + timedelta(seconds=seconds)).isoformat()
