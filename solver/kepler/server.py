"""gRPC front end of the solver service.

    python -m kepler.server --port 50051 --metrics-port 9102

Thin by design: every handler converts messages, calls kepler.service and
converts back. Tracing switches on when OTEL_EXPORTER_OTLP_ENDPOINT is set.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
from concurrent import futures

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from prometheus_client import Counter, Histogram, start_http_server

from kepler import service
from kepler.gen import solver_pb2 as pb
from kepler.gen import solver_pb2_grpc

log = logging.getLogger("kepler.solver")

REPLANS = Counter(
    "kepler_solver_replans_total", "Replan requests handled", ["scenario", "event", "outcome"]
)
SOLVE_SECONDS = Histogram(
    "kepler_solver_repair_seconds",
    "Time spent applying an event and repairing the plan",
    ["scenario"],
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)
REQUEST_SECONDS = Histogram(
    "kepler_solver_request_seconds",
    "Whole request, including snapshot decoding and validation",
    ["method"],
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)


def snapshot_from_pb(msg: pb.Snapshot) -> service.Snapshot:
    return service.Snapshot(
        scenario=msg.scenario,
        version=msg.version,
        now=msg.now_s,
        tasks=list(msg.tasks),
        windows=list(msg.windows),
        starts=list(msg.starts),
        outages=[(o.satellite, o.from_s, o.until_s) for o in msg.outages],
        arrivals=dict(msg.arrivals),
        clouded=list(msg.clouded),
        derated=[(d.satellite, d.first_orbit, d.factor) for d in msg.derated],
        priorities=dict(msg.priorities),
    )


def snapshot_to_pb(snap: service.Snapshot) -> pb.Snapshot:
    h = service.scenario(snap.scenario)[0].hot
    return pb.Snapshot(
        satellites=[h.wsat[w] for w in snap.windows],
        ends=[s + h.dur[t] for t, s in zip(snap.tasks, snap.starts)],
        scenario=snap.scenario,
        version=snap.version,
        now_s=snap.now,
        tasks=snap.tasks,
        windows=snap.windows,
        starts=snap.starts,
        outages=[pb.OutageSpan(satellite=s, from_s=a, until_s=b) for s, a, b in snap.outages],
        arrivals=snap.arrivals,
        clouded=snap.clouded,
        derated=[pb.Derating(satellite=s, first_orbit=o, factor=f) for s, o, f in snap.derated],
        priorities=snap.priorities,
    )


def event_to_dict(event: pb.Event) -> dict:
    kind = event.WhichOneof("kind")
    data: dict = {"time": event.time_s}
    if kind == "outage":
        data |= {"type": "outage", "satellites": list(event.outage.satellites)}
        if event.outage.until_s:
            data["until"] = event.outage.until_s
    elif kind == "urgent":
        data |= {"type": "urgent", "tasks": list(event.urgent.tasks)}
    elif kind == "cloud":
        data |= {"type": "cloud", "windows": list(event.cloud.windows)}
    elif kind == "degradation":
        data |= {
            "type": "degradation",
            "satellite": event.degradation.satellite,
            "factor": event.degradation.factor,
        }
    elif kind == "priority":
        data |= {
            "type": "priority",
            "task": event.priority.task,
            "priority": event.priority.priority,
        }
    else:
        raise ValueError("event has no kind set")
    return data


def _slot(slot: service.Change | None) -> pb.Slot | None:
    return (
        None
        if slot is None
        else pb.Slot(satellite=slot.satellite, start_s=slot.start, end_s=slot.end)
    )


class Solver(solver_pb2_grpc.SolverServicer):
    def Describe(self, request: pb.DescribeRequest, context: grpc.ServicerContext) -> pb.Scenario:
        problem, pool = _scenario(request.scenario, context)
        urgent = set(pool)
        h = problem.hot
        satellites = []
        for i, sat in enumerate(problem.satellites):
            orbit = sat.get("orbital_params") or {}
            satellites.append(
                pb.Satellite(
                    id=sat["id"],
                    agile=h.agile[i],
                    semi_major_axis_km=orbit.get("semi_major_axis_km", 0.0),
                    eccentricity=orbit.get("eccentricity", 0.0),
                    inclination_deg=orbit.get("inclination_deg", 0.0),
                    raan_deg=orbit.get("right_ascension_of_ascending_node_deg", 0.0),
                    arg_perigee_deg=orbit.get("argument_of_perigee_deg", 0.0),
                    mean_anomaly_deg=orbit.get("mean_anomaly_deg", 0.0),
                )
            )
        tasks = [
            pb.Task(
                id=tid,
                latitude=float(problem.task_lat[t]),
                longitude=float(problem.task_lon[t]),
                priority=h.prio[t],
                duration_s=h.dur[t],
                urgent_pool=t in urgent,
                windows=h.ptr[t + 1] - h.ptr[t],
            )
            for t, tid in enumerate(problem.task_ids)
        ]
        return pb.Scenario(
            id=request.scenario,
            epoch=problem.epoch,
            horizon_s=problem.horizon,
            satellites=satellites,
            tasks=tasks,
        )

    def Initial(self, request: pb.InitialRequest, context: grpc.ServicerContext) -> pb.Snapshot:
        _scenario(request.scenario, context)
        return snapshot_to_pb(service.initial(request.scenario))

    def Replan(self, request: pb.ReplanRequest, context: grpc.ServicerContext) -> pb.ReplanReply:
        scenario = request.snapshot.scenario
        kind = request.event.WhichOneof("kind") or "unknown"
        _scenario(scenario, context)
        with REQUEST_SECONDS.labels("Replan").time():
            try:
                reply = service.replan(
                    snapshot_from_pb(request.snapshot),
                    event_to_dict(request.event),
                    check=request.validate,
                )
            except ValueError as err:
                REPLANS.labels(scenario, kind, "rejected").inc()
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(err))
        SOLVE_SECONDS.labels(scenario).observe(reply.solver_ms / 1000)
        REPLANS.labels(scenario, kind, "violations" if reply.violations else "ok").inc()
        return pb.ReplanReply(
            snapshot=snapshot_to_pb(reply.snapshot),
            base_version=reply.base_version,
            event=reply.event,
            changes=[
                pb.Change(
                    task=c.task,
                    kind=c.kind,
                    before=_slot(c.before),
                    after=_slot(c.after),
                    reason=c.reason,
                )
                for c in reply.changes
            ],
            objective_before=reply.objective_before,
            objective_after=reply.objective_after,
            solver_ms=reply.solver_ms,
            violations=reply.violations,
        )

    def FleetState(self, request: pb.Snapshot, context: grpc.ServicerContext) -> pb.FleetStateReply:
        _scenario(request.scenario, context)
        with REQUEST_SECONDS.labels("FleetState").time():
            rows = service.fleet_state(snapshot_from_pb(request))
        return pb.FleetStateReply(
            satellites=[
                pb.SatelliteState(
                    satellite=r["satellite"],
                    state=r["state"],
                    outage_until_s=r["outage_until"],
                    orbit=r["orbit"],
                    power_margin=r["power_margin"],
                    storage_margin=r["storage_margin"],
                    observations_ahead=r["observations_ahead"],
                    next_observation_s=r["next_observation"],
                    next_pass_s=r["next_pass"],
                )
                for r in rows
            ]
        )


def _scenario(scenario_id: str, context: grpc.ServicerContext):
    try:
        return service.scenario(scenario_id)
    except (StopIteration, FileNotFoundError):
        context.abort(grpc.StatusCode.NOT_FOUND, f"unknown scenario {scenario_id!r}")


def _tracing_interceptors() -> list:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return []
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.grpc import server_interceptor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": "kepler-solver"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return [server_interceptor()]


def build_server(port: int, workers: int = 4) -> tuple[grpc.Server, int]:
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=workers), interceptors=_tracing_interceptors()
    )
    solver_pb2_grpc.add_SolverServicer_to_server(Solver(), server)
    probe = health.HealthServicer()
    probe.set("", health_pb2.HealthCheckResponse.SERVING)
    health_pb2_grpc.add_HealthServicer_to_server(probe, server)
    return server, server.add_insecure_port(f"[::]:{port}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=50051)
    ap.add_argument("--metrics-port", type=int, default=9102)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--preload", nargs="*", default=[], help="scenario ids to load before serving")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    for scenario_id in args.preload:
        service.initial(scenario_id)
        log.info("loaded %s", scenario_id)
    start_http_server(args.metrics_port)
    server, port = build_server(args.port, args.workers)
    server.start()
    log.info("solver listening on :%d, metrics on :%d", port, args.metrics_port)
    signal.signal(signal.SIGTERM, lambda *_: server.stop(grace=5))
    server.wait_for_termination()


if __name__ == "__main__":
    main()
