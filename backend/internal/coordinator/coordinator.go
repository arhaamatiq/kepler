// Package coordinator turns disruptions into committed plan versions.
package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// Planner computes what an event does to a plan. The gRPC solver client is the
// real one; tests substitute their own.
type Planner interface {
	Replan(ctx context.Context, st store.State, ev event.Envelope) (store.Result, error)
}

// Plans is the part of the store the coordinator needs.
type Plans interface {
	State(ctx context.Context, scenario string) (store.State, error)
	EventByID(ctx context.Context, id uuid.UUID) (*store.EventRecord, error)
	Apply(ctx context.Context, src store.Source, ev store.Event, res store.Result, plansTopic string) (store.Outcome, *store.PlanChange, error)
}

// Hooks lets the caller observe outcomes without the coordinator knowing
// about metrics.
type Hooks struct {
	Stale func() // a result was discarded because the plan had moved
}

// Handled reports how one event ended.
type Handled struct {
	Outcome store.Outcome
	Solver  time.Duration // time spent inside the solver, zero if it was not called
}

type Coordinator struct {
	Plans      Plans
	Planner    Planner
	PlansTopic string
	Hooks      Hooks
	// MaxStaleRetries bounds how often one event is recomputed because the
	// plan moved underneath it. Under a single coordinator it never happens;
	// it matters when another writer shares the scenario.
	MaxStaleRetries int
}

// Handle carries one disruption through to a committed outcome. It is safe to
// call again with the same event: the second call changes nothing but the
// offset. An error means nothing was committed and the call should be retried.
func (c *Coordinator) Handle(ctx context.Context, src store.Source, env event.Envelope) (Handled, error) {
	started := time.Now()
	payload, err := json.Marshal(env.Event)
	if err != nil {
		return Handled{}, err
	}
	ev := store.Event{
		ID: env.ID, Scenario: env.Scenario, Kind: env.Event.Type, TimeS: env.Event.TimeS,
		Payload: payload, ReceivedAt: env.ReceivedAt,
	}

	// A redelivery skips the solver; Apply still runs so the offset advances.
	if seen, err := c.Plans.EventByID(ctx, env.ID); err != nil {
		return Handled{}, err
	} else if seen != nil {
		outcome, _, err := c.Plans.Apply(ctx, src, ev, store.Result{}, c.PlansTopic)
		return Handled{Outcome: outcome}, err
	}

	retries := c.MaxStaleRetries
	if retries <= 0 {
		retries = 5
	}
	for attempt := 0; attempt <= retries; attempt++ {
		st, err := c.Plans.State(ctx, env.Scenario)
		if err != nil {
			return Handled{}, err
		}
		// A confirmed proposal is a decision, not a report of something that
		// happened at a moment in the past. If other events have moved the
		// plan's clock on since it was previewed, it takes effect now.
		if env.Event.Origin != nil && env.Event.TimeS < st.NowS {
			env.Event.TimeS, ev.TimeS = st.NowS, st.NowS
			if ev.Payload, err = json.Marshal(env.Event); err != nil {
				return Handled{}, err
			}
		}
		res, err := c.Planner.Replan(ctx, st, env)
		var rejected *solver.ErrRejected
		switch {
		case errors.As(err, &rejected):
			// The event itself is the problem. Record that and move on;
			// retrying would block every event behind it for nothing.
			res = store.Result{BaseVersion: st.Version, Detail: rejected.Reason,
				ObjectiveBefore: st.Objective, ObjectiveAfter: st.Objective}
		case err != nil:
			return Handled{}, fmt.Errorf("solver: %w", err)
		}

		outcome, change, err := c.Plans.Apply(ctx, src, ev, res, c.PlansTopic)
		if errors.Is(err, store.ErrStale) {
			// Someone else committed while the solver was working. The
			// result describes a plan that no longer exists: drop it.
			slog.Warn("discarding stale result", "scenario", env.Scenario, "event", env.ID, "base_version", res.BaseVersion)
			if c.Hooks.Stale != nil {
				c.Hooks.Stale()
			}
			continue
		}
		if err != nil {
			return Handled{}, err
		}
		if change != nil {
			slog.Info("plan committed", "scenario", env.Scenario, "version", change.Version, "event", change.Event,
				"solver_ms", res.SolverMs, "total_ms", time.Since(started).Milliseconds())
		} else if outcome == store.Rejected {
			slog.Info("event rejected", "scenario", env.Scenario, "event", env.ID, "reason", res.Detail)
		}
		return Handled{Outcome: outcome, Solver: time.Duration(res.SolverMs * float64(time.Millisecond))}, nil
	}
	return Handled{}, fmt.Errorf("event %s: plan kept moving after %d attempts", env.ID, retries+1)
}
