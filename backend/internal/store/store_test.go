//go:build integration

package store_test

import (
	"context"
	"encoding/json"
	"errors"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/store"
	"github.com/arhaamatiq/kepler/backend/internal/testdb"
)

const plansTopic = "kepler.plan-changes"

func open(t *testing.T) *store.Store { return testdb.Open(t) }

// seeded returns a fresh scenario with a version-0 plan, so tests never share rows.
func seeded(t *testing.T, st *store.Store) string {
	t.Helper()
	scenario := "test-" + uuid.NewString()
	if _, err := st.Seed(context.Background(), store.State{Scenario: scenario, Objective: 100, Snapshot: []byte("v0")}); err != nil {
		t.Fatal(err)
	}
	return scenario
}

func newEvent(scenario string) store.Event {
	return store.Event{ID: uuid.New(), Scenario: scenario, Kind: "outage", TimeS: 60,
		Payload: json.RawMessage(`{"type":"outage"}`), ReceivedAt: time.Now().UTC()}
}

func next(scenario string, base int64) store.Result {
	return store.Result{
		BaseVersion: base, Description: "outage of S1", ObjectiveBefore: 90, ObjectiveAfter: 95, SolverMs: 1.5,
		Changes: json.RawMessage(`[{"task":"T1","kind":"moved","reason":"re-planned"}]`),
		State:   &store.State{Scenario: scenario, Version: base + 1, NowS: 60, Objective: 95, Snapshot: []byte("next")},
	}
}

func source(scenario string, offset int64) store.Source {
	return store.Source{Consumer: "c-" + scenario, Topic: "t", Partition: 0, Offset: offset}
}

func count(t *testing.T, st *store.Store, query string, args ...any) int {
	t.Helper()
	var n int
	if err := st.Pool().QueryRow(context.Background(), query, args...).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

func TestApplyCommitsPlanVersionAuditOutboxAndOffsetTogether(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	ev := newEvent(scenario)

	outcome, change, err := st.Apply(ctx, source(scenario, 41), ev, next(scenario, 0), plansTopic)
	if err != nil || outcome != store.Committed {
		t.Fatalf("want committed, got %v, %v", outcome, err)
	}
	if change.Version != 1 || change.EventID != ev.ID || change.CommittedAt.IsZero() {
		t.Fatalf("unexpected plan change: %+v", change)
	}
	state, _ := st.State(ctx, scenario)
	if state.Version != 1 || string(state.Snapshot) != "next" || state.NowS != 60 {
		t.Fatalf("plan state not advanced: %+v", state)
	}
	offsets, _ := st.Offsets(ctx, "c-"+scenario, "t")
	if offsets[0] != 42 {
		t.Fatalf("want next offset 42, got %d", offsets[0])
	}
	if n := count(t, st, `SELECT count(*) FROM outbox WHERE key = $1 AND published_at IS NULL`, scenario); n != 1 {
		t.Fatalf("want 1 outbox row, got %d", n)
	}
	if n, err := st.VerifyAudit(ctx, scenario); err != nil || n != 1 {
		t.Fatalf("audit chain: %d entries, %v", n, err)
	}
}

func TestRedeliveredEventOnlyMovesTheOffset(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	ev := newEvent(scenario)
	if _, _, err := st.Apply(ctx, source(scenario, 7), ev, next(scenario, 0), plansTopic); err != nil {
		t.Fatal(err)
	}

	// Same event again, as after a crash between commit and the next poll, or
	// a producer retry that landed at a later offset.
	outcome, change, err := st.Apply(ctx, source(scenario, 8), ev, next(scenario, 1), plansTopic)
	if err != nil || outcome != store.Duplicate || change != nil {
		t.Fatalf("want duplicate with no change, got %v, %v, %v", outcome, change, err)
	}
	if state, _ := st.State(ctx, scenario); state.Version != 1 {
		t.Fatalf("duplicate advanced the plan to v%d", state.Version)
	}
	if offsets, _ := st.Offsets(ctx, "c-"+scenario, "t"); offsets[0] != 9 {
		t.Fatalf("duplicate must still advance the offset, got %d", offsets[0])
	}
	if n := count(t, st, `SELECT count(*) FROM plan_versions WHERE scenario = $1`, scenario); n != 1 {
		t.Fatalf("want 1 version, got %d", n)
	}
}

func TestStaleResultIsDiscardedAndLeavesNoTrace(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	if _, _, err := st.Apply(ctx, source(scenario, 0), newEvent(scenario), next(scenario, 0), plansTopic); err != nil {
		t.Fatal(err)
	}

	late := newEvent(scenario)
	_, _, err := st.Apply(ctx, source(scenario, 1), late, next(scenario, 0), plansTopic) // computed from v0; plan is at v1
	if !errors.Is(err, store.ErrStale) {
		t.Fatalf("want ErrStale, got %v", err)
	}
	if rec, _ := st.EventByID(ctx, late.ID); rec != nil {
		t.Fatal("a discarded result must not record its event as handled")
	}
	if offsets, _ := st.Offsets(ctx, "c-"+scenario, "t"); offsets[0] != 1 {
		t.Fatalf("a discarded result must not move the offset, got %d", offsets[0])
	}
	if n, err := st.VerifyAudit(ctx, scenario); err != nil || n != 1 {
		t.Fatalf("audit chain: %d entries, %v", n, err)
	}
}

func TestRejectedEventIsRecordedButChangesNoPlan(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	ev := newEvent(scenario)

	outcome, change, err := st.Apply(ctx, source(scenario, 3), ev,
		store.Result{BaseVersion: 0, Detail: "event is older than the plan clock"}, plansTopic)
	if err != nil || outcome != store.Rejected || change != nil {
		t.Fatalf("want rejected, got %v, %v, %v", outcome, change, err)
	}
	rec, _ := st.EventByID(ctx, ev.ID)
	if rec == nil || rec.Outcome != "rejected" || rec.Version != nil {
		t.Fatalf("rejection not recorded: %+v", rec)
	}
	if state, _ := st.State(ctx, scenario); state.Version != 0 {
		t.Fatal("a rejected event changed the plan")
	}
	if n, err := st.VerifyAudit(ctx, scenario); err != nil || n != 1 {
		t.Fatalf("a rejection must be audited: %d entries, %v", n, err)
	}
	if n := count(t, st, `SELECT count(*) FROM outbox WHERE key = $1`, scenario); n != 0 {
		t.Fatal("a rejection must not announce a plan change")
	}
}

// Many writers race to commit on top of the same version. Exactly one may
// win each round; the plan, its history and the audit chain must agree.
func TestConcurrentWritersCommitOnePlanPerVersion(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	const writers, rounds = 8, 10

	for round := int64(0); round < rounds; round++ {
		var wg sync.WaitGroup
		var mu sync.Mutex
		won, stale := 0, 0
		for w := 0; w < writers; w++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				_, _, err := st.Apply(ctx, store.Source{}, newEvent(scenario), next(scenario, round), plansTopic)
				mu.Lock()
				defer mu.Unlock()
				switch {
				case err == nil:
					won++
				case errors.Is(err, store.ErrStale):
					stale++
				default:
					t.Errorf("unexpected error: %v", err)
				}
			}()
		}
		wg.Wait()
		if won != 1 || stale != writers-1 {
			t.Fatalf("round %d: want 1 winner and %d stale, got %d and %d", round, writers-1, won, stale)
		}
	}
	if state, _ := st.State(ctx, scenario); state.Version != rounds {
		t.Fatalf("want v%d, got v%d", rounds, state.Version)
	}
	if n, err := st.VerifyAudit(ctx, scenario); err != nil || n != rounds {
		t.Fatalf("audit chain: %d entries, %v", n, err)
	}
}

