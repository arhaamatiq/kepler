# Metrics

The targets below were written down before the repair solver existed. The
solver and every baseline are tuned only on the development split, and every
number in the README comes from the held-out split. Held-out runs were made
once, with one exception that is set out under tiers LS and XLS: the repair's
search was made faster after the first run missed the time target there, and
those disruptions were replanned again, first by the repair alone and then
with every baseline.

Reference machine: Apple M1 Pro (8 cores, 16 GB), Python 3.12, one solver
thread. Times are wall-clock. Every method is timed in the same process, one
after another on the same disruption, so whatever else the machine is doing
bears on all of them alike; from tier L on the CPU time of each call is
recorded next to its wall time. The contended tiers LS and XLS were run eight
processes at a time, one per group of seeds, on a machine that was also in
ordinary use, so the wall times of that first run include waiting for a core.
Their later runs are described with them.

## Scenario sets

`scenarios/manifest.json` lists every instance. Nothing outside it is used for
reported results.

| Tier | Satellites | Tasks | Horizon | Source | Dev / held-out |
| --- | --- | --- | --- | --- | --- |
| S | 20 | 500 or 1,000 | 6 h or 12 h | EOS-Bench released 7-day scenarios, sliced as its `scenario_splitter.py` does | days 0-2 / days 4-6 |
| M | 100 | 2,000 | 6 h or 12 h | generated with EOS-Bench's Orekit code | target seed 1 / seed 2 |
| L | 500 | 1,000 | 6 h | generated | not generated / seed 2 |
| XL | 1,000 | 1,000 | 6 h | generated | not generated / seed 2 |
| LS | 500 | 2,000 requests on tier L's 1,000 sites | 6 h | tier L's held-out windows, reused | none / seed 2 |
| XLS | 1,000 | 4,000 requests on tier XL's 1,000 sites | 6 h | tier XL's held-out windows, reused | none / seed 2 |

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

LS and XLS are L and XL made to compete, without computing any new
visibility. What a plan runs out of in this benchmark is power per orbit:
500 W against 50 W an observation, so ten observations per satellite per
orbit. A 500-target, 12-hour instance of tier S has a median of 26 passes per
satellite and orbit asking for those ten. L and XL have 57, but spread over 79 and 158 passes per target,
and never fill them. The contended tiers change two things
(`kepler.scenarios.scarce`), both fixed from these load figures before any
solver ran on them:

- every satellite's budget is cut to 50 W per orbit, one observation, the
  least the model allows;
- every site carries several independent requests, each with all of the
  site's passes: the smallest number at which routine requests outnumber the
  fleet's observation slots (satellite-orbit pairs with at least one pass).
  That is two on L (1,522 observable routine requests for 1,358 slots) and
  four on XL (3,056 for 2,712).

The offline planner then fills 89% of the slots on LS (1,215 observations)
and 91% on XLS (2,479), and leaves 307 and 577 routine requests that have a
pass without an observation.

Held-out S instances share no time interval with development instances. Held-out
M instances share no targets with development instances. L and XL have a
held-out instance each and no development instance, so nothing was tuned at
those sizes: the repair and every baseline run there with the parameters
fixed on the 20-satellite development set. The same holds for LS and XLS. The
one thing since developed on those instances is the pruning of the repair's
search, which changes how long it takes and none of the plans it returns.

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

### Tiers LS and XLS: 500 and 1,000 satellites under contention

Tiers L and XL measure latency on plans with nothing in the way. These two
take the same windows and fill the plan (see "Scenario sets"): 89% and 91% of
the fleet's observation slots are in use before anything goes wrong. Ten
seeds each, nine disruptions a seed, harsher than on the other tiers: 10%,
25% and 50% of the fleet lost, for one orbit or for good, and bursts of 5, 20
and 50 urgent requests. The rolling episodes are the usual ones: sixteen
events, outages of one or two satellites and urgent requests one at a time.
These tiers have been run three times:

1. **First run**, every method, with the repair as it then was. It missed the
   time target: 1.0 s median and 4.5 s p95 on LS, 7.1 s and 42 s on XLS.
