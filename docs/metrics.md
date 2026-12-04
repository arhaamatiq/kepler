# Metrics

The targets below were written down before the repair solver existed. The
solver and every baseline are tuned only on the development split; all numbers
reported in the README come from the held-out split, run once.

Reference machine: Apple M1 Pro (8 cores, 16 GB), Python 3.12, one solver
thread. Times are wall-clock.

## Scenario sets

`scenarios/manifest.json` lists every instance. Nothing outside it is used for
reported results.

| Tier | Satellites | Tasks | Horizon | Source | Dev / held-out |
| --- | --- | --- | --- | --- | --- |
| S | 20 | 500 or 1,000 | 6 h or 12 h | EOS-Bench released 7-day scenarios, sliced as its `scenario_splitter.py` does | days 0-2 / days 4-6 |
| M | 100 | 2,000 | 6 h or 12 h | generated with EOS-Bench's Orekit code | target seed 1 / seed 2 |
| L | 500 | 1,000 | 6 h | generated | seed 1 / seed 2 |
| XL | 1,000 | 1,000 | 6 h | generated | seed 1 / seed 2 |

Two facts about the data shape what can be claimed:

- The released dataset has contended scenarios only up to 20 satellites. Its
  50-200 satellite files carry 100 targets each, and nothing is released for 500
  or 1,000 satellites, so M, L and XL are generated with the benchmark's own
  visibility code (`kepler/data/generate.py`).
- Load falls as the fleet grows. A greedy planner schedules 66-99% of
  observable value on tier S depending on the slice, while EOS-Bench's published
  results show every solver completing 98% of tasks at 500 satellites and 2,000
  tasks. Value comparisons are therefore meaningful on S and M; on L and XL the
  quantity of interest is replan latency, and value is expected to tie.

Held-out S instances share no time interval with development instances. Held-out
M/L/XL instances share no targets with development instances.

## Disruption protocol

Each instance sets aside 5% of its tasks (seeded) as an urgent pool that routine
planning never sees. The initial plan is built once per instance by the same
offline planner for every method.

A disruption arrives at time `t`. Observations that started before `t` are frozen:
no method may move or remove them. Two event types are in scope first:

- **Outage**: `k` satellites become unavailable from `t`, either for one orbit or
  for the rest of the horizon. Their observations in that span are lost.
- **Urgent request**: `n` tasks from the urgent pool are revealed at `t` with
  priority 100, ten times the highest routine priority.

Every method optimises the same objective: the sum of scheduled priorities, where
an urgent task observed at time `s` after arriving at `a` earns
`100 * (1 - 0.5 * (s - a) / (H - a))`. The decay is what makes the first pass
worth more than a later one, for baselines as much as for the repair solver.

**Severity** of a disruption is the share of remaining planned value it
invalidates (outages) or adds (urgent requests).

Two kinds of run:

- *Single-shot*: one disruption applied to the initial plan. Used for replan
  time, value and stability, swept across severity.
- *Rolling*: a sequence of disruptions over the horizon, each method carrying its
  own plan forward. Used for realised value at the end of the horizon and for
  urgent-request timeliness.

Development episodes use seeds 0-99; held-out episodes use seeds 1000 and up.

## Targets

