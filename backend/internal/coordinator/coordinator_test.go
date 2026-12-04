//go:build integration

package coordinator_test

import (
	"context"
	"encoding/json"
	"errors"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/coordinator"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
	"github.com/arhaamatiq/kepler/backend/internal/testdb"
)

// planner stands in for the solver: it advances whatever plan it is shown by
// one version, after running an optional hook.
type planner struct {
	calls  atomic.Int64
	before func(st store.State) error
}

func (p *planner) Replan(_ context.Context, st store.State, _ event.Envelope) (store.Result, error) {
	p.calls.Add(1)
	if p.before != nil {
		if err := p.before(st); err != nil {
			return store.Result{}, err
		}
	}
	return advance(st), nil
}

func advance(st store.State) store.Result {
	return store.Result{
		BaseVersion: st.Version, Description: "test event", ObjectiveBefore: st.Objective, ObjectiveAfter: st.Objective,
		SolverMs: 2, Changes: json.RawMessage(`[]`),
		State: &store.State{Scenario: st.Scenario, Version: st.Version + 1, NowS: st.NowS + 1, Objective: st.Objective, Snapshot: []byte("p")},
	}
}

func setup(t *testing.T, p *planner) (*coordinator.Coordinator, *store.Store, string) {
	t.Helper()
	st := testdb.Open(t)
	scenario := "test-" + uuid.NewString()
	if _, err := st.Seed(context.Background(), store.State{Scenario: scenario, Snapshot: []byte("v0")}); err != nil {
		t.Fatal(err)
	}
	return &coordinator.Coordinator{Plans: st, Planner: p, PlansTopic: "kepler.plan-changes"}, st, scenario
}

func envelope(scenario string) event.Envelope {
	return event.Envelope{ID: uuid.New(), Scenario: scenario, ReceivedAt: time.Now().UTC(),
		Event: event.Disruption{Type: event.Outage, TimeS: 10, Satellites: []string{"S1"}}}
}

func src(scenario string, offset int64) store.Source {
	return store.Source{Consumer: "c-" + scenario, Topic: "t", Offset: offset}
}

func TestRedeliveryCommitsOnceAndSkipsTheSolver(t *testing.T) {
	p := &planner{}
	c, st, scenario := setup(t, p)
	ctx, env := context.Background(), envelope(scenario)

	first, err := c.Handle(ctx, src(scenario, 0), env)
	if err != nil || first.Outcome != store.Committed {
		t.Fatalf("first delivery: %+v, %v", first, err)
	}
	for offset := int64(1); offset <= 3; offset++ { // the same event delivered three more times
		again, err := c.Handle(ctx, src(scenario, offset), env)
		if err != nil || again.Outcome != store.Duplicate {
			t.Fatalf("redelivery: %+v, %v", again, err)
		}
	}
	if state, _ := st.State(ctx, scenario); state.Version != 1 {
		t.Fatalf("want one commit, plan is at v%d", state.Version)
	}
	if p.calls.Load() != 1 {
		t.Fatalf("solver called %d times for one event", p.calls.Load())
	}
	if offsets, _ := st.Offsets(ctx, "c-"+scenario, "t"); offsets[0] != 4 {
		t.Fatalf("offset should have passed every delivery, got %d", offsets[0])
	}
}

func TestSolverFailureCommitsNothingAndARetrySucceeds(t *testing.T) {
	down := true
	p := &planner{before: func(store.State) error {
		if down {
			return errors.New("connection refused")
		}
		return nil
	}}
	c, st, scenario := setup(t, p)
	ctx, env := context.Background(), envelope(scenario)

	if _, err := c.Handle(ctx, src(scenario, 0), env); err == nil {
		t.Fatal("a solver outage must surface as an error so the record is retried")
	}
	if rec, _ := st.EventByID(ctx, env.ID); rec != nil {
		t.Fatal("event recorded as handled although the solver never answered")
	}
	if offsets, _ := st.Offsets(ctx, "c-"+scenario, "t"); len(offsets) != 0 {
		t.Fatal("offset moved past an unhandled event")
	}

	down = false
	done, err := c.Handle(ctx, src(scenario, 0), env)
	if err != nil || done.Outcome != store.Committed {
		t.Fatalf("retry: %+v, %v", done, err)
	}
}

func TestEventTheSolverRefusesIsRecordedAndPassed(t *testing.T) {
	p := &planner{before: func(store.State) error { return &solver.ErrRejected{Reason: "event is older than the plan clock"} }}
	c, st, scenario := setup(t, p)
	ctx, env := context.Background(), envelope(scenario)

	done, err := c.Handle(ctx, src(scenario, 5), env)
	if err != nil || done.Outcome != store.Rejected {
		t.Fatalf("want rejected, got %+v, %v", done, err)
	}
	rec, _ := st.EventByID(ctx, env.ID)
	if rec == nil || rec.Detail != "event is older than the plan clock" {
		t.Fatalf("rejection reason not recorded: %+v", rec)
	}
	if offsets, _ := st.Offsets(ctx, "c-"+scenario, "t"); offsets[0] != 6 {
		t.Fatal("a refused event must not block the partition")
	}
}

// While the solver is working, another writer commits. The result is for a
// plan that no longer exists and must be thrown away, then recomputed.
func TestStaleResultIsRecomputedOnTheCurrentPlan(t *testing.T) {
	var c *coordinator.Coordinator
	var st *store.Store
	var scenario string
	interfered, stale := false, 0
	p := &planner{}
	p.before = func(current store.State) error {
		if !interfered {
			interfered = true
			rival := store.Event{ID: uuid.New(), Scenario: scenario, Kind: "urgent", Payload: json.RawMessage(`{}`), ReceivedAt: time.Now().UTC()}
			if _, _, err := st.Apply(context.Background(), store.Source{}, rival, advance(current), c.PlansTopic); err != nil {
				return err
			}
		}
		return nil
	}
	c, st, scenario = setup(t, p)
	c.Hooks.Stale = func() { stale++ }
	ctx := context.Background()

	done, err := c.Handle(ctx, src(scenario, 0), envelope(scenario))
	if err != nil || done.Outcome != store.Committed {
		t.Fatalf("want committed after recomputing, got %+v, %v", done, err)
	}
	if stale != 1 || p.calls.Load() != 2 {
		t.Fatalf("want 1 stale result and 2 solver calls, got %d and %d", stale, p.calls.Load())
	}
	changes, _ := st.Changes(ctx, scenario, 0, 10)
	if len(changes) != 2 || changes[1].BaseVersion != 1 || changes[1].Version != 2 {
		t.Fatalf("the event must land on top of the rival's version: %+v", changes)
	}
	if n, err := st.VerifyAudit(ctx, scenario); err != nil || n != 2 {
		t.Fatalf("audit chain: %d entries, %v", n, err)
	}
}
