# Kepler

Real-time replanning for Earth-observation satellite constellations.

An observation plan is built once and then reality intervenes: a satellite
drops out, a wildfire has to be imaged on the next pass, a degraded power bus
halves what one spacecraft can do in an orbit. Kepler keeps the plan live. It
repairs only what a disruption touched, in milliseconds, never breaks a
constraint, commits each new plan exactly once, and records why every
observation moved.

![The console repairing a plan after an urgent request and a satellite loss](docs/img/demo.gif)

<sub>An urgent request arrives, then the busiest satellite is lost. Each time
the plan is repaired and committed in well under a second, and the panel on the
right lists every observation that moved and why. Full run:
[docs/media/demo.mp4](docs/media/demo.mp4).</sub>

It is built on [EOS-Bench](https://github.com/Ethan19YQ/EOS-Bench), a benchmark
for Earth-observation scheduling, and judged by that benchmark's own constraint
model. EOS-Bench plans once for a fully known horizon; Kepler adds what happens
after.

## Results

The first six rows are measured on held-out scenarios that played no part in
development: 18 instances cut from the last three days of EOS-Bench's released
20-satellite data (500 to 1,000 targets, 6 to 12 hours), three seeded sets
of disruptions each. The last four are the running system under load and
under faults. Targets were fixed before the solver existed and are in
[docs/metrics.md](docs/metrics.md).

| | Result | Target |
| --- | --- | --- |
| Replan time, 486 disruptions | 2.2 ms median, **48.7 ms p95** | ≤ 250 ms |
| Against a full re-solve (HiGHS MIP, optimal on 158 of 162) | **99.67%** of its value, **4,987x** faster at the median | ≥ 95%, ≥ 10x |
| Against ALNS restarted from the current plan | ALNS takes **34x** longer to reach the same value (median; 91x when something has to move) | faster at equal value |
| Untouched assignments left unchanged | **97.0%** (ALNS 86.2%, full re-solve 15.6%) | ≥ 90% |
| Urgent requests observed on their first feasible pass | **97.5%** | ≥ 90% |
| Constraint violations, replayed through EOS-Bench's model | **0** | 0 |
| Event received to plan committed, outside the solver, at 10 events a second | 18 ms median, **43 ms p95** | ≤ 250 ms |
| Backlog after 10 minutes at 10 events a second | never above 4 events, **0** when the burst ended | 0 within 60 s |
| Plan change reaching a stream client | 7 ms median, 15 ms p95 | < 1 s |
| Lost or duplicated plan commits across 1,000 injected crashes | **0 lost, 0 duplicated** over 1,562 events | 0 |

![Replan time and value kept](docs/img/time_vs_value_s.png)

Four things the table does not flatter:

- **Warm-started ALNS is a strong baseline once it is tuned and fixed.** Given
  two seconds or more it ends 0.06% *above* the repair on average, and it
  reaches the repair's value first in 1% of contested cases. What the repair
  buys is the same value 34 times sooner, with a plan that barely moves.
- **Value differences vanish on larger, lightly loaded fleets.** The released
  dataset is only contended up to 20 satellites. On held-out 100-satellite
  scenarios generated with the benchmark's own code, the repair and ALNS
  reach the same value (100.00%), and the comparison is latency and stability
  alone: 10.9 ms p95, 99.6% of untouched assignments kept against 87.0% for
  ALNS, which takes at least 162x longer where something has to move.
- **At 500 and 1,000 satellites the repair is fast and not needed.** One
  held-out scenario each, 90 disruptions: p95 replan time is 1.3 and 1.8 ms,
  the value is within 0.002% of a full re-solve's optimum in every case, and
  3,220 saved schedules pass an independent constraint check with no
  violations. But the plans are nearly empty. Plain greedy insertion ends
  where the repair does in 85 and 89 of the 90, ALNS reaches the same value
  3.0x and 4.4x later at the median and sooner in 10 and 5 cases, and the
  p95 grows by half from 500 to 1,000 satellites. These tiers show that
  latency holds at fleet scale, nothing more.
- **On full plans at that scale the repair still beats the baselines and
  stops being real-time.** The same windows, with one observation per
  satellite per orbit and two or four requests per site, fill about 90% of
  the fleet's observation slots. Over 90 mass disruptions at each size (10
  to 50% of the fleet lost, or bursts of up to 50 urgent requests) the
  repair ends 12% and 8% above greedy insertion and level with or above ALNS
  (100.1% and 100.8% of what ALNS holds when its allowance ends), and at 500
  satellites ALNS needs at least 22x longer to match it. But the repair
  takes 1.0 s at the median and 4.5 s at p95 with 500 satellites, 7 s and
  42 s with 1,000, keeps 88% and 89% of untouched assignments where the
  target is 90%, and serves 44% and 39% of those urgent requests on their
  first feasible pass. Ordinary events on the same plans, one or two
  satellites or a single request, replan in 79 and 223 ms at p95 and realise
  2% more value than ALNS given a second each. The cause of the slow cases
  is known and not fixed: [docs/metrics.md](docs/metrics.md).

