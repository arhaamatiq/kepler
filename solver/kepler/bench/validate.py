"""Check saved schedules without trusting the code that produced them.

    python -m kepler.bench.validate ../results/heldout/schedules_l.jsonl.gz

Every schedule a benchmark run wrote with --schedules is checked twice, from
the saved (task, window, start) triples alone:

1. by EOS-Bench's own ConstraintModel, replaying the schedule from empty;
2. by the rules written out again here from their definitions, against the
   raw scenario arrays. Nothing below uses the solver's plan structure, its
   feasibility tests or its event handling, so a mistake shared by a solver
   and its bookkeeping cannot pass unnoticed.

The objective each method reported is recomputed the same way. The exit
status is non-zero if anything fails.
"""

from __future__ import annotations

import argparse
import gzip
import itertools
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from kepler import eosbench, scenarios
from kepler.episodes import with_urgent_pool
from kepler.problem import MBIT_PER_GB, Problem

Schedule = list[tuple[int, int, int]]  # (task, window, start)

# An urgent task observed on arrival earns its full priority; the value then
# falls linearly and has lost this share by the end of the horizon.
URGENT_DECAY = 0.5
EPS = 1e-6


def static_violations(p: Problem, schedule: Schedule) -> list[str]:
    """Rules that hold for any schedule, whatever happened before it."""
    out = []
    seen: set[int] = set()
    by_sat: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    power: dict[tuple[int, int], float] = defaultdict(float)
    data: dict[tuple[int, int], float] = defaultdict(float)
    for task, window, start in schedule:
        name = p.task_ids[task]
        if task in seen:
            out.append(f"{name}: scheduled twice")
        seen.add(task)
        if int(p.win_task[window]) != task:
            out.append(f"{name}: placed in another task's window")
            continue
        end = start + int(p.task_duration[task])
        if start < int(p.win_start[window]) or end > int(p.win_end[window]):
            out.append(f"{name}: observation leaves its visibility window")
        sat, orbit = int(p.win_sat[window]), int(p.win_orbit[window])
        by_sat[sat].append((start, end, task))
        power[(sat, orbit)] += float(p.win_power[window])
        data[(sat, orbit)] += float(p.win_rate[window]) * float(p.task_duration[task]) / MBIT_PER_GB
    for sat, items in by_sat.items():
        items.sort()
        gap = float(p.sat_tau[sat])
        for (_, end, a), (start, _, b) in itertools.pairwise(items):
            if end + gap > start + EPS:
                out.append(
                    f"{p.sat_ids[sat]}: {p.task_ids[a]} and {p.task_ids[b]} closer than {gap:g} s"
                )
    for (sat, orbit), used in power.items():
        cap = float(p.sat_max_power[sat])
        if cap > 0 and used > cap + EPS:
            out.append(f"{p.sat_ids[sat]} orbit {orbit}: power {used:g} W over {cap:g} W")
    for (sat, orbit), used in data.items():
        cap = float(p.sat_max_data[sat])
        if cap > 0 and used > cap + EPS:
            out.append(f"{p.sat_ids[sat]} orbit {orbit}: data {used:g} GB over {cap:g} GB")
    return out


