//go:build integration

package proposal_test

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/coordinator"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/proposal"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
	"github.com/arhaamatiq/kepler/backend/internal/testdb"
)

// planner stands in for the solver: every event moves the plan on by one
// version and one point of objective, unless told to refuse.
type planner struct{ refuse string }

func (p *planner) Replan(_ context.Context, st store.State, env event.Envelope) (store.Result, error) {
	if p.refuse != "" {
		return store.Result{}, &solver.ErrRejected{Reason: p.refuse}
	}
	if env.Event.TimeS < st.NowS { // as the real solver does
		return store.Result{}, &solver.ErrRejected{Reason: "event is older than the plan's clock"}
	}
	return store.Result{
		BaseVersion: st.Version, Description: "priority of M1 set to 9", ObjectiveBefore: st.Objective, ObjectiveAfter: st.Objective + 1,
		Changes: json.RawMessage(`[{"task":"M1","kind":"scheduled","before":null,"after":null,"reason":"test"}]`),
		State:   &store.State{Scenario: st.Scenario, Version: st.Version + 1, NowS: env.Event.TimeS, Objective: st.Objective + 1, Snapshot: []byte("p")},
	}, nil
}

// rig is a proposal service over a real database, with the Kafka hop replaced
// by a slice and the coordinator run by hand.
type rig struct {
	*proposal.Service
	st        *store.Store
	planner   *planner
	scenario  string
	submitted []event.Envelope
	down      bool
}

func setup(t *testing.T) *rig {
	t.Helper()
	r := &rig{st: testdb.Open(t), planner: &planner{}, scenario: "test-" + uuid.NewString()}
	if _, err := r.st.Seed(context.Background(), store.State{Scenario: r.scenario, NowS: 600, Snapshot: []byte("v0")}); err != nil {
		t.Fatal(err)
	}
	r.Service = &proposal.Service{Store: r.st, Planner: r.planner, Submit: func(_ context.Context, env event.Envelope) error {
		if r.down {
			return errors.New("broker unavailable")
		}
		r.submitted = append(r.submitted, env)
		return nil
	}}
	return r
}

// deliver hands an event to the coordinator, as the Kafka consumer would.
func (r *rig) deliver(t *testing.T, env event.Envelope) {
	t.Helper()
	c := &coordinator.Coordinator{Plans: r.st, Planner: r.planner, PlansTopic: "kepler.plan-changes"}
	if _, err := c.Handle(context.Background(), store.Source{}, env); err != nil {
		t.Fatal(err)
	}
}

func (r *rig) version(t *testing.T) int64 {
	t.Helper()
	st, err := r.st.State(context.Background(), r.scenario)
	if err != nil {
		t.Fatal(err)
	}
	return st.Version
}