Schedules from every held-out tier were saved and checked independently of
the solvers, by EOS-Bench's model and by the rules written out again from
the raw scenario data: 11,408 schedules across six tiers, no violations. The
20- and 100-satellite tiers were run a second time to save theirs, and the
repair's results reproduced exactly; the full re-solve's 162 schedules on 20
satellites were not part of that and are checked only inside the original
run.

The crash figure comes from `backend/cmd/chaos`: the real backend and solver
run as child processes against real Kafka and Postgres while a client streams
disruptions and retries with idempotency keys. The harness sent SIGKILL to the
backend 800 times and to the solver 180 times, and restarted the broker 20
times, in 20 minutes. Afterwards every one of the 1,562 events had been handled
exactly once (1,446 committed, 116 correctly rejected), plan versions were
contiguous, the audit chain verified, and all 1,446 versions had been announced
on Kafka, 63 of them more than once, which consumers are built to ignore.

The burst figures are from `backend/cmd/burst` on the 100-satellite scenario.
The first run of that test failed: the backlog reached 1,947 events and took
453 s to clear, because every event was validated by replaying the whole
plan. Validation now covers only the satellites a repair retimed, which is
what the numbers above measure; [docs/design.md](docs/design.md) has the
reasoning and both reports are in `results/burst`.

Over a rolling 12-hour episode of sixteen outages and urgent requests, each
method carrying its own plan forward, the repair realises the same value as
ALNS given a full second per event (4,548.6 against 4,548.3 over 36 episodes)
while spending 3.3 ms at the 95th percentile.

![Plan stability by severity](docs/img/stability_vs_severity_s.png)

## How it works

```mermaid
flowchart LR
  ops([operators, telemetry]) -->|REST| api
  console([console]) <-->|REST, server-sent events| api
  subgraph backend [backend, Go]
    api[API] -->|produce| dis[(Kafka: disruptions)]
    dis --> coord[coordinator]
    coord -->|one transaction| pg[(Postgres: plan, versions, audit chain, outbox, offsets)]
    pg --> relay[outbox relay] --> chg[(Kafka: plan changes)] --> hub[stream hub] --> api
  end
  coord <-->|gRPC| solver[solver, Python]
```

**Repair.** After a disruption only the tasks that lost their slot, or have
just been revealed, need attention. The solver places each directly if it can;
otherwise it evicts up to two blocking observations, takes the slot and
re-places the evicted ones; an evicted task with nowhere to go gets the same
treatment, up to three links from the original disruption. A move is accepted
only if the objective strictly rises, so the search terminates and nothing
moves without a reason. Feasibility checks are a binary search per satellite,
where EOS-Bench scans the whole schedule.

**Exactly-once commits.** The coordinator reads a disruption from Kafka, asks
the solver for a repaired plan, and commits the plan, its version record, an
audit entry, an outbox message and the Kafka offset in one Postgres
transaction. After a crash it resumes from the offset in the database, not
Kafka's. An event that arrives twice is recognised by its idempotency key. A
result computed from a plan that has since moved is discarded and recomputed.

![Console after a satellite loss](docs/img/console.png)

**Audit.** Every handled event appends an entry, hash-chained to the one
before it, holding the event, the diff and the stated reason for each change.
The table refuses updates and deletes; `kepler verify-audit` recomputes the
chain.

