# Design

Kepler keeps a live observation plan for a satellite constellation as
disruptions arrive, and repairs it instead of rebuilding it. This document
records the decisions behind it, what was considered instead, and what the
project deliberately does not do.

## Scope

The scheduling problem is EOS-Bench's: each task (a ground target with a
priority and a required duration) may be observed once, in one of its
precomputed visibility windows; a satellite needs a slew gap between
consecutive observations; each satellite has a power and a storage budget per
orbit. The objective is total priority of scheduled tasks.

Out of scope:

- **Downlink scheduling.** EOS-Bench models it, but none of its released
  scenarios contains ground stations, so there is nothing to test against. The
  converter refuses scenarios that have them rather than ignoring the
  constraint. Ground-station outages are deferred for the same reason.
- **Orbital mechanics.** Visibility windows come from EOS-Bench's Orekit code.
  Kepler never propagates an orbit itself.

## Building on EOS-Bench

EOS-Bench is pinned as a submodule and used three ways: as the source of
scenario data, as the generator of new scenarios, and as an independent referee.

### Compact scenarios

A scenario file stores per-second attitude samples for every window; the
bundled 20-satellite example is 63 MB. `Problem` keeps what the constraint
model reads (window bounds, orbit numbers, durations, priorities, per-orbit
budgets) and is 44 KB for the same scenario. The 7-day master files on Hugging
Face are multi-gigabyte JSON inside solid 7z archives; `kepler/data/fetch.py`
reads them over HTTP range requests and converts them as a stream, so nothing
but the result touches disk.

*Alternative:* work on the JSON directly. Rejected because a 1,000-satellite
scenario would be tens of gigabytes and every experiment would pay to parse it.

### Indexed plan

EOS-Bench checks a candidate observation by scanning every assignment in the
schedule, which makes each check linear and its solvers quadratic or worse.
`Plan` keeps each satellite's observations in start order, so a check is a
binary search and two comparisons, and finds the earliest feasible start in a
window by hopping between gaps instead of sampling.

Because the feasibility rules are reimplemented, they are tested against the
original: `tests/test_upstream_equivalence.py` offers thousands of random
placements to both models, on the benchmark's own scenario with its attitude
data, and requires identical verdicts for agile and non-agile satellites. Every
benchmark plan is additionally replayed through EOS-Bench's `ConstraintModel`.

### What the benchmark does at the pinned commit

Four behaviours of the benchmark shaped decisions here. They are described as
found, at commit `af994ce`.

1. **Agile slew time is constant.** The transition model computes slew time
   from the attitude change between two observations, but the lookup expects
   keys (`roll`, `pitch`, `yaw`) that the generator does not write
   (`roll_angles`, ...). Every lookup fails and falls back to 11.66 s; the
   agility profiles have no effect. Kepler mirrors the released behaviour,
   because the goal is to be judged by the benchmark's own constraint model.
   A consequence is that attitude samples are not needed for feasibility, which
   is what makes the compact format possible. If the benchmark fixes the lookup,
   the equivalence test fails and the model has to grow an attitude term.
2. **Scenario generation is not reproducible.** The generator parses each
   satellite's orbit epoch with a function that falls back to the current time
   when it does not recognise the format, and the format in the benchmark's
   constellation files is one it does not recognise. Windows therefore depend
   on when the generator ran. `kepler/data/generate.py` parses the epoch as
   written. Its windows match the benchmark's own loop exactly once the epoch is
   pinned (`tests/test_generate.py`), but cannot be compared one-to-one with the
   released dataset.
3. **The ALNS baseline cannot improve a loaded plan.** It removes up to 32
   tasks per iteration but offers at most 16 of them for reinsertion once 16
   others are waiting, so nearly every candidate is worse than the incumbent.
   On the bundled scenario it returns its starting plan. The ALNS used as a
   baseline here re-offers every removed task.
4. **The MIP needs PuLP 2.x** and spends most of its time enumerating conflict
   pairs in Python before the solver starts.

### Scenario tiers

