"""The service layer on a real instance: snapshots round-trip and replies are sound."""

import json

import pytest

from kepler import eosbench, scenarios, service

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


def _waiting(snap: service.Snapshot) -> list[int]:
    """Tasks the planner knows about but could not schedule."""
    world = service.to_world(snap)
    return world.unscheduled()


def test_raising_a_priority_schedules_the_task_and_says_what_it_cost(start):
    problem, _ = service.scenario(INSTANCE)
    scheduled = 0
    for task in _waiting(start):
        name = problem.task_ids[task]
        reply = service.replan(
            start, {"type": "priority", "time": 3000, "task": name, "priority": 10}
        )
        assert reply.violations == []
        assert reply.snapshot.priorities == {task: 10.0}
        assert reply.objective_after >= reply.objective_before
        # The override travels with the snapshot, so the next replan values the plan the same way.
        assert service.to_world(reply.snapshot).plan.value == pytest.approx(reply.objective_after)
        if not reply.changes:
            continue  # no pass left, or nothing worth less stands in the way
        scheduled += 1
        mine = next(c for c in reply.changes if c.task == name)
        assert mine.kind == "scheduled" and "new priority of 10" in mine.reason
        assert all(name in c.reason for c in reply.changes if c.task != name)
        assert reply.objective_after > reply.objective_before
    assert scheduled > 0


def test_lowering_a_priority_lets_a_waiting_task_take_the_slot_only_if_it_gains(start):
    problem, _ = service.scenario(INSTANCE)
    world = service.to_world(start)
    task = max(world.plan.tasks_after(6000), key=world.plan.prio)
    name = problem.task_ids[task]
    reply = service.replan(
        start, {"type": "priority", "time": 3000, "task": name, "priority": 0.01}
    )

    assert reply.violations == []
    assert reply.objective_before == pytest.approx(
        start_value(start) - world.plan.prio(task) + 0.01
    )
    assert reply.objective_after >= reply.objective_before
    for change in reply.changes:
        assert change.task == name or name in change.reason or "freed" in change.reason


def start_value(snap: service.Snapshot) -> float:
    return service.to_world(snap).plan.value


def test_priority_changes_are_refused_where_they_make_no_sense(start):
    problem, pool = service.scenario(INSTANCE)
    world = service.to_world(start)
    observed = next(t for t in range(problem.n_tasks) if 0 <= world.plan.start[t] < 3000)
    cases = [
        ({"task": problem.task_ids[pool[0]], "priority": 5}, "urgent request"),
        ({"task": problem.task_ids[observed], "priority": 5}, "already been observed"),
        ({"task": problem.task_ids[0], "priority": 0}, "positive"),
        ({"task": "no-such-task", "priority": 5}, "not in"),
    ]
    for body, message in cases:
        with pytest.raises(ValueError, match=message):
            service.replan(start, {"type": "priority", "time": 3000, **body})


def test_validation_replays_exactly_the_satellites_the_repair_touched(start):
    problem, _ = service.scenario(INSTANCE)
    h = problem.hot
    event = {"type": "outage", "time": 9000, "satellites": [problem.sat_ids[3], problem.sat_ids[7]]}
    reply = service.replan(start, event)
    before, after = service.to_world(start).plan, service.to_world(reply.snapshot).plan

    replayed = {h.wsat[w] for _, w, _ in service._retimed(before, after)}
    changed = {
        problem.sat_ids.index(slot.satellite)
        for c in reply.changes
        for slot in (c.before, c.after)
        if slot is not None
    }
    assert replayed == {s for s in changed if after.tasks[s]}
    # Replaying everything finds nothing the partial replay missed.
    assert eosbench.upstream_violations(problem, after.assignments()) == []


def test_a_placement_the_benchmark_rejects_is_reported(start):
    problem, _ = service.scenario(INSTANCE)
    h = problem.hot
    world = service.to_world(start)
    before, plan = world.plan.copy(), world.plan
    # Put a waiting task on top of an observation that is already there.
    task, window = next(
        (t, w)
        for t in world.unscheduled()
        for w in range(h.ptr[t], h.ptr[t + 1])
        if plan._bump(h.wsat[w], h.wstart[w], h.dur[t]) is not None
    )
    plan.add(task, window, h.wstart[window])
    rejected = eosbench.upstream_violations(problem, service._retimed(before, plan))
    assert len(rejected) == 1 and "rejected by EOS-Bench" in rejected[0]