**Operator assistant.** An operator can ask a language model why the plan
changed or have it prepare a priority change or an urgent request. The model
is an agent with four tools, served over the Model Context Protocol (MCP), and
it reaches them only through [AgentGate](https://github.com/arhaamatiq/agentgate),
a policy gateway that checks every call. Its tools can read and can file
proposals; they cannot change the plan. A proposal carries the solver's
preview of what would move, and takes effect only when a person confirms it
in the console, as an ordinary event through the same pipeline. The assistant
is built and tested without a model in the loop; its evaluation on the 244
held-out requests in `evals/agent` has not been run yet.

More in [docs/design.md](docs/design.md), including what was considered instead.

## Engineering

- **Backend, Go.** REST API and a server-sent event stream; an event-driven
  core on Kafka, with disruptions and telemetry in and plan changes out;
  worker pools with backpressure at ingest, in the coordinator and in
  telemetry; gRPC to the solver; PostgreSQL as the plan of record.
- **Solver, Python.** Real-time scheduling by local repair, with the
  optimization baselines it is measured against: tuned ALNS, an exact MIP on
  HiGHS, greedy and D-NSS-style repair.
- **Console, React and TypeScript.** CesiumJS globe, fleet readiness, live
  plan diffs, the audit trail and proposal review.
- **LLM integration.** The assistant's loop runs in the backend on the
  Anthropic API; its tools are an MCP server in the same binary, on a listener
  that only the gateway can reach.
- **Operations.** Docker Compose for one machine; Kubernetes manifests
  (kustomize) for a cluster, deployed and smoke-tested on kind; Prometheus
  metrics from both services; OpenTelemetry traces that follow one disruption
  from the HTTP request, across Kafka, through the solver and into the commit.
- **Testing and CI.** Unit, property and equivalence tests for the solver;
  Kafka and Postgres integration tests for the backend; a gate that fails a
  change which makes replanning slower or worse by more than 5%; all wired
  into a GitHub Actions workflow together with the kind deployment.
- **Reliability under faults.** The chaos and burst harnesses under
  `backend/cmd` drive the real services and produce the numbers above.

## Run it

```bash
make setup    # submodule and Python environment
make test     # unit, property and equivalence tests
docker compose up -d --build
```

The console is at http://localhost:5173, the API at http://localhost:8080,
Prometheus at http://localhost:9090 and Jaeger at http://localhost:16686.

The assistant is a separate overlay, because it needs model API keys
(`.env.example` lists them):

```bash
docker compose -f docker-compose.yml -f docker-compose.agent.yml up -d --build
```

To reproduce the held-out numbers (about 45 minutes; the MIP comparison adds
two hours):

```bash
make bench TIERS=S
```

Scenario data is committed in compact form under `scenarios/data`, so nothing
is downloaded.

## What is in the repository

| Path | |
| --- | --- |
| `solver/` | Python: scenario model, repair solver, baselines, disruption track, benchmarks, gRPC service |
| `backend/` | Go: API, coordinator, Kafka plumbing, Postgres store, audit chain, assistant and its tools, chaos and burst harnesses |
| `console/` | React, TypeScript and CesiumJS mission-control view |
| `proto/` | the gRPC contract between backend and solver |
| `scenarios/` | frozen development and held-out instances |
| `evals/` | golden requests and fixture for evaluating the assistant |
| `deploy/` | Kubernetes manifests, Prometheus configuration, the assistant's gateway policy |
| `results/` | raw benchmark rows behind every number above |
| `third_party/eos-bench` | the benchmark, pinned as a submodule |

## Findings about EOS-Bench

Working against the benchmark's released code turned up four things, described
in [docs/design.md](docs/design.md): agile slew time is constant because of a
key mismatch, scenario generation depends on the wall clock, the ALNS baseline
cannot improve a loaded plan, and the released data stops being contended above
20 satellites.

## Credits

- EOS-Bench: Yin et al., "EOS-Bench: A Comprehensive Benchmark for Earth
  Observation Satellite Scheduling", 2026 ([arXiv:2604.25782](https://arxiv.org/abs/2604.25782)).
  Code MIT, scenario data CC BY 4.0.
- The D-NSS-style baseline follows the repair-then-stochastic-search idea of
  Zilberstein and Chien, "Large-Scale Continual Scheduling and Execution for
  Dynamic Distributed Satellite Constellation Observation Allocation", AAMAS 2026.
- Visibility windows and ground tracks are computed with [Orekit](https://www.orekit.org/).
  The exact baseline is solved with [HiGHS](https://highs.dev/).

## License

MIT. See [LICENSE](LICENSE).