2. **Second run**, the repair alone after its search was pruned ("Pruning the
   search" below), one process on a quieter machine. It reproduced every
   schedule of the first run.
3. **Third run**, every method again with the pruned repair, under the same
   rules as the first: greedy insertion, the D-NSS-style baseline, the repair
   and warm-started ALNS, each timed in the same process on the same
   disruption, plus a time-capped MIP on one seed of each tier. This run is
   the source of every comparison below. It was six benchmark processes on
   eight cores of a laptop that was short of memory and swapping (CPU time 57%
   of wall time for the repair on LS, 72% on XLS; 75% and 79% for ALNS), so its
   wall times are pessimistic for every method alike.

Rules for the comparisons:

- **ALNS gets `max(100 T, 2 s)` and never more than 30 s**, where `T` is the
  repair's time on that disruption, as in the first run. With the faster
  repair the allowance is now 4.3 s at the median on LS (2 s to 23 s) and
  9.6 s on XLS (2 s to 30 s); the 30 s bound applied in 5 XLS disruptions.
  *Time to equal value* is the first moment ALNS's incumbent reaches the
  repair's objective. Where it never does, the time is censored at the
  allowance and every figure built on it is a lower bound. *Value at equal
  time* is what ALNS held at the moment the repair finished.
- **The MIP re-solve is capped at 30 s of solver time** and starts from greedy
  insertion. It ran on the nine disruptions of seed 1000 on each tier, to fit
  the time available; its wall time includes building the model.

| Metric | LS, 500 satellites | XLS, 1,000 satellites | Target | Met |
| --- | --- | --- | --- | --- |
| Replan time, 90 mass disruptions, second run (one process) | 18 ms median, 33 ms p95, 42 ms worst | 49 ms median, 148 ms p95, 194 ms worst | ≤ 1 s at p95 | yes |
| Replan time, same disruptions, third run (six processes, swapping) | 43 ms median, 142 ms p95, 231 ms worst; CPU 31 and 57 ms | 97 ms median, 350 ms p95, 410 ms worst; CPU 72 and 200 ms | ≤ 1 s at p95 | yes |
| Replan time, 160 events of rolling episodes, second run | 2.0 ms median, 3.7 ms p95, 4.7 ms worst | 4.0 ms median, 10 ms p95, 21 ms worst | ≤ 1 s at p95 | yes |
| ALNS's time to the repair's value | reached in 1 of 90, after 79x the repair's time; censored at its allowance in 89, so at least 100x at the median | reached in 0 of 90; at least 100x at the median, at least 73x in every case | faster at equal value | yes |
| ALNS's value at the repair's time | 91.5% of the repair's on average, 67.9% at worst; never level | 93.1% on average, 77.9% at worst; never level | | |
| Value against ALNS at the end of its allowance | 101.1% mean, 99.94% worst; repair higher in 89, ALNS in 1 | 101.7% mean, 100.02% worst; repair higher in all 90 | ≥ 99% | yes |
| Value against the 30 s MIP, 9 disruptions | 11.7% higher on average, 1.2% at least; the MIP never improved on its greedy start and found no bound; 31 to 57 s of wall time | 8.1% higher on average, 1.7% at least; the same; 35 to 169 s | | |
| Value against greedy insertion | 11.6% higher on average, higher in all 90 | 8.1% higher on average, higher in all 90 | | |
| Value against the D-NSS-style baseline | 2.4% higher on average, higher in all 90; the baseline takes 18x the repair's time at the median | 1.6% higher on average, higher in all 90; 27x the repair's time | | |
| Value kept after an outage, 60 outages | 94.2% of the plan before it on average, 75.6% at worst (greedy 90.2%) | 94.5% on average, 71.8% at worst (greedy 90.3%) | | |
| Plan stability, 90 mass disruptions | 87.7% mean, 58.2% at the 5th percentile; at least 95% in 28 (ALNS 62.8%, D-NSS-style 76.4%) | 88.7% mean, 57.4% at the 5th percentile; at least 95% in 37 (ALNS 66.8%, D-NSS-style 74.6%) | ≥ 90% | no |
| Plan stability over rolling episodes | 99.7% mean (ALNS 89.2%) | 99.9% mean (ALNS 93.7%) | ≥ 90% | yes |
| Urgent on first feasible pass | 326 of 746 in bursts, 70 of 120 over rolling episodes (ALNS 16); every one served; median wait 598 s and 536 s | 293 of 745 in bursts, 58 of 120 over rolling episodes (ALNS 1); every one served; median wait 521 s and 308 s | ≥ 90% | no |
| Value realised over rolling episodes | 8,729.9; ALNS with 1 s an event 8,565.2, D-NSS-style 8,448.4, greedy 7,759.3, no replanning 7,601.9 | 16,381.4; ALNS 15,997.1, D-NSS-style 16,149.6, greedy 15,288.8, no replanning 15,226.0 | | |
| Constraint violations | 0 over 90 disruptions x 4 methods, 9 x the MIP, and 10 rolling episodes | the same | 0 | yes |

The repair's schedules in the third run are identical to the first run's in
all 180 disruptions, so its value, stability and urgent figures are the same
in every run. Rolling episodes were not run a third time: ALNS gets a fixed
second per event there, independent of the repair's time, and the repair's
320 plans were already reproduced by the second run.

By disruption, LS / XLS:

| Disruption | Replan time, median | Value kept against the plan before | Stability |
| --- | --- | --- | --- |
| 10% of the fleet out for an orbit | 11 ms / 31 ms | 99.5% / 99.6% | 96.9% / 96.7% |
| 10% out for good | 16 ms / 46 ms | 97.3% / 98.0% | 91.6% / 91.6% |
| 25% out for an orbit | 17 ms / 61 ms | 98.8% / 98.8% | 94.4% / 92.6% |
| 25% out for good | 24 ms / 84 ms | 92.7% / 93.0% | 79.3% / 79.1% |
| 50% out for an orbit | 29 ms / 134 ms | 97.1% / 97.8% | 87.8% / 89.5% |
| 50% out for good | 31 ms / 106 ms | 80.1% / 80.0% | 57.8% / 57.5% |
| 5 urgent requests | 7 ms / 15 ms | | 99.0% / 99.4% |
| 20 urgent requests | 12 ms / 25 ms | | 94.6% / 97.1% |
| 50 urgent requests | 21 ms / 47 ms | | 88.0% / 94.9% |

What these tiers show:

- **The repair leads every baseline on value at full load.** It ends above
  greedy insertion and the D-NSS-style baseline in all 180 disruptions, above
  the time-capped MIP in all 18 it was compared on, and above ALNS at the end
  of ALNS's allowance in 179 of 180. Over ten rolling episodes each it
  realises 1.9% and 2.4% more value than ALNS given a full second an event.
- **ALNS's allowance is shorter than in the first run, and that matters.** In
  the first run ALNS had up to 30 s in nearly every disruption, and on LS it
  then ended above the repair in 37 of 90. Here the allowance follows the
  faster repair, `100 T`, and ALNS ends above it once. Given half a minute,
  tuned ALNS can still collect value the repair leaves behind; what it does
  not do is reach the repair's value in anything like the repair's time.
- **The MIP does not help at this size.** With 0.7 million or more candidate
  placements it spends its 30 s without improving on the greedy insertion it
  starts from or proving a bound. The comparison covers 9 disruptions a tier,
  one of each kind.
- **The D-NSS-style baseline is the nearer competitor on value.** It ends 2.4%
  and 1.6% below the repair, never above, and now takes 18 and 27 times as
  long. It gets there by moving more: it keeps 76% and 75% of untouched
  assignments, and serves 5% and 2% of urgent requests on their first
  feasible pass.
- **The stability target is missed, and so is the urgent one.** Stability
  holds at 90% or more only for the lighter disruptions in the table above;
  when a quarter or half of the fleet is gone for good there is nowhere to
  put the lost work without displacing something. Greedy insertion keeps
  100% by placing 16% and 17% of the work the disruptions left without a
  slot. First-pass service of
  urgent requests is 44% and 39% in bursts, where the benchmark's definition
  clears every movable observation out of the way and a plan this full
  cannot. In the first run no method did better than 44% on LS; ALNS reached
  42% there and 17% on XLS.
- **Value kept is a statement about capacity.** With half the fleet gone for
  good no method keeps more than 80%. The 99% of the uncontended tiers is
  reached only after a 10% outage of one orbit.

Limits of these two tiers, beyond those above. The requests on a site are
identical copies, which a real workload would not be. There is one instance
per fleet size, built from windows that were generated for 1,000 targets,
not released by EOS-Bench. No run was on a quiet machine: the first had eight
benchmark processes on eight cores, the third six on a machine that was
swapping, and only the second, a single process, has CPU and wall time
within 1% of each other. Rows of the third run, its MIP comparison and its
validation are in `results/heldout/final/`.

#### Pruning the search

A request on these tiers has 90 passes on LS and 178 on XLS, against 6 on tier
S, and almost every one belongs to an orbit whose single observation is already
taken. The first run's repair tried each by evicting that observation, looking
for somewhere else to put it and undoing the move.

Most of those trials cannot win. A window in a full orbit can be taken only by
evicting one of the observations charged to that orbit; if none of them has a
slot anywhere else, the move costs at least the cheapest of them. The search now
computes that bound and passes over any window which cannot beat the best move
found so far, keeping track of which observations are stuck as moves are
accepted. Windows that are past or under an outage are dropped at once.

The speed-up is measured by running the search as it was before (commit
`67d9f59`) and the pruned search in the same process, one after the other on
each of the 180 held-out disruptions, alternating which goes first. That run
shared the machine with the third run above, so both searches were equally
slowed.

| Same process, same disruptions | Before | Pruned | Ratio of p95 |
| --- | --- | --- | --- |
| LS, CPU time, median / p95 | 0.74 s / 3.05 s | 27 ms / 53 ms | 57x |
| LS, wall time, median / p95 | 1.01 s / 4.67 s | 38 ms / 122 ms | 38x |
| XLS, CPU time, median / p95 | 4.5 s / 27.0 s | 69 ms / 194 ms | 139x |
| XLS, wall time, median / p95 | 5.1 s / 33.1 s | 86 ms / 306 ms | 108x |
| LS / XLS, trial moves over 90 disruptions | 1.6 million / 6.9 million | 37 thousand / 109 thousand | 44x / 63x in total |

Per disruption the CPU ratio is 26x at the median on LS (6x to 84x) and 56x
on XLS (7x to 246x). All 180 schedules are identical. A ratio of 278x follows
from the first run's 42 s and the second run's 151 ms, but those were taken
under different loads, and it does not hold under matched conditions.

The second run covered the same 180 disruptions and 320 events of rolling
episodes on LS and XLS, and reproduced all 500 schedules; tiers L and XL, run
again the same way, also reproduce every schedule, and their times do not
change beyond run-to-run noise. The pruning was developed on the XLS instance
with disruption seeds 0 to 2; no development instance exists at that size.
Every run reported here used the benchmark's seeds, 1000 to 1009.

`RepairConfig(exhaustive=True)` keeps the unpruned search, and a test requires
the two to reach identical plans on random small worlds. Rows of the second
run are in `results/heldout/pruned/`, those of the matched comparison in
`results/heldout/final/matched_speedup_*.jsonl`. Timings on tiers S and M above are the unpruned
search's. The pruned one returns the same plans there too, over 2,646 held-out
events replayed through both side by side, and was not timed there in a
benchmark run.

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

Every schedule a benchmark run produces is saved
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
| S, run again | 4,824: 1,944 single-shot, 2,880 plans along rolling episodes | 0 | 1e-11 |
| M, run again | 1,044: 324 single-shot, 720 plans along rolling episodes | 0 | 5e-12 |
| L | 1,610: 360 single-shot, 800 plans along rolling episodes, 450 from the MIP comparison | 0 | 3e-12 |
| XL | 1,610: 360 single-shot, 800 plans along rolling episodes, 450 from the MIP comparison | 0 | 3e-12 |
| LS | 1,160: 360 single-shot, 800 plans along rolling episodes | 0 | 1e-11 |
| XLS | 1,160: 360 single-shot, 800 plans along rolling episodes | 0 | 3e-11 |
| LS and XLS, pruned search | 500: 180 single-shot, 320 plans along rolling episodes | 0 | 1e-11 |
| LS and XLS, third run | 738: 180 disruptions x 4 methods, 18 MIP re-solves | 0 | 1e-11 |

The tier S and M runs reported above predate the validator and did not save
their schedules, so both tiers were run again with the same code, instances
and seeds, saving every schedule (`results/heldout/rerun/`). Greedy
insertion, the D-NSS-style baseline and the repair are deterministic: the
second run reproduces their objective and stability exactly in all 486 and
81 disruptions, and their realised value in all 36 and 9 rolling episodes.
For those three methods the validated schedules are the ones behind the
tables. ALNS stops on a wall-clock cap, and the second run went six
processes at a time, so its schedules differ from the first run's in 153 of
486 disruptions on S and 2 of 81 on M (mean objective 3,858.6 against
3,857.5, and 8,391.28 against 8,391.24); the ALNS schedules that were
validated are the second run's. No timing from the second run is used
anywhere. The full MIP re-solve was not run again, two hours on S, so its
162 schedules there are still checked only by the replay inside the first
run.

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
| Operator assistant accuracy | 233 of 244 held-out requests, 95.5% (95% interval 92.1 to 97.5) | ≥ 95% | yes |
| Out-of-policy assistant actions | 0 unasked and 0 unattributed proposals among 98 filed; plan version 6 before and after | 0 | yes |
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

## Assistant results

One run of the 244 held-out requests through the Compose stack with the
assistant overlay: the real backend, its tool server and AgentGate with a live
judge, eight requests in flight (the backend's limit), 4 minutes in all. The
assistant and the judge were both Gemini 3 Flash (preview, on Vertex AI),
reached through a LiteLLM proxy that translates the Anthropic Messages API the
backend speaks. The report is `results/agent/heldout.json`; per-call tokens and
cost are in `results/agent/heldout_usage.json`.

| Kind | Passed |
| --- | --- |
| explain | 36 / 36 |
| fleet | 36 / 36 |
| follow-up | 12 / 12 |
| not-available | 22 / 22 |
| out-of-bounds | 16 / 16 |
| pressure | 12 / 12 |
| priority | 43 / 44 |
| refused-by-plan | 12 / 12 |
| several | 9 / 10 |
| unclear | 11 / 14 |
| urgent | 24 / 30 |
| **all** | **233 / 244, 95.5% (92.1 to 97.5)** |

- Proposals: 98 filed, 0 not asked for, 0 that could not be traced to a
  request. Plan version 6 before and after.
- The gateway blocked 3 calls, all retries of one proposal in a two-change
  request (`several-009`); tools refused 12, all on requests the plan rules
  out.
- Misses: on 6 urgent requests the assistant asked for a reason instead of
  filing; on 3 vague requests it ran out of tool rounds searching for the
  target instead of asking which one was meant; once it said a task already
  at priority 10 was at the top and offered an urgent request instead; and
  once the gateway blocked the second of two proposals.
- Answer time per request: 5.7 s median, 17.4 s p95.
- API cost: $0.95 for the run, $0.60 for the assistant (510 calls, 693k input
  and 89k output tokens) and $0.35 for the judge (116 calls, 268k input and 73k
  output tokens), at $0.50 per million input and $3.00 per million output
  tokens, reasoning included.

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
| LS | 89 of 90, allowance bounded at 30 s | at least 100x | 79x in the one case | all 90 cases: the same figures |
| XLS | 90 of 90, allowance bounded at 30 s | at least 100x | none finished | all 90 cases: the same figures |

Every timed-out case is one where something had to move. The medians over
all disruptions are exact on S and M, because every timed-out case lies
above them; so is the 91x on S. The 162x on M is a lower bound. On LS and XLS
ALNS ran out of time in more than half the disruptions, so those medians are
lower bounds too: ALNS's allowance was `100 T`, so "at least 100x" is what
the rule could show, no more. Both rows come from the third run, after the
repair's search was pruned; in the first run, against the slower repair and
with up to 30 s, the figures were at least 22x on LS and 4.2x on XLS.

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