func (r *rig) propose(t *testing.T) *store.Proposal {
	t.Helper()
	p, err := r.Propose(context.Background(), r.scenario, "operator-assistant", "flood survey",
		event.Disruption{Type: event.Priority, Task: "M1", Priority: 9})
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func TestAProposalChangesNothingUntilAPersonConfirmsIt(t *testing.T) {
	r, ctx := setup(t), context.Background()
	p := r.propose(t)

	if p.Status != store.ProposalPending || p.BaseVersion != 0 || p.ObjectiveAfter != p.ObjectiveBefore+1 {
		t.Fatalf("proposal: %+v", p)
	}
	if r.version(t) != 0 || len(r.submitted) != 0 {
		t.Fatalf("proposing touched the plan: version %d, %d submitted", r.version(t), len(r.submitted))
	}

	done, err := r.Confirm(ctx, p.ID, "duty-officer")
	if err != nil || done.Status != store.ProposalConfirmed || *done.DecidedBy != "duty-officer" {
		t.Fatalf("confirm: %+v, %v", done, err)
	}
	env := r.submitted[0]
	if env.ID != p.ID || env.Event.TimeS != 600 || env.Event.Origin.ProposedBy != "operator-assistant" || env.Event.Origin.ConfirmedBy != "duty-officer" {
		t.Fatalf("submitted: %+v origin %+v", env, env.Event.Origin)
	}

	// From here it is an ordinary event, and the audit entry it leaves says
	// who asked and who approved.
	r.deliver(t, env)
	if r.version(t) != 1 {
		t.Fatalf("plan version %d after delivery", r.version(t))
	}
	rows, err := r.st.Audit(ctx, r.scenario, 0, 10)
	if err != nil || len(rows) != 1 {
		t.Fatalf("audit: %d rows, %v", len(rows), err)
	}
	for _, want := range []string{p.ID.String(), `"proposed_by":"operator-assistant"`, `"confirmed_by":"duty-officer"`, "flood survey"} {
		if !strings.Contains(string(rows[0].Entry), want) {
			t.Errorf("audit entry lacks %s: %s", want, rows[0].Entry)
		}
	}

	// Confirming again, or redelivering, does nothing more.
	if again, err := r.Confirm(ctx, p.ID, "someone else"); err != nil || *again.DecidedBy != "duty-officer" || len(r.submitted) != 1 {
		t.Fatalf("second confirm: %+v, %v, %d submitted", again, err, len(r.submitted))
	}
	r.deliver(t, env)
	if r.version(t) != 1 {
		t.Fatalf("redelivery moved the plan to version %d", r.version(t))
	}
}

func TestAPreviewOfAnOlderPlanIsRefreshedBeforeItCanBeConfirmed(t *testing.T) {
	r, ctx := setup(t), context.Background()
	p := r.propose(t)
	r.deliver(t, event.Envelope{ID: uuid.New(), Scenario: r.scenario, Event: event.Disruption{Type: event.Outage, TimeS: 700, Satellites: []string{"S1"}}})

	_, err := r.Confirm(ctx, p.ID, "duty-officer")
	var moved *proposal.ErrMoved
	if !errors.As(err, &moved) || moved.Proposal.BaseVersion != 1 || moved.Proposal.Status != store.ProposalPending || len(r.submitted) != 0 {
		t.Fatalf("confirm against a moved plan: %v, %d submitted", err, len(r.submitted))
	}
	if moved.Proposal.ObjectiveBefore != 1 || moved.Proposal.ObjectiveAfter != 2 {
		t.Fatalf("preview was not recomputed: %+v", moved.Proposal)
	}
	if done, err := r.Confirm(ctx, p.ID, "duty-officer"); err != nil || done.Status != store.ProposalConfirmed || len(r.submitted) != 1 {
		t.Fatalf("confirming the fresh preview: %+v, %v", done, err)
	}
}

func TestAProposalThePlanHasOutgrownExpires(t *testing.T) {
	r, ctx := setup(t), context.Background()
	p := r.propose(t)
	r.deliver(t, event.Envelope{ID: uuid.New(), Scenario: r.scenario, Event: event.Disruption{Type: event.Outage, TimeS: 700, Satellites: []string{"S1"}}})
	r.planner.refuse = "M1 has already been observed"

	if _, err := r.Confirm(ctx, p.ID, "duty-officer"); !errors.Is(err, proposal.ErrDecided) || !strings.Contains(err.Error(), "already been observed") {
		t.Fatalf("confirm: %v", err)
	}
	if got, _ := r.st.Proposal(ctx, p.ID); got.Status != store.ProposalExpired || len(r.submitted) != 0 {
		t.Fatalf("proposal: %+v, %d submitted", got, len(r.submitted))
	}
}

func TestARejectedProposalCannotBeConfirmed(t *testing.T) {
	r, ctx := setup(t), context.Background()
	p := r.propose(t)
	if got, err := r.Reject(ctx, p.ID, "duty-officer"); err != nil || got.Status != store.ProposalRejected {
		t.Fatalf("reject: %+v, %v", got, err)
	}
	if _, err := r.Confirm(ctx, p.ID, "duty-officer"); !errors.Is(err, proposal.ErrDecided) || len(r.submitted) != 0 {
		t.Fatalf("confirm after reject: %v", err)
	}
	if _, err := r.Confirm(ctx, uuid.New(), "duty-officer"); !errors.Is(err, proposal.ErrNotFound) {
		t.Fatalf("confirm of nothing: %v", err)
	}
}

func TestAConfirmationSurvivesFailingHalfway(t *testing.T) {
	r, ctx := setup(t), context.Background()

	// The broker is down: nothing is submitted and the proposal stays open.
	p := r.propose(t)
	r.down = true
	if _, err := r.Confirm(ctx, p.ID, "duty-officer"); err == nil {
		t.Fatal("confirm succeeded with the broker down")
	}
	if got, _ := r.st.Proposal(ctx, p.ID); got.Status != store.ProposalPending {
		t.Fatalf("proposal: %+v", got)
	}
	r.down = false

	// The event was handled but the confirmation was never recorded: the
	// next attempt records it without submitting a second time.
	d := event.Disruption{Type: event.Priority, Task: "M1", Priority: 9, TimeS: 600}
	r.deliver(t, event.Envelope{ID: p.ID, Scenario: r.scenario, Event: d})
	if done, err := r.Confirm(ctx, p.ID, "duty-officer"); err != nil || done.Status != store.ProposalConfirmed || len(r.submitted) != 0 {
		t.Fatalf("confirm after the event landed: %+v, %v, %d submitted", done, err, len(r.submitted))
	}
}

func TestWhatTheSolverRefusesIsNeverFiled(t *testing.T) {
	r, ctx := setup(t), context.Background()
	r.planner.refuse = "not unrevealed urgent tasks: M1"
	_, err := r.Propose(ctx, r.scenario, "operator-assistant", "", event.Disruption{Type: event.Urgent, Tasks: []string{"M1"}})
	var invalid *proposal.ErrInvalid
	if !errors.As(err, &invalid) {
		t.Fatalf("propose: %v", err)
	}
	if open, _ := r.st.Proposals(ctx, r.scenario, "", 10); len(open) != 0 {
		t.Fatalf("%d proposals filed", len(open))
	}
	// Shape errors are caught before the solver is asked at all.
	r.planner.refuse = ""
	if _, err := r.Propose(ctx, r.scenario, "a", "", event.Disruption{Type: event.Priority, Task: "M1"}); !errors.As(err, &invalid) {
		t.Fatalf("priority 0: %v", err)
	}
}

// The plan can move between the confirmation and the coordinator reaching the
// event. A decision does not go stale the way a report of the past does.
func TestAConfirmedProposalTakesEffectAtThePlansClock(t *testing.T) {
	r, ctx := setup(t), context.Background()
	p := r.propose(t)
	if _, err := r.Confirm(ctx, p.ID, "duty-officer"); err != nil {
		t.Fatal(err)
	}
	// Another event is handled first and moves the clock from 600 to 900.
	r.deliver(t, event.Envelope{ID: uuid.New(), Scenario: r.scenario, Event: event.Disruption{Type: event.Outage, TimeS: 900, Satellites: []string{"S1"}}})
	r.deliver(t, r.submitted[0])

	if r.version(t) != 2 {
		t.Fatalf("plan version %d: the confirmed proposal was not applied", r.version(t))
	}
	handled, err := r.st.EventByID(ctx, p.ID)
	if err != nil || handled.Outcome != "committed" || handled.TimeS != 900 {
		t.Fatalf("event: %+v, %v", handled, err)
	}
	// An ordinary event from the past is still refused.
	late := event.Envelope{ID: uuid.New(), Scenario: r.scenario, Event: event.Disruption{Type: event.Outage, TimeS: 100, Satellites: []string{"S1"}}}
	r.deliver(t, late)
	if got, _ := r.st.EventByID(ctx, late.ID); got.Outcome != "rejected" {
		t.Fatalf("late event: %+v", got)
	}
}