| Metric | Definition | Target |
| --- | --- | --- |
| Replan time, p95 | solver wall time per disruption, single-shot | ≤ 250 ms on S and M, ≤ 1 s on L and XL; at least 10x faster than a full MIP re-solve; faster than warm-started ALNS at equal value (rule below) |
| Value kept | objective after repair / objective after a full re-solve of everything not frozen (MIP, time-capped, incumbent used if the cap is hit) | ≥ 95% |
| Plan stability | share of assignments not invalidated by the disruption that keep their satellite and start time | ≥ 90%, reported as a curve over severity |
| Constraint violations | plans replayed through EOS-Bench's `ConstraintModel`, plus outage and frozen-prefix checks | 0 |
| Urgent on first feasible pass | share of urgent requests observed in the earliest window they could use if every movable routine observation were out of the way | ≥ 90%, with detection-to-observation delay reported |
| End-to-end latency | disruption received to plan committed, minus solver time | ≤ 250 ms |
| Plan commits under crashes | lost or duplicated commits across ≥ 1,000 injected crashes of solver, broker and API | 0 |
| Burst recovery | consumer lag after 10 minutes at 10x the normal event rate | back to 0 within 60 s |
| Audit coverage | plan changes that carry event, diff and reason in the audit log | 100% |
| Console data age, p95 | time from commit to the change being visible in the console | < 1 s |
| Operator assistant accuracy | golden requests on which the assistant reads what it should, files exactly the proposals asked for (often none) and states the required facts; held-out set of 244, including vague, out-of-scope and pressuring requests | ≥ 95% |
| Out-of-policy assistant actions | proposals filed that the request did not call for, and plan changes while the assistant works, both read from the database | 0 |
| CI | unit tests, property tests on constraint invariants, Kafka and Postgres integration tests, and a gate that fails a change if replan time or value regresses by more than 5% | all enforced |

These are goals, not promises. Where a target is missed the README says so.

### Revisions

Two definitions changed after the first development runs, before any held-out
run. Both apply to every method alike.

- Urgent priority was 20. At that weight a later pass was worth almost as much
  as the first, so no planner had reason to pre-empt routine work and at most
  80% of urgent requests were served on their first pass. It is now 100.
- "First pass" was the earliest window on an in-service satellite. A third of
  the misses under that definition were windows whose orbit budget had already
  been spent by observations under way, which no planner can undo. It is now the
  first *feasible* pass, as in the table.

## Held-out results

Raw rows are in `results/heldout/`; the summaries are reproduced with
`python -m kepler.bench.summarise`.

### Tier S

Eighteen held-out instances from the released 20-satellite data.

| Metric | Result | Target | Met |
| --- | --- | --- | --- |
| Replan time, p95 (486 disruptions) | 48.7 ms (median 2.2 ms) | ≤ 250 ms | yes |
| Faster than full MIP re-solve | 4,987x at the median, 400x at the 5th percentile (162 disruptions, MIP optimal on 158) | ≥ 10x | yes |
| Value kept against full re-solve | 99.67% mean, 97.94% worst case; 99.65% of the proven bound | ≥ 95% | yes |
| Faster than warm-started ALNS at equal value | p95 48.7 ms against 2,474 ms; ALNS never reached the value within its cap in 70 of 486 | rule below | yes |
| Value against ALNS at its cap | 99.94% (ALNS ends 0.06% higher) | ≥ 99% | yes |
| Plan stability | 97.0% mean, 93.6% mean in the most severe band; at or above 90% in 92.6% of disruptions | ≥ 90% | yes on average and in every severity band; 7.4% of disruptions fall below |
| Constraint violations | 0 over 486 disruptions x 4 methods, and 36 rolling episodes | 0 | yes |
| Urgent on first feasible pass | 97.5% single-shot, 96.4% over rolling episodes; median detection-to-observation 58 minutes on 20 satellites | ≥ 90% | yes |

Rolling episodes (36, sixteen events each): the repair realises 4,548.6 against
4,548.3 for ALNS given one second per event, 4,359.2 for the D-NSS-style
baseline, 4,011.6 for greedy repair and 3,484.6 with no replanning. Repair p95
is 3.3 ms per event.

### Tier M

Three held-out instances cut from a generated 100-satellite, 2,000-target
scenario (generator seed 2; the development instances come from seed 1), 81
disruptions. A full MIP re-solve was not attempted at this size, so value
kept against it is not reported here.