The released dataset has contended scenarios only up to 20 satellites; larger
files carry 100 targets, and nothing exists for 500 or 1,000 satellites. Tier S
uses the released data. Tiers M, L and XL are generated with the benchmark's
visibility code, parallelised across targets and reduced to compact form as
windows are found. Generation costs about 0.1 CPU-seconds per satellite-target
pair for a 12-hour horizon, nearly all of it inside per-second calls into
Orekit, which bounds how large and how loaded the big tiers can be: a
1,000-satellite instance as contended as tier S would take about a CPU-month
to generate. L and XL therefore measure latency at fleet scale, not value
under contention.

*Alternative:* vectorise the visibility test with NumPy. Rejected: the
attitude-limit test would have to be reimplemented outside Orekit, which is the
custom orbital geometry this project avoids.

## Disruptions

A disruption arrives at a time `t`. Observations that have started are frozen.
Four event types exist; the benchmark results use the first two.

| Event | Effect |
| --- | --- |
| Outage | satellites unavailable for an interval; their observations in it are lost |
| Urgent request | a hidden task is revealed and should be observed as soon as possible |
| Cloud reveal | windows become known to be clouded, a forecast lead ahead of each pass; the mask is EOS-Bench's own, which upstream applies only after planning |
| Degradation | a satellite's per-orbit power and storage budgets shrink from its current orbit on; the least valuable observations of an over-budget orbit are shed |

Urgent requests are drawn from a pool of tasks hidden from routine planning, so
their visibility windows are real ones. Their value decays with the delay to
observation; without the decay, a plan that serves an urgent request eleven
hours late scores the same as one that serves it on the next pass, and no
objective-driven method would have a reason to prefer the first.

None of these rules is part of EOS-Bench's constraint model. They are enforced
by `Plan` and checked separately in `dynamic.violations`, alongside the replay
through the benchmark's model.

Urgent requests can also be replayed from NASA FIRMS fire detections
(`kepler/data/firms.py`): fires first seen inside the scenario's horizon become
targets, revealed at their detection time, with windows from the same Orekit
code. This applies to generated scenarios only, because the released dataset's
windows come from an unknown orbit epoch.

## Repair

`kepler/repair.py` works outwards from the tasks a disruption touched:

- place each directly in its earliest free slot;
- for one that is still out, or an urgent task that missed an earlier pass,
  evict up to two blocking observations, take the slot and re-place the evicted
  ones elsewhere;
- give an evicted task that found no slot the same treatment, up to three
  links from the original disruption.

A move is accepted only if the objective strictly rises, so the search
terminates and never trades stability for nothing. When the blocker is an
orbit budget, not a neighbour in time, the candidates for eviction are the
least valuable observations charged to that orbit.

The repair records which task displaced which. Together with the event that
started it, that is enough to state a reason for every assignment that changed.

The four parameters (evictions per move, chain depth, start times tried per
window, orbit-swap candidates) were swept on development disruptions. Every
setting from half to double the defaults lands within 0.04% of the same
objective, so the defaults were kept and nothing was tuned.

*Alternatives:* re-solve everything not frozen (a time-capped MIP, kept as a
baseline), or restart ALNS from the current plan (the main baseline). Both
treat the whole remaining horizon as open, which costs time in proportion to
the plan, not the disruption, and moves observations that had no reason to move.

## Baselines

A comparison is only as good as its baseline, so:

- warm-started ALNS runs on the same `Plan` structure as the repair, which
  removes the data-structure advantage from the comparison;
- it re-offers every removed task, and prefers a task's original slot when that
  is as good as any other, so it is not made to look unstable;
- its parameters are tuned on the development split by its own objective at a
  fixed time budget, independent of the repair solver;
- the benchmark's own solvers are also run unmodified and reported.

## Testing

- **Equivalence with the benchmark.** Fast feasibility rules against
  EOS-Bench's, on its own scenario, thousands of random placements.
- **Invariants.** Every replanner, on random small worlds and every event
  type: no dynamic-rule violations, a clean replay through the benchmark's
  model, an objective equal to the sum of its parts.
- **An exact referee.** On small worlds the MIP with a one-second start grid is
  exact and proves optimality. No other method may beat it, which checks the
  feasibility logic of all of them and the MIP's formulation at once.
- **Regression gate.** CI replays fixed disruptions and fails a change that
  loses more than 5% of objective or does more than 5% extra work. Work is
  counted in feasibility probes, the operation replan time is made of, because
  the count is exact while wall time on a busy machine varied by 45% between
  identical runs. Wall time is still checked against a 2x bound.
