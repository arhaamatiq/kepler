# Metrics

The targets below were written down before the repair solver existed. The
solver and every baseline are tuned only on the development split; all numbers
reported in the README come from the held-out split, run once.

Reference machine: Apple M1 Pro (8 cores, 16 GB), Python 3.12, one solver
thread. Times are wall-clock. Every method is timed in the same process, one
after another on the same disruption, so whatever else the machine is doing
bears on all of them alike; on tiers L and XL the CPU time of each call is
recorded next to its wall time.

## Scenario sets

`scenarios/manifest.json` lists every instance. Nothing outside it is used for
reported results.

| Tier | Satellites | Tasks | Horizon | Source | Dev / held-out |
| --- | --- | --- | --- | --- | --- |
| S | 20 | 500 or 1,000 | 6 h or 12 h | EOS-Bench released 7-day scenarios, sliced as its `scenario_splitter.py` does | days 0-2 / days 4-6 |
| M | 100 | 2,000 | 6 h or 12 h | generated with EOS-Bench's Orekit code | target seed 1 / seed 2 |
| L | 500 | 1,000 | 6 h | generated | not generated / seed 2 |
| XL | 1,000 | 1,000 | 6 h | generated | not generated / seed 2 |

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
M instances share no targets with development instances. L and XL have a
held-out instance each and no development instance, so nothing was tuned at
those sizes: the repair and every baseline run there with the parameters
fixed on the 20-satellite development set.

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

### Tier L

One held-out instance: 500 satellites, 1,000 targets, six hours (generator
seed 2). Ten seeds give 90 disruptions and 10 rolling episodes. The seed
count was fixed before the scenario existed: with one instance, three seeds
would leave 27 disruptions, too few for a 95th percentile.

The instance is close to uncontended, as the scenario notes above expected.
189 of the 1,000 targets have no pass in the six hours. The initial plan
schedules 760 of the 761 routine targets that do, at 1.5 observations per
satellite, and half of them begin within the first two minutes. When a
disruption arrives, a median of 32 planned observations are still ahead of
the clock (61 at most). Losing a quarter of the fleet, 125 satellites,
cancels a median of 6 observations.

| Metric | Result | Target | Met |
| --- | --- | --- | --- |
| Replan time, p95 (90 disruptions) | 1.29 ms (median 0.11 ms, worst 2.8 ms); 1.27 ms of CPU | ≤ 1 s | yes |
| Faster than full MIP re-solve | 655x at the median, 225x at the 5th percentile, 120x at worst (MIP optimal on all 90, median 88 ms) | ≥ 10x | yes |
| Value kept against full re-solve | 100.00% mean, 99.9985% worst case; equal to the optimum in 88 of 90 | ≥ 95% | yes |
| Value kept after an outage | 99.97% of the plan's value before it, 99.71% worst case (60 outages) | | |
| Faster than warm-started ALNS at equal value | p95 1.29 ms against 18.1 ms; 3.0x per disruption at the median; ALNS reached the value within its cap in all 90, and before the repair finished in 10 | rule below | yes at the 95th percentile, not in every case |
| Value against ALNS at its cap | 100.00%; ALNS ends higher in 2 of 90, by 0.0015% at most | ≥ 99% | yes |
| Plan stability | 99.8% mean, 98.5% at the 5th percentile, 94.1% worst case; ALNS 98.0%, 81.0% and 64.7%; full re-solve 48.0% mean | ≥ 90% | yes |
| Constraint violations | 0 over 90 disruptions x 5 methods, and 10 rolling episodes | 0 | yes |
| Urgent on first feasible pass | 258 of 258 single-shot, 120 of 120 over rolling episodes; median detection-to-observation 49 s single-shot, 66 s rolling | ≥ 90% | yes |

What this tier does and does not show:

- **Replan time is lower than on the smaller tiers, because there is less
  to do.** A repair here makes a median of 5 feasibility probes (153 at the
  95th percentile), against 71 on tier M and 186 on tier S, and takes
  0.06 ms at the median and 1.1 ms at the 95th percentile when timed seven
  times and the fastest kept. Tier XL shows the part that does grow with the
  fleet.