class History:
    """What has happened to a scenario so far, kept as plain facts."""

    def __init__(self, p: Problem, pool: list[int]) -> None:
        self.p = p
        self.pool = set(pool)
        self.outages: list[tuple[int, int, int]] = []  # (satellite, from, until)
        self.arrival: dict[int, int] = {}  # urgent task -> time revealed

    def step(self, event: dict, before: Schedule, after: Schedule) -> list[str]:
        """Apply one event and check the plan that followed it against the one before."""
        p, now = self.p, int(event["time"])
        struck: list[tuple[int, int, int]] = []
        if event["type"] == "outage":
            struck = [(int(s), now, int(event["until"])) for s in event["satellites"]]
            self.outages += struck
        else:
            for task in event["tasks"]:
                self.arrival[int(task)] = now

        out = []
        was = {task: (window, start) for task, window, start in before}
        for task, window, start in after:
            name, sat = p.task_ids[task], int(p.win_sat[window])
            end = start + int(p.task_duration[task])
            if task in self.pool and task not in self.arrival:
                out.append(f"{name}: an urgent task scheduled before it was requested")
            if task in self.arrival and start < self.arrival[task]:
                out.append(f"{name}: observed before it was requested")
            for s, a, b in self.outages:
                if s == sat and start < b and end > a:
                    out.append(f"{name}: observed on {p.sat_ids[sat]} during its outage")
            if start < now and was.get(task) != (window, start):
                out.append(f"{name}: placed in the past")
        # Observations under way or finished stand, unless this event's outage
        # caught them in progress.
        now_at = {task: (window, start) for task, window, start in after}
        for task, (window, start) in was.items():
            if start >= now:
                continue
            sat, end = int(p.win_sat[window]), start + int(p.task_duration[task])
            lost = any(s == sat and start < b and end > a for s, a, b in struck)
            if not lost and now_at.get(task) != (window, start):
                out.append(f"{p.task_ids[task]}: an observation already started was changed")
        return out

    def objective(self, schedule: Schedule) -> float:
        p, total = self.p, 0.0
        for task, _, start in schedule:
            value = float(p.task_priority[task])
            arrived = self.arrival.get(task)
            if arrived is not None and p.horizon > arrived:
                value *= 1.0 - URGENT_DECAY * (start - arrived) / (p.horizon - arrived)
            total += value
        return total


def check(
    p: Problem, history: History, event: dict, before: Schedule, after: Schedule
) -> list[str]:
    found = history.step(event, before, after)
    found += static_violations(p, after)
    found += [f"EOS-Bench: {v}" for v in eosbench.upstream_violations(p, after)]
    return found


def triples(rows: list) -> Schedule:
    return [(int(t), int(w), int(s)) for t, w, s in rows]


def validate(path: Path) -> dict:
    problems: dict[str, tuple[Problem, list[int]]] = {}
    base: dict[str, Schedule] = {}
    schedules = Counter()
    failures: list[dict] = []
    worst_gap = 0.0
    with gzip.open(path, "rt") as fh:
        for line in fh:
            rec = json.loads(line)
            instance = rec["instance"]
            if instance not in problems:
                problems[instance] = with_urgent_pool(scenarios.load(instance))
            p, pool = problems[instance]
            if "base" in rec:
                base[instance] = triples(rec["base"])
                continue
            # A single-shot record holds one event and one plan; a rolling
            # record holds an episode's events and the plan after each.
            events = rec["events"] if "events" in rec else [rec["event"]]
            plans = rec["plans"] if "plans" in rec else [rec["assignments"]]
            history, before = History(p, pool), base[instance]
            for i, (event, plan) in enumerate(zip(events, plans, strict=True)):
                after = triples(plan)
                schedules[rec["method"]] += 1
                for problem in check(p, history, event, before, after):
                    failures.append(
                        {
                            "instance": instance,
                            "seed": rec["seed"],
                            "method": rec["method"],
                            "event": i,
                            "problem": problem,
                        }
                    )
                before = after
            gap = abs(history.objective(before) - rec["objective"])
            worst_gap = max(worst_gap, gap)
            if gap > EPS * max(1.0, abs(rec["objective"])):
                failures.append(
                    {
                        "instance": instance,
                        "seed": rec["seed"],
                        "method": rec["method"],
                        "problem": f"reported objective {rec['objective']} is off by {gap:g}",
                    }
                )
    return {
        "file": path.name,
        "instances": sorted(problems),
        "schedules_checked": dict(sorted(schedules.items())),
        "schedules_total": sum(schedules.values()),
        "violations": len(failures),
        "largest_objective_gap": worst_gap,
        "failures": failures[:50],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("schedules", type=Path, nargs="+")
    ap.add_argument("--out", type=Path, help="write the reports to this file")
    args = ap.parse_args()
    reports = [validate(path) for path in args.schedules]
    body = json.dumps(reports, indent=2)
    print(body)
    if args.out:
        args.out.write_text(body + "\n")
    sys.exit(1 if any(r["violations"] for r in reports) else 0)


if __name__ == "__main__":
    main()
