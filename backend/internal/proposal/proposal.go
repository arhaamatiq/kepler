// Package proposal holds changes an agent has asked for until a person
// decides on them.
//
// An agent cannot change the plan. What it can do is ask: the request is run
// through the solver against the current plan without committing anything,
// and the resulting diff is stored for a person to look at. If they confirm,
// the change enters the system as an ordinary event, on the same topic and
// through the same coordinator as a disruption reported by anyone else.
package proposal

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

var (
	ErrNotFound = errors.New("no such proposal")
	// ErrDecided means the proposal was already rejected or has expired.
	ErrDecided = errors.New("proposal is no longer pending")
)

// ErrMoved is returned by Confirm when the plan has changed since the
// preview was computed. The proposal carries a fresh preview and is still
// pending: what a person approves is always a diff against the current plan.
type ErrMoved struct{ Proposal *store.Proposal }

func (e *ErrMoved) Error() string {
	return fmt.Sprintf("the plan has moved to version %d since this was previewed", e.Proposal.BaseVersion)
}

// ErrInvalid means the solver refused the change for the current plan.
type ErrInvalid struct{ Reason string }

func (e *ErrInvalid) Error() string { return e.Reason }

// Store is the part of the database the service needs.
type Store interface {
	State(ctx context.Context, scenario string) (store.State, error)
	EventByID(ctx context.Context, id uuid.UUID) (*store.EventRecord, error)
	CreateProposal(ctx context.Context, p store.Proposal) (*store.Proposal, error)
	Proposal(ctx context.Context, id uuid.UUID) (*store.Proposal, error)
	RefreshProposal(ctx context.Context, p store.Proposal) (*store.Proposal, error)
	DecideProposal(ctx context.Context, id uuid.UUID, status, by string) (*store.Proposal, error)
}

// Planner previews what an event would do to a plan.
type Planner interface {
	Replan(ctx context.Context, st store.State, ev event.Envelope) (store.Result, error)
}

type Service struct {
	Store   Store
	Planner Planner
	// Submit puts a confirmed event on the disruptions topic.
	Submit func(ctx context.Context, env event.Envelope) error
}

// Propose previews a change against the current plan and stores it for review.
func (s *Service) Propose(ctx context.Context, scenario, by, reason string, d event.Disruption) (*store.Proposal, error) {
	p := store.Proposal{ID: uuid.New(), Scenario: scenario, ProposedBy: by, Reason: reason}
	if err := s.preview(ctx, &p, d); err != nil {
		return nil, err
	}
	return s.Store.CreateProposal(ctx, p)
}

// preview fills in what the change would do to the plan as it stands now.
func (s *Service) preview(ctx context.Context, p *store.Proposal, d event.Disruption) error {
	st, err := s.Store.State(ctx, p.Scenario)
	if err != nil {
		return err
	}
	d.TimeS = st.NowS // an operator's decision takes effect at the plan's clock
	d.Origin = nil
	if err := d.Validate(); err != nil {
		return &ErrInvalid{Reason: err.Error()}
	}
	res, err := s.Planner.Replan(ctx, st, event.Envelope{ID: p.ID, Scenario: p.Scenario, ReceivedAt: time.Now().UTC(), Event: d})
	var rejected *solver.ErrRejected
	if errors.As(err, &rejected) {
		return &ErrInvalid{Reason: rejected.Reason}
	}
	if err != nil {
		return err
	}
	if p.Event, err = json.Marshal(d); err != nil {
		return err
	}
	p.BaseVersion = st.Version
	p.Summary = res.Description
	p.ObjectiveBefore, p.ObjectiveAfter = st.Objective, res.ObjectiveAfter
	p.Changes = res.Changes
	return nil
}

// Confirm submits a pending proposal as an event on behalf of `by`.
//
// Confirming twice is harmless: the event id is the proposal id, and the
// coordinator handles each event id once.
func (s *Service) Confirm(ctx context.Context, id uuid.UUID, by string) (*store.Proposal, error) {
	p, err := s.Store.Proposal(ctx, id)
	if err != nil {
		return nil, err
	}
	switch {
	case p == nil:
		return nil, ErrNotFound
	case p.Status == store.ProposalConfirmed:
		return p, nil
	case p.Status != store.ProposalPending:
		return nil, ErrDecided
	}
	// An earlier confirmation may have reached Kafka and then failed to
	// record itself here.
	if seen, err := s.Store.EventByID(ctx, id); err != nil {
		return nil, err
	} else if seen != nil {
		return s.decide(ctx, id, store.ProposalConfirmed, by)
	}

	var d event.Disruption
	if err := json.Unmarshal(p.Event, &d); err != nil {
		return nil, err
	}
	st, err := s.Store.State(ctx, p.Scenario)
	if err != nil {
		return nil, err
	}
	if st.Version != p.BaseVersion {
		err := s.preview(ctx, p, d)
		var invalid *ErrInvalid
		if errors.As(err, &invalid) {
			if _, err := s.decide(ctx, id, store.ProposalExpired, "system"); err != nil {
				return nil, err
			}
			return nil, fmt.Errorf("%w: %s", ErrDecided, invalid.Reason)
		}
		if err != nil {
			return nil, err
		}
		fresh, err := s.Store.RefreshProposal(ctx, *p)
		if err != nil {
			return nil, err
		}
		if fresh == nil {
			return nil, ErrDecided
		}
		return nil, &ErrMoved{Proposal: fresh}
	}

	d.Origin = &event.Origin{Proposal: p.ID, ProposedBy: p.ProposedBy, ConfirmedBy: by, Reason: p.Reason}
	env := event.Envelope{ID: p.ID, Scenario: p.Scenario, ReceivedAt: time.Now().UTC(), Event: d}
	if err := s.Submit(ctx, env); err != nil {
		return nil, err
	}
	return s.decide(ctx, id, store.ProposalConfirmed, by)
}

func (s *Service) Reject(ctx context.Context, id uuid.UUID, by string) (*store.Proposal, error) {
	return s.decide(ctx, id, store.ProposalRejected, by)
}

func (s *Service) decide(ctx context.Context, id uuid.UUID, status, by string) (*store.Proposal, error) {
	p, err := s.Store.DecideProposal(ctx, id, status, by)
	if err != nil {
		return nil, err
	}
	if p != nil {
		return p, nil
	}
	// Not pending: either it does not exist or someone else decided first.
	if p, err = s.Store.Proposal(ctx, id); err != nil {
		return nil, err
	} else if p == nil {
		return nil, ErrNotFound
	}
	if p.Status == status {
		return p, nil
	}
	return nil, ErrDecided
}
