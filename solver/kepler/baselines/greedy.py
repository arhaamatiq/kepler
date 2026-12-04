"""Greedy repair: drop what the disruption broke, then insert by priority."""

from __future__ import annotations

from kepler.construct import greedy_insert
from kepler.dynamic import World


def greedy_repair(world: World, pending: list[int]) -> None:
    greedy_insert(world.plan, pending, not_before=world.now)
