import random

import numpy as np
import pytest

from kepler import eosbench
from kepler.problem import Problem, build_problem

BUNDLED = eosbench.UPSTREAM_DIR / "docs" / "Scenario_S1_Sats20_M500_T0.5d_dist0.json"


@pytest.fixture(scope="session")
def bundled_problem() -> Problem:
    """The 20-satellite, 500-task scenario that ships with EOS-Bench."""
    return eosbench.convert_scenario(BUNDLED)


@pytest.fixture(scope="session")
def bundled_upstream():
    """The same scenario loaded by EOS-Bench itself, attitude samples included."""
    return eosbench.upstream().loader.load_scheduling_problem_from_json(BUNDLED)


def synthetic_problem(seed: int, n_sats: int = 3, n_tasks: int = 30, agile: bool = True) -> Problem:
    """Small random instance with heavy window overlap and tight orbit caps."""
    rng = random.Random(seed)
    satellites = [
        {
            "id": f"S{i}",
            "maneuverability_capability": {
                "maneuverability_type": "agile" if agile else "non_agile"
            },
            "satellite_specs": {"max_power_W": 150.0, "max_data_storage_GB": 1000.0},
            "observation_capability": {
                "sensors": [
                    {"sensor_id": f"S{i}_cam", "power_consumption_W": 50.0, "data_rate_Mbps": 0.1}
                ]
            },
        }
        for i in range(n_sats)
    ]
    tasks = [
        {
            "id": f"T{i}",
            "priority": float(rng.randint(1, 10)),
            "duration": rng.randint(5, 15),
            "lat": 0.0,
            "lon": 0.0,
        }
        for i in range(n_tasks)
    ]
    windows = []
    for t in range(n_tasks):
        for _ in range(rng.randint(1, 4)):
            start = rng.randint(0, 560)
            windows.append(
                (t, rng.randrange(n_sats), start, start + rng.randint(5, 40), start // 200)
            )
    return build_problem(
        scenario_id=f"synthetic-{seed}",
        epoch="2025-01-01T00:00:00",
        horizon=600,
        step=1,
        satellites=satellites,
        tasks=tasks,
        windows=windows,
    )


def as_non_agile(problem: Problem) -> Problem:
    from dataclasses import replace

    from kepler.problem import NON_AGILE_TRANSITION_S

    n = problem.n_sats
    return replace(
        problem, sat_agile=np.zeros(n, dtype=bool), sat_tau=np.full(n, NON_AGILE_TRANSITION_S)
    )
