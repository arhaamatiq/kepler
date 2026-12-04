"""Bridge to EOS-Bench (third_party/eos-bench, pinned as a submodule).

Three jobs: convert its scenario JSON into a compact Problem, rebuild its own
in-memory objects from a Problem so its algorithms can run on our instances,
and replay a Plan through its ConstraintModel as an independent check.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kepler.plan import Plan
from kepler.problem import Problem, build_problem

UPSTREAM_DIR = Path(__file__).resolve().parents[2] / "third_party" / "eos-bench"


@lru_cache(maxsize=1)
def upstream() -> SimpleNamespace:
    """Import the EOS-Bench modules we use; they expect the repo root on sys.path."""
    if not (UPSTREAM_DIR / "schedulers").is_dir():
        raise RuntimeError("EOS-Bench submodule missing: run `git submodule update --init`")
    if str(UPSTREAM_DIR) not in sys.path:
        sys.path.insert(0, str(UPSTREAM_DIR))
    from algorithms.factory import create_algorithm
    from algorithms.objectives import ObjectiveWeights
    from schedulers import constraint_model, scenario_loader

    return SimpleNamespace(
        loader=scenario_loader,
        cm=constraint_model,
        create_algorithm=create_algorithm,
        ObjectiveWeights=ObjectiveWeights,
    )


# ---- EOS-Bench JSON -> Problem ---------------------------------------------


def _parse_time(text: str) -> datetime:
    dt = datetime.fromisoformat(text.strip())
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


class ScenarioConverter:
    """Accumulates scenario records in file order and builds a Problem.

    Records can be fed one at a time, so a multi-gigabyte scenario can be
    converted from a streaming parser without holding the JSON in memory.
    """

    def __init__(self, scenario_id: str, metadata: dict) -> None:
        self.scenario_id = scenario_id
        self.epoch = _parse_time(metadata["creation_time"])
        self.horizon = _whole(float(metadata["duration"]), "duration")
        self.step = _whole(float(metadata.get("time_step") or 1.0), "time_step")
        self.satellites: list[dict] = []
        self.tasks: list[dict] = []
        self.windows: list[tuple[int, int, int, int, int]] = []
        self._sat_index: dict[str, int] = {}
        self._task_index: dict[str, int] = {}

    def add_satellite(self, sat: dict) -> None:
        self._sat_index[sat["id"]] = len(self.satellites)
        self.satellites.append(_plain(sat))

    def add_mission(self, mission: dict) -> None:
        req = mission.get("observation_requirement") or {}
        loc = mission.get("target_location") or {}
        self._task_index[mission["id"]] = len(self.tasks)
        self.tasks.append(
            {
                "id": mission["id"],
                "priority": float(mission.get("priority", 1.0)),
                "duration": _whole(float(req.get("duration_s", 0.0)), "duration_s"),
                "lat": float(loc.get("latitude", 0.0)),
                "lon": float(loc.get("longitude", 0.0)),
            }
        )

    def add_window_group(self, group: dict) -> None:
        task = self._task_index.get(group["mission_id"])
        sat = self._sat_index.get(group["satellite_id"])
        if task is None or sat is None:
            return
        for tw in group.get("time_windows", []):
            start = (_parse_time(tw["start_time"]) - self.epoch).total_seconds()
            end = (_parse_time(tw["end_time"]) - self.epoch).total_seconds()
            if end <= start:
                continue
            step = float(tw.get("time_step", group.get("time_step", self.step)))
            if step != self.step:
                raise ValueError(f"window step {step} differs from scenario step {self.step}")
            orbit = int(tw.get("orbit_number", group.get("orbit_number", 0)) or 0)
            self.windows.append((task, sat, _whole(start, "start"), _whole(end, "end"), orbit))

    def build(self) -> Problem:
        return build_problem(
            scenario_id=self.scenario_id,
            epoch=self.epoch.isoformat(),
            horizon=self.horizon,
            step=self.step,
            satellites=self.satellites,
            tasks=self.tasks,
            windows=self.windows,
        )


def convert_scenario(path: str | Path) -> Problem:
    """Convert a scenario file that fits in memory."""
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("ground_stations") or data.get("communication_windows"):
        raise NotImplementedError("scenarios with ground stations are not modelled")
    conv = ScenarioConverter(data.get("scenario_id", path.stem), data["metadata"])
    for sat in data.get("satellites", []):
        conv.add_satellite(sat)
    for mission in data.get("missions", []):
        conv.add_mission(mission)
    for group in data.get("observation_windows", []):
        conv.add_window_group(group)
    return conv.build()


def _whole(x: float, what: str) -> int:
    if abs(x - round(x)) > 1e-6:
        raise ValueError(f"{what}={x} is not a whole number of seconds")
    return round(x)


def _plain(obj: Any) -> Any:
    """Streaming parsers hand back Decimal; normalise to JSON-native types."""
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_plain(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return float(obj)


# ---- Problem -> EOS-Bench objects ------------------------------------------


@lru_cache(maxsize=4)
def to_upstream(problem: Problem) -> SimpleNamespace:
    """EOS-Bench SchedulingProblem equivalent to `problem`, plus index maps.

    Attitude samples are not carried over. With the released constraint model
    that does not change any feasibility verdict (see problem.AGILE_TRANSITION_S).
    """
    up = upstream()
    epoch = datetime.fromisoformat(problem.epoch)
    h = problem.hot

    sensor_ids = [
        s["observation_capability"]["sensors"][0]["sensor_id"] for s in problem.satellites
    ]
    satellites = {}
    for i, sid in enumerate(problem.sat_ids):
        sensor = problem.satellites[i]["observation_capability"]["sensors"][0]
        satellites[sid] = up.loader.SchedulingSatellite(
            id=sid,
            maneuverability_type="agile" if h.agile[i] else "non_agile",
            max_data_storage_GB=h.max_data[i],
            max_power_W=h.max_power[i],
            sensors={
                sensor_ids[i]: up.loader.SensorSpec(
                    sensor_id=sensor_ids[i],
                    data_rate_Mbps=float(sensor.get("data_rate_Mbps") or 0.0),
                    power_consumption_W=float(sensor.get("power_consumption_W") or 0.0),
                )
            },
        )

    tasks = {}
    windows = []
    for t, tid in enumerate(problem.task_ids):
        task = up.loader.SchedulingTask(
            id=tid, priority=h.prio[t], required_duration=float(h.dur[t])
        )
        tasks[tid] = task
    for w in range(problem.n_windows):
        sat = h.wsat[w]
        tw = up.loader.TaskWindow(
            window_id=w + 1,
            satellite_id=problem.sat_ids[sat],
            mission_id=problem.task_ids[h.wtask[w]],
            sensor_id=sensor_ids[sat],
            orbit_number=h.worbit[w],
            start_time=epoch + timedelta(seconds=h.wstart[w]),
            end_time=epoch + timedelta(seconds=h.wend[w]),
            time_step=float(problem.step),
        )
        tasks[tw.mission_id].windows.append(tw)
        windows.append(tw)

    sp = up.loader.SchedulingProblem(
        scenario_id=problem.scenario_id,
        start_time=epoch,
        end_time=epoch + timedelta(seconds=problem.horizon),
        satellites=satellites,
        ground_stations={},
        tasks=tasks,
        comm_windows=[],
    )
    return SimpleNamespace(problem=sp, windows=windows, epoch=epoch)


def upstream_assignment(problem: Problem, task: int, window: int, start: int):
    """EOS-Bench Assignment for one placement."""
    up, ctx, h = upstream(), to_upstream(problem), problem.hot
    tw = ctx.windows[window]
    begin = ctx.epoch + timedelta(seconds=start)
    return up.cm.Assignment(
        task_id=problem.task_ids[task],
        satellite_id=tw.satellite_id,
        sat_start_time=begin,
        sat_end_time=begin + timedelta(seconds=h.dur[task]),
        sat_window_id=tw.window_id,
        sensor_id=tw.sensor_id,
        orbit_number=tw.orbit_number,
        data_volume_GB=h.wdata[window],
        power_cost_W=h.wpower[window],
    )


def upstream_violations(problem: Problem, placements: Iterable[tuple[int, int, int]]) -> list[str]:
    """Replay placements through EOS-Bench's ConstraintModel; return what it rejects.

    Its feasibility test only looks at assignments of the same task or the same
    satellite, so replaying each satellite separately gives the same verdicts
    as one global replay while staying tractable for large plans.
    """
    up, ctx, h = upstream(), to_upstream(problem), problem.hot
    model = up.cm.ConstraintModel(ctx.problem)
    problems: list[str] = []
    seen: set[int] = set()
    by_sat: dict[int, list[tuple[int, int, int]]] = {}
    for task, window, start in placements:
        if task in seen:
            problems.append(f"{problem.task_ids[task]}: scheduled more than once")
            continue
        seen.add(task)
        if h.wtask[window] != task:
            problems.append(f"{problem.task_ids[task]}: window belongs to another task")
            continue
        if not h.wstart[window] <= start <= h.wend[window] - h.dur[task]:
            problems.append(f"{problem.task_ids[task]}: observation leaves its window")
            continue
        by_sat.setdefault(h.wsat[window], []).append((start, task, window))
    for items in by_sat.values():
        schedule = up.cm.Schedule()
        for start, task, window in sorted(items):
            a = upstream_assignment(problem, task, window, start)
            if model.is_feasible_assignment(a, schedule):
                schedule.assignments.append(a)
            else:
                problems.append(
                    f"{a.task_id} on {a.satellite_id} at t={start}: rejected by EOS-Bench"
                )
    return problems


def cloud_mask(problem: Problem, fraction: float, seed: int) -> list[int]:
    """Windows EOS-Bench's deterministic cloud mask blocks at this fraction and seed.

    Upstream applies the mask after planning to score losses; the dynamic track
    reveals the same windows during the horizon so plans can react to them.
    """
    upstream()
    from schedulers.weather_mask import _rank_windows

    _, ranked = _rank_windows(to_upstream(problem).problem, seed)
    count = min(len(ranked), math.floor(fraction * len(ranked) + 0.5))
    return sorted(row[0] - 1 for row in ranked[:count])


def plan_from_upstream(problem: Problem, schedule) -> Plan:
    """Turn an EOS-Bench Schedule (built on to_upstream(problem)) into a Plan."""
    ctx = to_upstream(problem)
    plan = Plan(problem)
    task_index = {tid: i for i, tid in enumerate(problem.task_ids)}
    for a in sorted(schedule.assignments, key=lambda a: a.sat_start_time):
        task, window = task_index[a.task_id], a.sat_window_id - 1
        start = round((a.sat_start_time - ctx.epoch).total_seconds())
        if not plan.fits(task, window, start):
            raise ValueError(f"upstream assignment for {a.task_id} is infeasible in Plan")
        plan.add(task, window, start)
    return plan
