package store

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

const (
	ProposalPending   = "pending"
	ProposalConfirmed = "confirmed"
	ProposalRejected  = "rejected"
	ProposalExpired   = "expired" // the plan moved and the change no longer applies
)

// Proposal is a change an agent asked for, with the preview a person decides on.
type Proposal struct {
	ID              uuid.UUID       `json:"id"`
	Scenario        string          `json:"scenario"`
	ProposedBy      string          `json:"proposed_by"`
	Reason          string          `json:"reason"`
	Event           json.RawMessage `json:"event"`
	BaseVersion     int64           `json:"base_version"`
	Summary         string          `json:"summary"`
	ObjectiveBefore float64         `json:"objective_before"`
	ObjectiveAfter  float64         `json:"objective_after"`
	Changes         json.RawMessage `json:"changes"`
	Status          string          `json:"status"`
	DecidedBy       *string         `json:"decided_by,omitempty"`
	DecidedAt       *time.Time      `json:"decided_at,omitempty"`
	CreatedAt       time.Time       `json:"created_at"`
}

const proposalColumns = `id, scenario, proposed_by, reason, event, base_version, summary,
	objective_before, objective_after, changes, status, decided_by, decided_at, created_at`

func scanProposal(row pgx.Row) (*Proposal, error) {
	var p Proposal
	err := row.Scan(&p.ID, &p.Scenario, &p.ProposedBy, &p.Reason, &p.Event, &p.BaseVersion, &p.Summary,
		&p.ObjectiveBefore, &p.ObjectiveAfter, &p.Changes, &p.Status, &p.DecidedBy, &p.DecidedAt, &p.CreatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &p, err
}

func (s *Store) CreateProposal(ctx context.Context, p Proposal) (*Proposal, error) {
	return scanProposal(s.pool.QueryRow(ctx,
		`INSERT INTO proposals (id, scenario, proposed_by, reason, event, base_version, summary,
		                        objective_before, objective_after, changes)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING `+proposalColumns,
		p.ID, p.Scenario, p.ProposedBy, p.Reason, p.Event, p.BaseVersion, p.Summary,
		p.ObjectiveBefore, p.ObjectiveAfter, p.Changes))
}

// Proposal returns nil if there is none with this id.
func (s *Store) Proposal(ctx context.Context, id uuid.UUID) (*Proposal, error) {
	return scanProposal(s.pool.QueryRow(ctx, `SELECT `+proposalColumns+` FROM proposals WHERE id = $1`, id))
}

// Proposals lists the newest first; an empty status means all of them.
func (s *Store) Proposals(ctx context.Context, scenario, status string, limit int) ([]Proposal, error) {
	rows, err := s.pool.Query(ctx,
		`SELECT `+proposalColumns+` FROM proposals
		 WHERE scenario = $1 AND ($2 = '' OR status = $2) ORDER BY created_at DESC LIMIT $3`,
		scenario, status, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Proposal{}
	for rows.Next() {
		p, err := scanProposal(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, *p)
	}
	return out, rows.Err()
}

// RefreshProposal replaces a pending proposal's preview after the plan has moved.
func (s *Store) RefreshProposal(ctx context.Context, p Proposal) (*Proposal, error) {
	return scanProposal(s.pool.QueryRow(ctx,
		`UPDATE proposals SET event = $2, base_version = $3, summary = $4,
		                      objective_before = $5, objective_after = $6, changes = $7
		 WHERE id = $1 AND status = 'pending' RETURNING `+proposalColumns,
		p.ID, p.Event, p.BaseVersion, p.Summary, p.ObjectiveBefore, p.ObjectiveAfter, p.Changes))
}

// DecideProposal settles a pending proposal. It returns nil if the proposal
// was not pending, so two decisions racing each other cannot both win.
func (s *Store) DecideProposal(ctx context.Context, id uuid.UUID, status, by string) (*Proposal, error) {
	return scanProposal(s.pool.QueryRow(ctx,
		`UPDATE proposals SET status = $2, decided_by = $3, decided_at = now()
		 WHERE id = $1 AND status = 'pending' RETURNING `+proposalColumns, id, status, by))
}
