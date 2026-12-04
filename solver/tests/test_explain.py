import pytest
from test_replanning import disruption, make_world

from kepler.dynamic import apply
from kepler.explain import diff
from kepler.repair import repair


@pytest.mark.parametrize("seed", range(24))
def test_every_change_is_listed_with_a_specific_reason(seed):
    world, pool = make_world(seed)
    before = world.plan.copy()
    event = disruption(world, pool, seed)
    lost = apply(world, event)
    stats = repair(world, lost)

    changes = diff(before, world.plan, event, lost, stats.displaced_by)

    changed = {
        world.problem.task_ids[t]
        for t in range(world.problem.n_tasks)
        if (before.window[t], before.start[t]) != (world.plan.window[t], world.plan.start[t])
    }
    assert {c.task for c in changes} == changed
    # The repair accounts for everything it does: nothing falls through to the generic reason.
    assert all(c.reason != "re-optimised" for c in changes)
    for c in changes:
        assert (c.kind == "scheduled") == (c.before is None)
        assert (c.kind == "dropped") == (c.after is None and c.before is not None)


def test_diff_is_empty_when_nothing_changes():
    world, pool = make_world(1)
    event = disruption(world, pool, 1)
    assert diff(world.plan, world.plan.copy(), event, []) == []
