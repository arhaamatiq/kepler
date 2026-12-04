"""The gRPC surface, exercised in-process against a real instance."""

import grpc
import pytest

from kepler import scenarios
from kepler.gen import solver_pb2 as pb
from kepler.gen import solver_pb2_grpc
from kepler.server import build_server

pytestmark = pytest.mark.skipif(
    not scenarios.available("dev", "S"), reason="tier S data not fetched (make data)"
)

INSTANCE = "s20_dist0-t000h-12h-500"


@pytest.fixture(scope="module")
def stub():
    server, port = build_server(0, workers=2)
    server.start()
    with grpc.insecure_channel(f"localhost:{port}") as channel:
        yield solver_pb2_grpc.SolverStub(channel)
    server.stop(None)


def test_describe_lists_fleet_and_tasks(stub):
    scenario = stub.Describe(pb.DescribeRequest(scenario=INSTANCE))
    assert len(scenario.satellites) == 20 and len(scenario.tasks) == 500
    assert scenario.horizon_s == 12 * 3600
    assert sum(t.urgent_pool for t in scenario.tasks) == 25
    assert all(s.semi_major_axis_km > 6378 for s in scenario.satellites)


def test_replan_round_trip_commits_to_the_next_version(stub):
    scenario = stub.Describe(pb.DescribeRequest(scenario=INSTANCE))
    start = stub.Initial(pb.InitialRequest(scenario=INSTANCE))
    busiest = max(stub.FleetState(start).satellites, key=lambda s: s.observations_ahead).satellite
    event = pb.Event(id="e-1", time_s=3000, outage=pb.Outage(satellites=[busiest]))
    reply = stub.Replan(pb.ReplanRequest(snapshot=start, event=event, validate=True))

    assert reply.base_version == start.version and reply.snapshot.version == start.version + 1
    assert len(reply.snapshot.satellites) == len(reply.snapshot.ends) == len(reply.snapshot.tasks)
    assert not reply.violations
    assert reply.changes and all(c.reason for c in reply.changes)
    assert all(c.HasField("before") for c in reply.changes if c.kind != "scheduled")

    fleet = stub.FleetState(reply.snapshot)
    down = [s for s in fleet.satellites if s.state == "outage"]
    assert [s.satellite for s in down] == [busiest]
    assert down[0].outage_until_s == scenario.horizon_s and down[0].observations_ahead == 0


def test_errors_map_to_grpc_status_codes(stub):
    with pytest.raises(grpc.RpcError) as err:
        stub.Describe(pb.DescribeRequest(scenario="no-such-scenario"))
    assert err.value.code() == grpc.StatusCode.NOT_FOUND

    start = stub.Initial(pb.InitialRequest(scenario=INSTANCE))
    late = pb.Snapshot()
    late.CopyFrom(start)
    late.now_s = 20000
    with pytest.raises(grpc.RpcError) as err:
        stub.Replan(
            pb.ReplanRequest(
                snapshot=late, event=pb.Event(time_s=100, outage=pb.Outage(satellites=["x"]))
            )
        )
    assert err.value.code() == grpc.StatusCode.INVALID_ARGUMENT
