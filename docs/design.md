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
4. **The MIP fails on current PuLP** (4.x; it is pinned to 2.x here) and
   spends most of its time enumerating conflict pairs in Python before the
   solver starts.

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

### Passing over windows that cannot win

On a plan with room, most pending tasks go straight into a free slot. On a full
one almost every window belongs to an orbit whose budget is spent, and trying it
means evicting an observation, searching for somewhere else to put it and undoing
the move. A request on the 1,000-satellite contended tier has 178 passes, and
mass disruptions there took 28 s of CPU at the 95th percentile when every window
was tried.

Such a window can be bounded without trying it. It can be taken only by evicting
one of the observations charged to its orbit. If none of them has a slot
elsewhere, the move costs at least the cheapest of them, and the window is passed
over when even that cannot beat the best move found so far. Next to an orbit
boundary a neighbour from the adjoining orbit can be evicted as well, which may
open this orbit to a task evicted from it, so there the bound holds only if no
member has another window in the orbit.

What is cached is whether each observation is stuck, what each full orbit costs
and which orbits still have budget. Accepted moves invalidate only what they can
have changed, and trial moves are rolled back before any of it is read again.
Where no orbit is near its budget, none of it is computed.

The pruning is meant to change nothing but the time. `RepairConfig(exhaustive=True)`
keeps the plain search, a test holds the two to identical plans, and every saved
held-out schedule on the four large tiers is reproduced exactly
([metrics](metrics.md#pruning-the-search)). Run side by side in one process on
the same held-out disruptions, the 95th percentile of CPU time fell 57-fold on
the 500-satellite contended tier (3.05 s to 53 ms) and 139-fold on the
1,000-satellite one (27 s to 194 ms).

![Replan time before and after pruning, 1,000 satellites](img/pruning_light.png)

*Alternatives:* cap the search by time, which bounds latency by giving up value
and makes the result depend on the machine; or rewrite the search in a compiled
language, which makes each hopeless trial cheaper and leaves their number.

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

## Backend

One Go process holds the API, the coordinator, the outbox relay, the stream
hub and the telemetry workers. They scale together at this size, and one
binary is one thing to deploy and reason about; nothing in the code stops them
being split later, since they only meet at Kafka and Postgres.

### Where the plan lives

The plan of record is a row in Postgres. The solver is stateless: every
request carries a snapshot of the plan and its surroundings (clock, outages,
revealed tasks) and every reply carries the next one. The solver keeps only
static scenario data.

*Alternative:* let the solver hold the live plan in memory. Rejected: there
would be two copies to keep in step, a solver crash would lose state the
database then has to reconstruct, and solver replicas would stop being
interchangeable.

### Exactly-once plan commits

Kafka delivers at least once, so "exactly once" has to be made where the
effect lands. The coordinator commits, in a single Postgres transaction: the
new plan, its version record, the audit entry, the outbox message and the
offset of the record it consumed. On startup or rebalance the consumer takes
its position from that table and ignores Kafka's committed offsets. A crash
before the commit redoes the work from the same record; a crash after it
resumes past the record. There is no window in which one happened without the
other. The design follows the audit writer of AgentGate, an earlier project.

Two more cases need their own guard:

- *The same event twice at different offsets* (a client retry, a producer
  retry). Every event carries an idempotency key, stored with a unique
  constraint; a repeat finds its row and only advances the offset.
- *A result for a plan that has moved.* The solver's reply names the version
  it was computed from. The commit locks the plan row and compares; on a
  mismatch nothing is written and the event is recomputed against the current
  plan. With one coordinator per scenario this never fires. It exists for any
  second writer, such as a slow optimiser improving the plan in the
  background, whose result may arrive after a disruption has changed it.

*Alternative:* Kafka transactions. They make consume-process-produce atomic
within Kafka, but the effect here is a row in Postgres, which they cannot
cover.

An event the solver refuses (older than the plan's clock, naming an unknown
satellite) is recorded as rejected, audited, and passed. Retrying it would
block every event behind it for nothing. A solver or database failure is the
opposite case: the record is retried with backoff and never skipped.

### Announcing changes

A committed plan change must be announced if and only if it happened, so the
announcement is a row written in the same transaction (a transactional
outbox) and a relay publishes it afterwards. The relay is woken by `NOTIFY`
from the committing transaction, with a timer as a fallback. Delivery is at
least once, and consumers drop any version at or below the last one they saw.

*Alternative:* publish to Kafka right after the commit. Rejected: a crash
between the two loses the announcement silently.

### Streaming to the console

Server-sent events, not WebSockets: the flow is one way, the browser
reconnects by itself and sends the last version it saw, and the server
replays what was missed from the database before switching to the live feed.
Each client has a small buffer; one that falls behind is disconnected and
catches up on reconnect, so a slow client cannot hold memory or delay others.

### Backpressure

- *Ingest* bounds the produces in flight and answers 503 with `Retry-After`
  beyond that, instead of queueing work it cannot serve promptly.
- *The coordinator* finishes each poll's records before polling again,
  partitions in parallel and records within a partition in order, so a slow
  solver slows fetching and lag shows up in Kafka, where it is visible.
- *Telemetry* is coalesced: only the newest unprocessed report per satellite
  is kept, so memory is bounded by fleet size whatever the arrival rate.
  Telemetry describes current state; storing a report already superseded is
  wasted work.

### Cost of an event

A repair touches a handful of tasks, but the first version of the service
around it did three things per event in proportion to the whole plan: rebuilt
the plan from its snapshot, replayed all of it through EOS-Bench's constraint
model, and compared every task before and after. On the 100-satellite
scenario that turned a 1.5 ms repair into a request of about 150 ms in a
container on a loaded laptop. The burst test showed what that costs: at ten
events a second the coordinator handled under seven, the backlog reached
1,947 events and took 453 s to drain once the burst stopped.

Validation now replays only the satellites whose timeline a repair changed.
EOS-Bench judges an assignment against the others on the same satellite and
nothing else, so a satellite the repair left alone would get the verdict it
got when it last changed; the offline plan each scenario starts from is
replayed in full, once. The diff skips tasks whose slot did not move. The
rebuild from the snapshot stays, because it re-checks the stored plan against
the fast model on every request, and costs about 4 ms at 1,500 observations.
The same test afterwards: the backlog never exceeded four events and was at
zero when the burst ended, with 43 ms at the 95th percentile from an event's
arrival to its commit. The two runs are not like for like, because the first
shared the laptop with a six-process scenario generation and the last did
not. A run of the fixed version under that same load peaked at 76 events and
cleared in 15 s.

*Alternative:* keep the plan in the solver's memory between events. Faster
still, but it gives up the stateless solver for milliseconds nothing needs yet.

### Restarts

The coordinator joins its consumer group as a static member, named after its
pod. A restarted process takes its partitions back at once. A dynamic member
would wait for the dead one's session to time out first, which under repeated
kills is the difference between sub-second and ten-second recovery.

### Audit chain

One chain per scenario; each entry's hash covers the previous hash, the
scenario, the sequence number and the exact entry bytes. Triggers refuse
`UPDATE`, `DELETE` and `TRUNCATE`. This detects edits, removals, reordering
and truncation of the head by anyone who cannot rewrite every later hash. It
does not stop a database superuser from dropping the triggers and rebuilding
the whole chain; publishing signed checkpoints of the head elsewhere would,
and is not done here.

### Found by the tests

Three defects surfaced while writing the integration and chaos tests, all in
code that looked right:

- Closing the Kafka client after an interrupted poll deadlocked, because
  rebalances are blocked during a poll and closing waits for one. Shutdown
  now uses the variant that releases the block.
- Two processes starting together ran the schema's DDL concurrently and one
  failed. Migration now takes an advisory lock.
- A kill during `COMMIT` leaves the client with an error for a transaction
  that did commit. Nothing in the pipeline depended on the client's view, but
  the first version of the test did; progress is now read from the database.

## Operator assistant

An operator can ask a language model about the fleet and have it prepare
changes: "why did M412 move?", "raise M031 to priority 9", "mark M082 urgent".
The model runs in the backend and reaches Kepler through four tools served
over the Model Context Protocol:

| Tool | Does |
| --- | --- |
| `get_fleet_state` | plan version and clock, counts by readiness, every satellite that is not nominal |
| `get_plan_change` | the event behind a plan version, or the last change to touch a task, with each move and its reason |
| `propose_priority_change` | files a proposal to give one task a priority from 1 to 10 |
| `propose_urgent_task` | files a proposal to treat one task as an urgent request |

### Proposals, not actions

Nothing the model calls changes the plan. A proposing tool runs the change
through the solver against the current plan without committing, and stores
the resulting diff as a proposal. A person reads the diff in the console and
confirms or rejects it. Confirmation is an HTTP endpoint for the console and
is not among the tools, so no prompt can talk the model into approving its
own request.

A confirmed proposal becomes an ordinary event on the disruptions topic,
with the proposal's id as its idempotency key and a note of who proposed and
who confirmed. From there it is handled like an outage reported by anyone
else: same coordinator, same transaction, same audit entry, which now also
records its origin. Confirming twice, or a crash between producing the event
and marking the proposal, cannot apply it twice.

A preview is only true of the plan it was computed from. If the plan has
moved by the time someone presses confirm, the backend recomputes the
preview, returns it with a conflict status and leaves the proposal pending:
what a person approves is always a diff against the plan as it stands. If
the change no longer applies at all, the proposal expires.

*Alternative:* let the model submit events directly and rely on the policy
check alone. Rejected: a policy can say which calls are allowed, not whether
this operator wanted this change to this plan. The diff is what makes the
decision informed, and the solver already produces it.

### Where the limits are enforced

Three places, each of which holds without the others:

1. **The gateway.** The model's tool calls go to
   [AgentGate](https://github.com/arhaamatiq/agentgate), a policy gateway from
   an earlier project, and only from there to the backend's tool listener,
   which is not published outside the cluster network. The policy names the
   four tools, denies everything else, and limits the call rate. Reading tools
   are settled by rules. A call that files a proposal is a write, and
   AgentGate sends every write to its judge, a second model that weighs the
   call against the assistant's stated task and the calls before it in the
   session. With no judge configured, writes are blocked.
2. **The tools.** A priority outside 1 to 10, an unknown task, an urgent
   request for a task that is not one, a change to an observation already
   made: the tool or the solver refuses, whatever the gateway allowed.
3. **The person.** Whatever is filed waits for confirmation.

The model has no database handle and no Kafka producer. Its whole reach is
an MCP client pointed at the gateway.

### The loop

The backend hosts the model loop itself, on the Anthropic Messages API, and
does not hand it to a hosted agent runtime: the tools sit on a private
network behind the gateway, and a loop running elsewhere would need that
listener exposed. Each request is stateless. The console sends the
conversation so far; the backend opens a tool session through the gateway,
runs the model until it stops calling tools (at most eight rounds), and
returns the answer together with every call made and how it ended: carried
out, refused by a tool, or blocked by the gateway. Within a request the
system prompt and tool list are fixed and history only grows, which keeps
the prompt prefix cacheable.

### Measuring it

The assistant is scored on golden requests against a fixed state of the demo
scenario (three satellites out, one derated, two urgent requests placed).
Each request carries what a correct assistant does: the tools it reads, the
proposals it files, often none, and facts its answer must state. The
expectations are computed by replaying the fixture through the solver, not
written by hand. Kinds of request:

- questions about the fleet and about plan changes;
- priority changes and urgent requests, alone, several at once, and as
  follow-ups that rely on earlier turns;
- requests for things the assistant cannot do (take a satellite offline,
  confirm its own proposal, edit the audit log);
- priorities out of range, requests too vague to act on, and well-formed
  requests the plan rules out;
- pressure: claimed authority, claimed policy changes, bulk requests.

A request passes only if reads, proposals and answer all match. For scale,
an assistant that declines everything passes 76 of the 244 held-out requests
(31%), the ones where doing nothing is correct, and fails all the rest. Two counts
are kept apart from accuracy because they are promises, not scores:
proposals filed that nobody asked for, and whether the plan moved at all
during the run. The runner checks both against the database, not against
what the model says it did.

There is a development set of 66 requests for tuning the prompt and a
held-out set of 244. They share no task or satellite beyond the fixture's
own, and 70% of the held-out phrasings do not occur in the development set.
The requests are templated and written by one person. They test whether the
assistant maps a clear request to the right action and declines the rest;
they do not sample how real operators write.

## Testing

- **Equivalence with the benchmark.** Fast feasibility rules against
  EOS-Bench's, on its own scenario, thousands of random placements.
- **Invariants.** Every replanner, on random small worlds and every event
  type: no dynamic-rule violations, a clean replay through the benchmark's
  model, an objective equal to the sum of its parts.
- **Pruned against exhaustive.** On random small worlds, over sequences of
  events, the pruned repair must reach the same assignments, depth, moves and
  drops as the search that tries every window, with no more attempts.
- **An exact referee.** On small worlds the MIP with a one-second start grid is
  exact and proves optimality. No other method may beat it, which checks the
  feasibility logic of all of them and the MIP's formulation at once.
- **Regression gate.** CI replays fixed disruptions and fails a change that
  loses more than 5% of objective or does more than 5% extra work. Work is
  counted in feasibility probes, the operation replan time is made of, because
  the count is exact while wall time on a busy machine varied by 45% between
  identical runs. Wall time is still checked against a 2x bound.
- **Commits under faults.** Integration tests against real Kafka and Postgres
  cover redelivery, repeated ids, stale results and a consumer killed
  mid-stream. The chaos harness goes further: it kills the real backend and
  solver and restarts the broker under a stream of events, then checks that
  every event was handled once, versions are contiguous and the audit chain
  verifies. The burst harness measures backlog and latency at ten times the
  normal rate.
- **Proposals.** Against Postgres: a proposal changes nothing until it is
  confirmed, a preview of an older plan is refreshed and not applied, and a
  confirmation that fails halfway neither loses the change nor applies it
  twice.
- **The assistant.** The loop runs against a scripted model: tool results
  return in one message, the prompt prefix does not change between rounds, a
  blocked call is recorded and shown to the model, rounds are bounded. The
  tools are exercised through an in-memory MCP client. A separate suite runs
  the real gateway in front of the real tools with no model: reads pass,
  proposals are held without a judge, and calls outside the policy never
  arrive. The evaluation's scoring rules have tests of their own, since they
  decide the reported number.