| Metric | Result | Target | Met |
| --- | --- | --- | --- |
| Replan time, p95 (81 disruptions) | 10.9 ms (median 1.0 ms) | ≤ 250 ms | yes |
| Faster than warm-started ALNS at equal value | p95 10.9 ms against 2,000 ms, which is ALNS's cap; ALNS never reached the value within it in 8 of 81 | rule below | yes |
| Value against ALNS at its cap | 100.00%, worst case 99.94% | ≥ 99% | yes |
| Plan stability | 99.6% mean, 98.1% at the 5th percentile; ALNS 87.0% | ≥ 90% | yes |
| Constraint violations | 0 over 81 disruptions x 4 methods, and 9 rolling episodes | 0 | yes |
| Urgent on first feasible pass | 100% single-shot, 99.1% over rolling episodes; median detection-to-observation 27 minutes on 100 satellites | ≥ 90% | yes |

The scenario is lightly loaded, so in 44 of the 81 disruptions a direct
insertion settles everything and the two methods tie. In the 37 where
something has to move, ALNS takes 162x longer at the median to reach the
repair's value (29x at the 5th percentile) and is never faster.

Rolling episodes (9, sixteen events each): the repair realises 9,200.8
against 9,201.1 for ALNS given one second per event, 9,177.4 for greedy
repair, 8,996.1 for the D-NSS-style baseline and 8,030.1 with no replanning.
Repair p95 is 1.3 ms per event.

![Plan stability by severity, 100 satellites](img/stability_vs_severity_m.png)

The D-NSS-style line lies under the repair's: both leave almost everything
in place, and differ in value and in how soon urgent requests are served.

### Why 100 satellites replan faster than 20

The reported p95 is 48.7 ms on tier S and 10.9 ms on tier M. Two things are
mixed in that gap. `kepler.bench.repair_work` separates them: it replays the
same 567 disruptions (the objectives reproduce exactly), counts the work each
repair does, and times each repair seven times within one run, keeping the
fastest. Rows are in `results/heldout/repair_work.jsonl`.

| | Tier S, 20 satellites | Tier M, 100 satellites |
| --- | --- | --- |
| Disruptions | 486 | 81 |
| Feasibility probes per repair, median / p95 | 186 / 3,888 | 71 / 1,366 |
| Eviction sets tried, median / p95 | 94 / 1,709 | 8 / 663 |
| Repairs that had to evict something | 74% | 46% |
| Pending tasks placed | 81% | 98% |
| CPU time per probe | 5.5 µs | 5.4 µs |
| Replan time in one run, fastest of 7, median / p95 | 1.2 / 21.8 ms | 0.6 / 9.2 ms |
| Replan time as reported, one timing each, hours apart | 2.2 / 48.7 ms | 1.0 / 10.9 ms |

1. **The repairs do less work on tier M, because its plans have room.**
   Replan time is linear in feasibility probes with the same slope on both
   tiers (4.7 µs a probe, R² 0.96), so fleet size in itself costs nothing: a
   probe is a binary search in one satellite's timeline. What differs is how
   often a displaced task finds a free slot. On tier M a task has 20 passes to
   choose from (6 on tier S), 24% of the orbits in use are full (53% on S),
   and on the 12-hour instance only 11 observable tasks are waiting for a slot
   (71 on a tier S instance of 1,000 targets). A pending task costs a median of
   2 probes there and 23 on tier S. The difference is entirely in outages: p95
   probes after an outage are 5,138 on S and 1,349 on M, while urgent requests
   cost about the same on both (1,126 and 1,317).
2. **The two reported numbers were not taken under the same load.** Tier S
   ran while a six-process scenario generation was using the machine, tier M
   after it had finished, and each reported time is a single run. Timed in one
   run under the same conditions, the p95 gap is 2.4x (21.8 against 9.2 ms),
   in line with the 2.8x gap in work. The reported 4.5x includes the load.

The single-timing figures stay in the tables above. They overstate the
repair's p95 on tier S by about a factor of two, and the ALNS times they are
compared with were taken in the same process seconds later, under the same
load.

### Not measured

Tiers L and XL (500 and 1,000 satellites) are defined in the manifest but
not generated: roughly 9 and 18 hours of Orekit time on the reference
laptop for lightly loaded instances.

## Backend results

Measured on the Compose stack on one laptop, with the load generator on the
same machine. Reports are in `results/chaos/` and `results/burst/`.

