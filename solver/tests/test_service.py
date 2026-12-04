"""The service layer on a real instance: snapshots round-trip and replies are sound."""

import json

import pytest

from kepler import scenarios, service

pytestmark = pytest.mark.skipif(
    not scenarios.available("dev", "S"), reason="tier S data not fetched (make data)"
)

INSTANCE = "s20_dist0-t000h-12h-500"


@pytest.fixture(scope="module")
def start() -> service.Snapshot:
    return service.initial(INSTANCE)


def test_snapshot_round_trips_through_json(start):
    again = service.Snapshot(**json.loads(json.dumps(start.__dict__)))
    assert service.to_snapshot(service.to_world(again), INSTANCE, 0) == start


def test_outage_reply_explains_every_change_and_is_valid(start):
    problem, _ = service.scenario(INSTANCE)
    event = {"type": "outage", "time": 9000, "satellites": [problem.sat_ids[3], problem.sat_ids[7]]}
    reply = service.replan(start, event)

    assert reply.violations == []
    assert reply.base_version == 0 and reply.snapshot.version == 1
    assert reply.snapshot.now == 9000
    assert reply.objective_after >= reply.objective_before
    assert reply.changes and all(c.reason for c in reply.changes)
    assert all(problem.sat_ids[3] in c.reason or "room for" in c.reason or "freed" in c.reason
               or "displaced" in c.reason for c in reply.changes)  # fmt: skip
    json.dumps(reply.to_dict())  # the reply must serialise as is


def test_replies_chain_and_reject_events_from_the_past(start):
    problem, pool = service.scenario(INSTANCE)
    first = service.replan(
        start, {"type": "urgent", "time": 6000, "tasks": [problem.task_ids[pool[0]]]}
    )
    second = service.replan(
        first.snapshot, {"type": "outage", "time": 12000, "satellites": [problem.sat_ids[0]]}
    )
    assert second.snapshot.version == 2 and second.violations == []

    with pytest.raises(ValueError, match="older than"):
        service.replan(
            second.snapshot, {"type": "outage", "time": 100, "satellites": [problem.sat_ids[1]]}
        )
    with pytest.raises(ValueError, match="not unrevealed"):
        service.replan(
            first.snapshot, {"type": "urgent", "time": 7000, "tasks": [problem.task_ids[pool[0]]]}
        )


def test_fleet_state_reflects_outages(start):
    problem, _ = service.scenario(INSTANCE)
    reply = service.replan(
        start, {"type": "outage", "time": 9000, "satellites": [problem.sat_ids[3]], "until": 15000}
    )
    rows = {r["satellite"]: r for r in service.fleet_state(reply.snapshot)}
    assert rows[problem.sat_ids[3]]["state"] == "outage"
    assert rows[problem.sat_ids[3]]["outage_until"] == 15000
    assert rows[problem.sat_ids[4]]["state"] == "nominal"
    assert all(r["power_margin"] is None or 0.0 <= r["power_margin"] <= 1.0 for r in rows.values())