- **It does not separate the repair from simpler methods on value.** In 85
  of the 90 disruptions a direct insertion settles everything and greedy
  insertion ends where the repair does; in 83 the repair, greedy insertion,
  ALNS and the MIP all end on the same value. Over the rolling episodes the
  repair, greedy insertion and ALNS with one second per event realise an
  identical 5,242.2 in every episode; the D-NSS-style baseline realises
  4,996.8 and no replanning 4,073.0. Repair p95 there is 0.25 ms per event.
- **ALNS is not slower here unless something has to move.** Its first step
  is the same insertion, so in the 85 uncontested cases the two finish
  within 0.2 ms of each other at the median. In ten of them, nine urgent
  requests and one outage, ALNS reached the repair's value first (0.7
  against 1.3 ms is typical), because the repair went on to try eviction
  sets that found nothing. In the five cases where an observation had to be
  evicted, ALNS needed 41 to 211 times as long (9 to 34 ms against 0.15 to
  0.26 ms).
- **ALNS's 95th percentile is partly noise.** The eight slowest ALNS cases
  are those five and three uncontested ones in which its first step took
  18, 18 and 109 ms. When the same disruptions were run again for the MIP
  comparison, none of the three recurred and one other case took 18 ms. The
  repair's slowest case in either run is 2.8 ms.
- **The two cases the repair loses** are bursts of 20 urgent requests where
  ALNS and the MIP find 0.06 and 0.09 more value out of about 6,000, ALNS by
  moving 29% and 32% of the remaining plan.
- **Stability is measured on little.** With about 32 observations still
  ahead, one moved observation is three points of stability.

The run shared the machine with unrelated work (load average 9 to 13 on 8
cores). CPU time was 99% of wall time for the repair and for ALNS, and 98%
for the MIP, so none of them was kept waiting to a degree that shows.

### Tier XL

One held-out instance: 1,000 satellites, 1,000 targets, six hours (generator
seed 2), with the same ten seeds: 90 disruptions and 10 rolling episodes.
Nothing was changed between the tier L run and this one.

The instance is emptier than tier L. 186 of the 1,000 targets have no pass.
The initial plan schedules 759 of the 764 routine targets that do, on 327 of
the 1,000 satellites, and half of them begin within the first 34 seconds. A
median of 28 planned observations are still ahead when a disruption arrives
(43 at most). Losing a quarter of the fleet, 250 satellites, cancels a median
of 4 observations, and half of the 50-satellite outages cancel none.

| Metric | Result | Target | Met |
| --- | --- | --- | --- |
| Replan time, p95 (90 disruptions) | 1.82 ms (median 0.10 ms, worst 4.4 ms); 1.82 ms of CPU | ≤ 1 s | yes |
| Faster than full MIP re-solve | 1,231x at the median, 262x at the 5th percentile, 163x at worst (MIP optimal on all 90, median 131 ms) | ≥ 10x | yes |
| Value kept against full re-solve | 100.00% mean, 99.9982% worst case; equal to the optimum in 89 of 90 | ≥ 95% | yes |
| Value kept after an outage | 99.97% of the plan's value before it, 99.70% worst case (60 outages) | | |
| Faster than warm-started ALNS at equal value | p95 1.82 ms against 2.12 ms; 4.4x per disruption at the median; ALNS reached the value within its cap in all 90, and before the repair finished in 5 | rule below | yes at the 95th percentile, by 0.3 ms; not in every case |
| Value against ALNS at its cap | 100.00%; ALNS ends higher in 1 of 90, by 0.0018% | ≥ 99% | yes |
| Plan stability | 100% in all 90; ALNS 99.1% mean and 50.0% worst case, below 100% in 2; full re-solve 27.5% mean | ≥ 90% | yes |
| Constraint violations | 0 over 90 disruptions x 5 methods, and 10 rolling episodes | 0 | yes |
| Urgent on first feasible pass | 258 of 260 single-shot, 120 of 120 over rolling episodes; median detection-to-observation 0 s | ≥ 90% | yes |

