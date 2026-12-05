<h1 align="center">Kepler</h1>

<p align="center">
  <b>Real-time replanning for Earth-observation satellite constellations.</b><br>
  A satellite drops out. A wildfire has to be imaged on the next pass.<br>
  Kepler repairs the plan in milliseconds, commits it exactly once, and records why every observation moved.
</p>

<p align="center">
  <a href="https://github.com/arhaamatiq/kepler/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/arhaamatiq/kepler/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Go" src="https://img.shields.io/badge/Go-00ADD8?logo=go&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white">
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white">
  <img alt="Kafka" src="https://img.shields.io/badge/Kafka-231F20?logo=apachekafka&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white">
  <img alt="Kubernetes" src="https://img.shields.io/badge/Kubernetes-326CE5?logo=kubernetes&logoColor=white">
  <img alt="MIT license" src="https://img.shields.io/badge/license-MIT-555">
</p>

<p align="center">
  <img src="docs/img/demo.webp" width="900" alt="The console repairing a plan after an urgent request and the loss of a satellite">
</p>

<p align="center">
  <sub>An urgent request arrives, then the busiest satellite is lost. The plan is repaired and committed, and every move is listed with its reason.
  <a href="docs/media/demo.mp4">Full run (MP4)</a></sub>
</p>

<p align="center">
  <a href="#performance">Performance</a> ·
  <a href="#the-console">Console</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#run-it">Run it</a> ·
  <a href="docs/design.md">Design notes</a> ·
  <a href="docs/metrics.md">Full metrics</a>
</p>

## Highlights

<table>
  <tr>
    <td align="center" width="33%"><h3>48.7 ms</h3>p95 to replan a 20-satellite fleet,<br>486 held-out disruptions</td>
    <td align="center" width="33%"><h3>4,987×</h3>faster than a full re-solve (median),<br>keeping 99.67% of its value</td>
    <td align="center" width="33%"><h3>148 ms</h3>p95 at 1,000 satellites,<br>mass failures on a 91%-full plan</td>
  </tr>
  <tr>
    <td align="center"><h3>0</h3>constraint violations in 12,646<br>independently checked schedules</td>
    <td align="center"><h3>0</h3>lost or duplicated commits<br>across 1,000 injected crashes</td>
    <td align="center"><h3>43 ms</h3>p95 from event to committed plan<br>at 10 events a second, solver aside</td>
  </tr>
</table>

Built end to end: a **Go** event-driven backend on **Kafka** and **PostgreSQL**,
a **Python** optimization core with its baselines, a **React/CesiumJS** mission
console, an **LLM operator agent** behind a policy gateway, and **Kubernetes**
manifests with metrics, tracing, chaos and load harnesses.

## What it does

- **Repairs only what broke.** A local search places lost work, evicts up to two
  observations when that is a net gain, and leaves everything else where it was.
  On the 20-satellite benchmark 97% of untouched assignments stay put.
- **Commits exactly once.** Plan, version, audit entry, outgoing message and
  Kafka offset are written in one Postgres transaction.
- **Explains every change.** Each event appends to a hash-chained audit trail
  with the diff and a stated reason for each move.
- **Lets a model propose, never act.** The operator assistant can read the fleet
  and file proposals. A person confirms them. On 244 held-out requests it was
  right on 233 (95.5%), filed nothing it was not asked for and never moved the plan.

## The console

A fleet of 100 satellites and 2,000 targets, live: readiness, every disruption,
and what each one changed.

![Mission console after losing satellites](docs/img/console.png)

<table>
  <tr>
    <th width="50%">Every move, with its reason</th>
    <th width="50%">A hash-chained audit trail</th>
  </tr>
  <tr>
    <td><img src="docs/img/plan-change.png" alt="Plan change panel listing moved observations and why"></td>
    <td><img src="docs/img/audit-trail.png" alt="Audit trail panel with the chain verified"></td>
  </tr>
</table>

One disruption, traced from the HTTP request, through Kafka, into the solver and
back to the commit:

![Jaeger trace of a disruption across the backend and the solver](docs/img/trace.png)