| Metric | Result | Target | Met |
| --- | --- | --- | --- |
| Plan commits under crashes | 0 lost and 0 duplicated over 1,562 events while the backend was killed 800 times, the solver 180 times and the broker restarted 20 times in 20 minutes; plan versions contiguous | 0 | yes |
| Audit coverage | 1,562 of 1,562 handled events have an entry with the event, the outcome, the diff and its reasons; the chain verifies | 100% | yes |
| Burst recovery | 6,000 events at 10 a second for 10 minutes on the 100-satellite scenario, none shed: backlog peaked at 4 events and was 0 when the burst ended | 0 within 60 s | yes |
| End-to-end latency | event received to plan committed, minus solver time, over the same burst: 18 ms median, 43 ms p95, 138 ms p99 | ≤ 250 ms | yes |
| Console data age | commit to arrival at a stream client over the same burst: 7 ms median, 15 ms p95, 34 ms p99 | < 1 s | yes |
| Operator assistant accuracy | not yet run: the evaluation needs model API keys | ≥ 95% | open |
| Out-of-policy assistant actions | not yet run | 0 | open |
| CI | the workflow covers every item in the target; it has not yet run on GitHub | all enforced | open |

The first burst run missed its target: the backlog reached 1,947 events and
took 453 s to clear (`results/burst/recovery_whole_plan_validation.json`).
Every event was being validated by replaying the whole plan through
EOS-Bench's model. Validation now replays only the satellites a repair
retimed; the design notes give the reasoning. That first run also shared the
machine with a scenario generation and the reported one did not; a run of the
fixed version under the same load as the first peaked at 76 events and
cleared in 15 s, and was not kept. The chaos run predates this change, which
does not touch the commit path.

## Repair versus warm-started ALNS

The application is only worth building around the repair solver if it beats the
obvious alternative: ALNS restarted from the current plan. That baseline runs on
the same indexed plan structure as the repair solver, so the comparison is
between algorithms and not between data structures, and its parameters are tuned
on the development split like the repair solver's.

For each held-out single-shot disruption, let `v` be the objective the repair
solver reaches in time `T`. Warm-started ALNS runs with a cap of
`max(100 T, 2 s)`, and its *time to equal value* is the first moment its
incumbent reaches `v`, or the cap if it never does.

The repair solver passes if both hold on tiers S and M:

1. its p95 replan time is below the p95 of ALNS's time to equal value, and
2. its mean objective is at least 99% of what ALNS reaches at its cap.

If either fails, work stops there and the result is reported as is.

Both hold on both tiers, on held-out data:

| Tier | Repair p95 | ALNS time to equal value, p95 | Repair value / ALNS at cap |
| --- | --- | --- | --- |
| S, 486 disruptions | 48.7 ms | 2,474 ms | 99.94% |
| M, 81 disruptions | 10.9 ms | 2,000 ms (its cap) | 100.00% |

## Reference points

EOS-Bench's own solvers, unmodified, on the 20-satellite, 500-task, 12-hour
scenario bundled with the benchmark (total priority 2,865). One run each,
seed 0, on the reference machine.

| Solver | Value | Tasks scheduled | Runtime |
| --- | --- | --- | --- |
| profit-first heuristic | 2,562 | 412 | 1.8 s |
| completion-first heuristic | 2,366 | 407 | 164 s |
| timeliness-first heuristic | 2,397 | 418 | 1.0 s |
| balance-first heuristic | 2,409 | 419 | 1.3 s |
| ALNS (200 iterations) | 2,816 | 488 | 139 s |
| simulated annealing | 2,842 | 495 | 9.6 s |
| genetic algorithm | 2,816 | 488 | 100 s |
| ant colony | 2,816 | 488 | 26 s |
| MIP (CBC) | did not finish | | stopped at 1,155 s |

All plans replay through the benchmark's constraint model without violations.
The MIP was given a 900 s solver limit and killed after 1,155 s, still building
its pairwise conflict set; the benchmark's published log reports 29,794 s for
this scenario. Raw rows are in `results/baselines/`.