Against tier L, from `kepler.bench.repair_work` on both:

| | Tier L, 500 satellites | Tier XL, 1,000 satellites |
| --- | --- | --- |
| Passes per target that has any | 90 | 178 |
| Feasibility probes per repair, median / p95 | 5 / 153 | 5 / 104 |
| Eviction sets tried, median / p95 | 0 / 129 | 0 / 73 |
| Repairs that had to evict something | 5 of 90 | 1 of 90 |
| Pending tasks placed | 94.8% | 97.2% |
| Replan time in one run, fastest of 7, median / p95 | 0.06 / 1.11 ms | 0.06 / 1.71 ms |
| Replan time as reported, one timing each | 0.11 / 1.29 ms | 0.10 / 1.82 ms |

- **The median does not move and the 95th percentile grows by half, with
  less searching.** The slowest repairs on both tiers are bursts of 20 urgent
  requests. Insertion, the repair's first step, goes through a request's
  passes in time order from the start of the horizon, so it steps over every
  pass that has already gone by before it reaches one it can use: a median
  of 23 per request on tier L and 72 here, at 0.8 µs each, which makes 0.4 ms
  of a burst there and 1.1 ms here. The search for something better is what
  shrinks, from about 0.7 ms of a burst (128 eviction sets at the median) to
  under 0.1 ms (5), because nearly every request gets its first pass at
  once. Replan time therefore has a term proportional to the passes a target
  has, which grows with the fleet; on the smaller tiers the search hides it.
  The split between insertion and search was counted in a separate
  instrumented replay of the 20 bursts and is not among the saved rows.
- **Value says nothing at this size.** Greedy insertion ends where the
  repair does in 89 of the 90 disruptions; the repair, greedy insertion, ALNS
  and the MIP all end on the same value in 88. In 88 the repair ends on the
  upper bound that ignores conflicts altogether, which no plan can exceed.
  Over the rolling episodes
  the repair, greedy insertion and ALNS with one second per event realise an
  identical 5,236.3 in every episode; the D-NSS-style baseline realises
  4,957.5 and no replanning 4,052.0. Repair p95 there is 0.19 ms per event.
- **Against ALNS the margin is its set-up, not its search.** ALNS needs
  0.48 ms at the median to produce a first plan, against 0.10 ms for the
  whole repair. At the 95th percentile, where both are doing the same
  insertion for a burst, it is 2.12 against 1.82 ms (2.70 against 1.75 ms
  when the disruptions were run again for the MIP comparison). ALNS reached
  the repair's value first in 5 of 90: three bursts of 20, one of 5, and an
  outage that cancelled nothing, where the repair took 1.5 ms of which
  1.3 ms was spent off the CPU. One disruption needed an eviction, a burst
  in which the repair gained 0.03 over plain insertion, and there ALNS took
  2.1 times as long (9.2 against 4.4 ms).
- **ALNS pauses in a long run.** Three uncontested ALNS cases took 28 to
  36 ms to produce a first plan. In the rerun one of them did so again
  (31 ms) and two others did (27 and 41 ms). Run on their own, two of these
  cases produce a first plan in 0.3 to 0.6 ms in eleven of twelve attempts
  and 7.5 ms in the other, and in under 0.4 ms in all twelve with Python's
  garbage collector switched off. That points at the collector, which was on
  for every method, without settling it. The pauses fall outside the 95th
  percentile here (3 of 90) and inside it on tier L.
- **The case the repair loses** is a burst of 20 urgent requests where ALNS
  and the MIP find 0.11 more value out of 6,015, ALNS by moving 6 of the 21
  planned observations still ahead.
- **Stability is 100% because nothing had to move.** No repair changed an
  observation that was already planned. ALNS did in 2 of 90: the case above,
  and one where it moved half of the 32 still ahead for the same value.