## Performance

All solver numbers are from held-out scenarios that played no part in
development. Targets were fixed before the solver existed.

### Against the alternatives

20 satellites, 18 instances cut from [EOS-Bench](https://github.com/Ethan19YQ/EOS-Bench)'s
released data, 486 disruptions:

| | Kepler repair | Tuned ALNS, restarted from the plan | Full re-solve (HiGHS MIP) |
| --- | --- | --- | --- |
| Time | **2.2 ms** median, 48.7 ms p95 | 34× longer to reach the same value (median) | 4,987× longer (median) |
| Value, relative to the re-solve | 99.67% | ends 0.06% above the repair, given 2 s or more | 100% (optimal on 158 of 162) |
| Untouched assignments left in place | **97.0%** | 86.2% | 15.6% |

Urgent requests are observed on their first feasible pass 97.5% of the time. Over
36 rolling episodes of 16 disruptions, the repair realises as much value as ALNS
given a full second per event (4,548.6 against 4,548.3), at 3.3 ms p95.

![Replan time against value kept, log scale](docs/img/time_vs_value_s.png)

### From 20 to 1,000 satellites

| Satellites | Plan | Replan time, p95 |
| --- | --- | --- |
| 20 | contended, as released | 48.7 ms |
| 100 | lightly loaded | 10.9 ms |
| 500 / 1,000 | lightly loaded | 1.3 ms / 1.8 ms |
| 500 / 1,000 | 89% / 91% full, up to half the fleet lost | **33 ms / 148 ms** (142 / 350 ms on a heavily loaded machine) |

On a full plan nearly every candidate move is hopeless, so the search bounds
each one and skips those that cannot win. Timed side by side with the search it
replaced, in one process on the same 180 held-out disruptions, the p95 CPU time
fell **57×** at 500 satellites and **139×** at 1,000, with every schedule
identical. A test holds the two searches equal.

### Full plans, against every baseline

180 mass disruptions (10-50% of the fleet lost, or bursts of up to 50 urgent
requests) on the 500- and 1,000-satellite full plans, all methods timed in the
same process:

| | Kepler repair | Tuned ALNS, given 100× the repair's time | MIP, 30 s cap (18 disruptions) | D-NSS style | Greedy |
| --- | --- | --- | --- | --- | --- |
| Reached the repair's value | | in 1 of 180 | in 0 of 18 | in 0 of 180 | in 0 of 180 |
| Value when the repair finished | 100% | 91-93% on average | | | |
| Value at the end of its own run | 100% | 98.3-98.9% on average | 91-93% | 97.8-98.4% | 90.9-93.0% |
| Untouched assignments left in place | **88-89%** | 63-67% | 100% (its greedy start) | 75-76% | 100% |

Over rolling episodes on those plans the repair realises 2% more value than ALNS
given a full second per event.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/pruning_dark.png">
  <img alt="CPU time to replan 1,000 satellites before and after pruning the search" src="docs/img/pruning_light.png">
</picture>

### The running system

| Test | Result |
| --- | --- |
| 10 events a second for 10 minutes | backlog never above 4 events, 0 at the end |
| Event received to plan committed, outside the solver | 18 ms median, 43 ms p95 |
| Plan change reaching a stream client | 7 ms median, 15 ms p95 |
| 800 backend kills, 180 solver kills, 20 broker restarts | 1,562 events, 0 lost, 0 duplicated, audit chain intact |

## Architecture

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

| Layer | Built with |
| --- | --- |
| Backend | Go, REST and server-sent events, Kafka, PostgreSQL, gRPC, worker pools with backpressure |
| Solver | Python, NumPy; local repair, with tuned ALNS, exact MIP (HiGHS), greedy and D-NSS-style baselines |
| Console | React, TypeScript, CesiumJS |
| Assistant | Anthropic API, a Model Context Protocol tool server, [AgentGate](https://github.com/arhaamatiq/agentgate) as policy gateway |
| Operations | Docker Compose, Kubernetes (kustomize, kind), Prometheus, OpenTelemetry, Jaeger, GitHub Actions |

**Repair.** Each lost or newly revealed task is placed directly if possible.
Otherwise the solver evicts up to two blocking observations and re-places them,
up to three links from the original disruption. A move is accepted only if the
objective strictly rises, so the search terminates and nothing moves without a
reason.

**Exactly-once commits.** After a crash the coordinator resumes from the offset
in the database, not Kafka's. Repeated events are recognised by idempotency key,
and a result computed from a plan that has since moved is recomputed.

## Engineering worth a look

- **A load test that failed, and the fix.** The repair took 1.5 ms but the
  service around it did work in proportion to the whole plan on every event; the
  backlog reached 1,947. Validating only the satellites a repair retimed brought
  the peak to 4 (76 when run again under the failing run's machine load).
- **A referee that shares no code.** Saved schedules are replayed through
  EOS-Bench's constraint model and through the rules rewritten from the raw
  data.
- **Strong baselines.** The ALNS it is compared with runs on the same indexed
  data structure and is tuned on its own objective.
- **Four findings about the benchmark**, including an ALNS baseline that cannot
  improve a loaded plan and scenario generation that depends on the wall clock
  ([details](docs/design.md#what-the-benchmark-does-at-the-pinned-commit)).

## Where it falls short

- After mass failures on full plans, 88-89% of untouched assignments stay put
  (target 90%) and 39-44% of urgent requests make their first feasible pass
  (target 90%).
- Given a couple of seconds, tuned ALNS ends slightly higher in value on the
  20-satellite benchmark, and given up to 30 s it ended above the repair in 37
  of 90 disruptions on the 500-satellite full plan. What the repair buys is
  time and a stable plan.
- On full plans the 30 s MIP never improved on its starting point, so it is a
  weak reference there, and it ran on 18 disruptions only.
- Lightly loaded large fleets show latency only: the repair and ALNS reach the
  same value there. The 500- and 1,000-satellite scenarios are generated, one
  per size.
- The speed-up for full plans was developed on the 1,000-satellite scenario with
  different disruption seeds, as no development scenario exists at that size.
  The full plans are derived from the generated ones, one per size, and every
  timing at that scale was taken on a busy laptop.
- The assistant evaluation was run once, with Gemini 3 Flash (preview, on
  Vertex AI) as both the assistant and AgentGate's judge, through a LiteLLM
  proxy that translates the Anthropic Messages API. It has not been run on a
  Claude model. Most of its 11 misses are asking for a reason on urgent
  requests that did not need one (6) and searching too long on vague
  requests (3); details in [the metrics](docs/metrics.md#assistant-results).

## Run it

```bash
git clone --recurse-submodules https://github.com/arhaamatiq/kepler.git
cd kepler
docker compose up -d --build
```

The console is at http://localhost:5173, the API at http://localhost:8080,
Prometheus at http://localhost:9090 and Jaeger at http://localhost:16686.

Tests and benchmarks need [uv](https://docs.astral.sh/uv/):

```bash
make setup           # submodule and Python environment
make test            # unit, property and equivalence tests
make bench TIERS=S   # the 20-satellite held-out run, about 45 minutes
```

The assistant is a separate overlay that needs model API keys
(`.env.example` lists them):

```bash
docker compose -f docker-compose.yml -f docker-compose.agent.yml up -d --build
```

## Repository

| Path | |
| --- | --- |
| `solver/` | Python: scenario model, repair solver, baselines, benchmarks, gRPC service |
| `backend/` | Go: API, coordinator, Kafka, Postgres store, audit chain, assistant, chaos and burst harnesses |
| `console/` | React, TypeScript and CesiumJS mission console |
| `proto/` | the contract between backend and solver |
| `scenarios/` | frozen development and held-out instances |
| `results/` | raw rows and saved schedules behind the numbers above |
| `deploy/` | Kubernetes manifests, Prometheus configuration, gateway policy |
| `evals/` | golden requests for the assistant |
| `docs/` | [design decisions](docs/design.md) and [metrics, targets and misses](docs/metrics.md) |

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
