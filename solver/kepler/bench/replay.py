"""Replay a disruption episode against a running backend and time it.

Events come from the same seeded generator as the offline benchmarks. Each is
posted to the API with an idempotency key; the script then reads back how the
backend handled it and reports event-to-commit latency and the share of that
spent outside the solver.

    python -m kepler.bench.replay --scenario s20_dist1-t096h-12h-1000 --seed 1000
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

import numpy as np

from kepler import service
from kepler.dynamic import Outage, UrgentRequest
from kepler.episodes import sample_episode


def to_json(problem, event) -> dict:
    if isinstance(event, Outage):
        body = {
            "type": "outage",
            "time_s": event.time,
            "satellites": [problem.sat_ids[s] for s in event.satellites],
        }
        if event.until < problem.horizon:
            body["until_s"] = event.until
        return body
    if isinstance(event, UrgentRequest):
        return {
            "type": "urgent",
            "time_s": event.time,
            "tasks": [problem.task_ids[t] for t in event.tasks],
        }
    raise TypeError(event)


def call(method: str, url: str, body: dict | None = None, headers: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def wait_for(base: str, event_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return call("GET", f"{base}/v1/events/{event_id}")
        except urllib.error.HTTPError as err:
            if err.code != 404 or time.monotonic() > deadline:
                raise
            time.sleep(0.005)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="http://localhost:8080")
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--outages", type=int, default=4)
    ap.add_argument("--urgent", type=int, default=12)
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between events")
    args = ap.parse_args()

    problem, pool = service.scenario(args.scenario)
    world = service.to_world(service.initial(args.scenario))
    plan = call("GET", f"{args.base}/v1/scenarios/{args.scenario}/plan")
    events = [
        e
        for e in sample_episode(world, list(pool), args.seed, args.outages, args.urgent)
        if e.time >= plan["now_s"]
    ]
    revealed = set(plan["urgent_revealed"])
    events = [
        e
        for e in events
        if not (isinstance(e, UrgentRequest) and problem.task_ids[e.tasks[0]] in revealed)
    ]
    print(f"{len(events)} events from t={plan['now_s']} s, plan version {plan['version']}")

    ids = []
    for event in events:
        # The id is derived from the episode, so replaying the same episode
        # twice sends the same keys and the backend treats it as a retry.
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{args.scenario}|{args.seed}|{event}"))
        call(
            "POST",
            f"{args.base}/v1/scenarios/{args.scenario}/disruptions",
            to_json(problem, event),
            {"Idempotency-Key": key},
        )
        ids.append(key)
        wait_for(args.base, key)  # one at a time: each event's latency is measured unqueued
        if args.pause:
            time.sleep(args.pause)

    handled = {key: wait_for(args.base, key) for key in ids}
    changes = {
        c["event_id"]: c
        for c in call(
            "GET",
            f"{args.base}/v1/scenarios/{args.scenario}/changes?after={plan['version']}&limit=1000",
        )
    }
    total, overhead, solver = [], [], []
    for key, record in handled.items():
        change = changes.get(key)
        if change is None:
            continue
        ms = (
            1000
            * (
                datetime.fromisoformat(change["committed_at"])
                - datetime.fromisoformat(change["received_at"])
            ).total_seconds()
        )
        total.append(ms)
        solver.append(change["solver_ms"])
        overhead.append(ms - change["solver_ms"])
    outcomes = {}
    for record in handled.values():
        outcomes[record["outcome"]] = outcomes.get(record["outcome"], 0) + 1
    print("outcomes:", outcomes)
    if total:
        for name, xs in (
            ("event to commit", total),
            ("solver", solver),
            ("outside solver", overhead),
        ):
            print(
                f"{name:>16}: p50 {np.percentile(xs, 50):7.1f} ms   p95 {np.percentile(xs, 95):7.1f} ms   max {max(xs):7.1f} ms"
            )
    print("audit:", call("GET", f"{args.base}/v1/scenarios/{args.scenario}/audit/verify"))


if __name__ == "__main__":
    main()