func TestAuditLogRefusesUpdateAndDelete(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	if _, _, err := st.Apply(ctx, store.Source{}, newEvent(scenario), next(scenario, 0), plansTopic); err != nil {
		t.Fatal(err)
	}
	for _, stmt := range []string{
		`UPDATE audit_log SET entry = '{}' WHERE scenario = $1`,
		`DELETE FROM audit_log WHERE scenario = $1`,
	} {
		if _, err := st.Pool().Exec(ctx, stmt, scenario); err == nil {
			t.Fatalf("%q succeeded on an append-only table", stmt)
		}
	}
}

func TestOutboxPublishesEachRowOnceAcrossRelays(t *testing.T) {
	st, ctx := open(t), context.Background()
	scenario := seeded(t, st)
	const n = 20
	for v := int64(0); v < n; v++ {
		if _, _, err := st.Apply(ctx, store.Source{}, newEvent(scenario), next(scenario, v), plansTopic); err != nil {
			t.Fatal(err)
		}
	}

	// A publish that fails must leave its rows for the next attempt.
	if _, err := st.PublishOutbox(ctx, 5, func([]store.OutboxMessage) error { return errors.New("broker down") }); err == nil {
		t.Fatal("publish error was swallowed")
	}

	var mu sync.Mutex
	seen := map[int64]int{}
	var wg sync.WaitGroup
	for r := 0; r < 4; r++ { // four relays draining at once
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				got, err := st.PublishOutbox(ctx, 3, func(msgs []store.OutboxMessage) error {
					mu.Lock()
					defer mu.Unlock()
					for _, m := range msgs {
						if m.Key == scenario {
							seen[m.ID]++
						}
					}
					return nil
				})
				if err != nil || got == 0 {
					return
				}
			}
		}()
	}
	wg.Wait()
	// Other tests' rows share the table; drain whatever is left for this key.
	for count(t, st, `SELECT count(*) FROM outbox WHERE key = $1 AND published_at IS NULL`, scenario) > 0 {
		st.PublishOutbox(ctx, 100, func(msgs []store.OutboxMessage) error { //nolint:errcheck
			for _, m := range msgs {
				if m.Key == scenario {
					seen[m.ID]++
				}
			}
			return nil
		})
	}
	if len(seen) != n {
		t.Fatalf("want %d rows published, got %d", n, len(seen))
	}
	for id, times := range seen {
		if times != 1 {
			t.Fatalf("outbox row %d published %d times while relays ran concurrently", id, times)
		}
	}
}