- **Urgent requests are mostly observed the second they arrive.** With 1,000
  satellites one is usually overhead: 143 of the 260 single-shot waits are
  zero, and the 95th percentile is 11 minutes. The two requests that missed
  their first feasible pass each lost it to another request of the same
  burst on that satellite, and were observed in the same second by a
  different one. ALNS serves 255 of the 260 on the first pass, the full
  re-solve 215 and the D-NSS-style baseline 6.

Load average fell from 9 to 5 during the run (8 cores) and from 5 to 3
during the MIP rerun. Tier L ran three hours earlier under 9 to 13, so the
single timings of the two tiers were not taken under the same load; the CPU
times and the fastest-of-seven timings are the ones to compare. CPU time was
99% of wall time for ALNS and for the MIP. For the repair it was 93%: 2.4 ms
off the CPU out of 34 ms across the 90 repairs, nearly all of it in two.
One is the worst case in the table, 4.4 ms of wall time and 3.3 ms of CPU
(3.6 ms when run again, 3.0 ms as the fastest of seven).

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
   tiers (4.7 µs a probe, R² 0.96), so between these two fleet size in itself
   costs nothing that shows: a probe is a binary search in one satellite's
   timeline. (The cost that does grow with the fleet, stepping over a
   target's past passes, cannot exceed a few microseconds a task with 6 and
   20 passes per target, and only becomes visible on tier XL.) What differs
   is how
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

### Independent validation

From tier L on, every schedule a benchmark run produces is saved
(`results/heldout/schedules_*.jsonl.gz`) and checked afterwards by
`kepler.bench.validate`, from the saved (task, window, start) triples alone:

1. by EOS-Bench's `ConstraintModel`, replaying the schedule from empty;
2. by the rules written out again from their definitions against the raw
   scenario arrays (window ownership and containment, the gap between
   observations on a satellite, power and data per orbit), sharing no code
   with the solvers' plan structure, feasibility tests or event handling;
3. against what had happened by then: nothing observed during an outage,
   nothing changed after it had started, no urgent task before its request;
4. by recomputing the objective each method reported.

The validator's own tests plant each kind of fault and require it to be
caught. Reports are in `results/heldout/validation_*.json`.

| Tier | Schedules checked | Violations | Largest objective discrepancy |
| --- | --- | --- | --- |
| L | 1,610: 360 single-shot, 800 plans along rolling episodes, 450 from the MIP comparison | 0 | 3e-12 |
| XL | 1,610: 360 single-shot, 800 plans along rolling episodes, 450 from the MIP comparison | 0 | 3e-12 |

The tier S and M runs predate the validator and did not save their
schedules. Their zero-violation rows rest on the replay through EOS-Bench's
model inside the benchmark run.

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

Where ALNS never reaches the repair's value, its cap stands in for a time
that is really longer, so the ratio for that disruption is a lower bound.

| Tier | ALNS ran out of time | ALNS takes this many times longer, median | Median over the cases it finished | Where something had to move, median |
| --- | --- | --- | --- | --- |
| S | 70 of 486 | 34x | 19x | 91x over 360 cases (54x over those it finished) |
| M | 8 of 81 | 2.4x | 2.1x | at least 162x over 37 cases (135x over those it finished) |
| L | 0 of 90 | 3.0x | 3.0x | 132x over 5 cases |
| XL | 0 of 90 | 4.4x | 4.4x | 2.1x in the one case |

Every timed-out case is one where something had to move. The medians over
all disruptions are exact, because every timed-out case lies above them; so
is the 91x on S. The 162x on M is a lower bound.

The rule was set for S and M. The same two conditions hold on L and XL,
where they say less: the plans are nearly uncontended, ALNS's first step is
the insertion the repair starts with, and ALNS reached the repair's value
first in 10 of 90 disruptions on L and 5 of 90 on XL. On XL the first
condition holds by 0.3 ms (1.82 against 2.12 ms at the 95th percentile).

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
