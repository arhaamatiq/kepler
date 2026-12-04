// Package store is the Postgres side of Kepler: the live plan, its version
// history, the audit chain, the outbox and consumer offsets.
package store

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/arhaamatiq/kepler/backend/internal/audit"
)

//go:embed schema.sql
var schema string

// OutboxChannel is notified inside every transaction that writes an outbox row.
const OutboxChannel = "kepler_outbox"

var (
	// ErrNoPlan means the scenario has not been seeded with an initial plan.
	ErrNoPlan = errors.New("scenario has no plan")
	// ErrStale means the plan moved on after the result was computed. The
	// result is discarded; the caller recomputes from the current plan.
	ErrStale = errors.New("plan version moved since the result was computed")
)

type Store struct {
	pool *pgxpool.Pool
}

func Open(ctx context.Context, dsn string) (*Store, error) {
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		return nil, err
	}
	if err := migrate(ctx, pool); err != nil {
		pool.Close()
		return nil, fmt.Errorf("apply schema: %w", err)
	}
	return &Store{pool: pool}, nil
}

// migrate applies the schema under an advisory lock. The statements are
// idempotent, but replicas starting together would otherwise run the same DDL
// concurrently, which Postgres rejects.
func migrate(ctx context.Context, pool *pgxpool.Pool) error {
	const lock = 0x6b65706c6572 // "kepler"
	conn, err := pool.Acquire(ctx)
	if err != nil {
		return err
	}
	defer conn.Release()
	if _, err := conn.Exec(ctx, `SELECT pg_advisory_lock($1)`, int64(lock)); err != nil {
		return err
	}
	defer conn.Exec(context.WithoutCancel(ctx), `SELECT pg_advisory_unlock($1)`, int64(lock)) //nolint:errcheck
	_, err = conn.Exec(ctx, schema)
	return err
}

func (s *Store) Close()                         { s.pool.Close() }
func (s *Store) Pool() *pgxpool.Pool            { return s.pool }
func (s *Store) Ping(ctx context.Context) error { return s.pool.Ping(ctx) }

// State is a scenario's live plan as stored.
type State struct {
	Scenario  string
	Version   int64
	NowS      int32
	Objective float64
	Snapshot  []byte // protobuf kepler.solver.v1.Snapshot
	UpdatedAt time.Time
}

func (s *Store) State(ctx context.Context, scenario string) (State, error) {
	st := State{Scenario: scenario}
	err := s.pool.QueryRow(ctx,
		`SELECT version, now_s, objective, snapshot, updated_at FROM plan_state WHERE scenario = $1`, scenario,
	).Scan(&st.Version, &st.NowS, &st.Objective, &st.Snapshot, &st.UpdatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return st, ErrNoPlan
	}
	return st, err
}

// Seed stores the initial plan of a scenario unless one already exists.
func (s *Store) Seed(ctx context.Context, st State) (created bool, err error) {
	tag, err := s.pool.Exec(ctx,
		`INSERT INTO plan_state (scenario, version, now_s, objective, snapshot)
		 VALUES ($1, $2, $3, $4, $5) ON CONFLICT (scenario) DO NOTHING`,
		st.Scenario, st.Version, st.NowS, st.Objective, st.Snapshot)
	return tag.RowsAffected() == 1, err
}

// Source identifies the Kafka record a commit consumes. A zero Topic means
// the work did not come from Kafka and no offset is recorded.
type Source struct {
	Consumer  string
	Topic     string
	Partition int32
	Offset    int64
}

// Event is a disruption as received.
type Event struct {
	ID         uuid.UUID
	Scenario   string
	Kind       string
	TimeS      int32
	Payload    json.RawMessage
	ReceivedAt time.Time
}

// Result is what the solver made of an event. A nil State means the event was
// rejected and the plan is left as it was; Detail says why.
type Result struct {
	BaseVersion     int64
	State           *State
	Description     string
	ObjectiveBefore float64
	ObjectiveAfter  float64
	SolverMs        float64
	Changes         json.RawMessage
	Detail          string
}

// Outcome of Apply.
type Outcome int

const (
	Committed Outcome = iota // new plan version stored
	Rejected                 // event recorded, plan unchanged
	Duplicate                // event had been handled before; only the offset moved
)

func (o Outcome) String() string {
	return [...]string{"committed", "rejected", "duplicate"}[o]
}

// PlanChange is the message published for every committed version.
type PlanChange struct {
	Scenario        string          `json:"scenario"`
	Version         int64           `json:"version"`
	BaseVersion     int64           `json:"base_version"`
	EventID         uuid.UUID       `json:"event_id"`
	Event           string          `json:"event"`
	Kind            string          `json:"kind"`
	TimeS           int32           `json:"time_s"`
	ObjectiveBefore float64         `json:"objective_before"`
	ObjectiveAfter  float64         `json:"objective_after"`
	SolverMs        float64         `json:"solver_ms"`
	Changes         json.RawMessage `json:"changes"`
	ReceivedAt      time.Time       `json:"received_at"`
	CommittedAt     time.Time       `json:"committed_at"`
}

// Apply records the handling of one event atomically: the new plan (if any),
// its version record, the audit entry, the outbox message and the offset of
// the consumed record all commit together or not at all.
//
// It returns ErrStale, with nothing written, if the plan's version is no
// longer the one the result was computed from.
func (s *Store) Apply(ctx context.Context, src Source, ev Event, res Result, plansTopic string) (Outcome, *PlanChange, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, nil, err
	}
	defer tx.Rollback(ctx) //nolint:errcheck // no-op after commit

	// The row lock serialises every writer of this scenario: plan, version
	// history and audit chain all advance under it.
	var current int64
	err = tx.QueryRow(ctx, `SELECT version FROM plan_state WHERE scenario = $1 FOR UPDATE`, ev.Scenario).Scan(&current)
	if errors.Is(err, pgx.ErrNoRows) {
		return 0, nil, ErrNoPlan
	}
	if err != nil {
		return 0, nil, err
	}

	outcome := Committed
	if res.State == nil {
		outcome = Rejected
	}
	tag, err := tx.Exec(ctx,
		`INSERT INTO events (event_id, scenario, kind, time_s, payload, outcome, detail, version, received_at)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) ON CONFLICT (event_id) DO NOTHING`,
		ev.ID, ev.Scenario, ev.Kind, ev.TimeS, ev.Payload, outcome.String(), res.Detail, versionOf(res.State), ev.ReceivedAt)
	if err != nil {
		return 0, nil, err
	}
	if tag.RowsAffected() == 0 {
		// Seen before: the first delivery did the work. Only move the offset.
		if err := saveOffset(ctx, tx, src); err != nil {
			return 0, nil, err
		}
		return Duplicate, nil, tx.Commit(ctx)
	}

	var change *PlanChange
	if outcome == Committed {
		if res.BaseVersion != current {
			return 0, nil, ErrStale
		}
		st := res.State
		if _, err := tx.Exec(ctx,
			`UPDATE plan_state SET version = $2, now_s = $3, objective = $4, snapshot = $5, updated_at = now()
			 WHERE scenario = $1`, ev.Scenario, st.Version, st.NowS, st.Objective, st.Snapshot); err != nil {
			return 0, nil, err
		}
		change = &PlanChange{
			Scenario: ev.Scenario, Version: st.Version, BaseVersion: res.BaseVersion, EventID: ev.ID,
			Event: res.Description, Kind: ev.Kind, TimeS: ev.TimeS,
			ObjectiveBefore: res.ObjectiveBefore, ObjectiveAfter: res.ObjectiveAfter, SolverMs: res.SolverMs,
			Changes: res.Changes, ReceivedAt: ev.ReceivedAt,
		}
		if err := tx.QueryRow(ctx,
			`INSERT INTO plan_versions (scenario, version, base_version, event_id, event, time_s,
			                            objective_before, objective_after, solver_ms, changes)
			 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING committed_at`,
			ev.Scenario, st.Version, res.BaseVersion, ev.ID, res.Description, ev.TimeS,
			res.ObjectiveBefore, res.ObjectiveAfter, res.SolverMs, res.Changes,
		).Scan(&change.CommittedAt); err != nil {
			return 0, nil, err
		}
		payload, err := json.Marshal(change)
		if err != nil {
			return 0, nil, err
		}
		if _, err := tx.Exec(ctx, `INSERT INTO outbox (topic, key, payload) VALUES ($1, $2, $3)`,
			plansTopic, ev.Scenario, payload); err != nil {
			return 0, nil, err
		}
		if _, err := tx.Exec(ctx, `SELECT pg_notify($1, '')`, OutboxChannel); err != nil {
			return 0, nil, err
		}
	}

	if err := appendAudit(ctx, tx, ev, res, outcome); err != nil {
		return 0, nil, err
	}
	if err := saveOffset(ctx, tx, src); err != nil {
		return 0, nil, err
	}
	return outcome, change, tx.Commit(ctx)
}

func versionOf(st *State) *int64 {
	if st == nil {
		return nil
	}
	return &st.Version
}

func saveOffset(ctx context.Context, tx pgx.Tx, src Source) error {
	if src.Topic == "" {
		return nil
	}
	_, err := tx.Exec(ctx,
		`INSERT INTO consumer_offsets (consumer, topic, partition, next_offset) VALUES ($1, $2, $3, $4)
		 ON CONFLICT (consumer, topic, partition) DO UPDATE SET next_offset = EXCLUDED.next_offset`,
		src.Consumer, src.Topic, src.Partition, src.Offset+1)
	return err
}

// AuditEntry is the canonical content of one audit row. Field order is fixed
// by the struct, and the stored bytes are exactly what was hashed.
type AuditEntry struct {
	EventID         uuid.UUID       `json:"event_id"`
	Scenario        string          `json:"scenario"`
	Kind            string          `json:"kind"`
	TimeS           int32           `json:"time_s"`
	Event           json.RawMessage `json:"event"`
	Outcome         string          `json:"outcome"`
	Reason          string          `json:"reason,omitempty"`
	BaseVersion     int64           `json:"base_version"`
	Version         *int64          `json:"version,omitempty"`
	Description     string          `json:"description,omitempty"`
	ObjectiveBefore float64         `json:"objective_before"`
	ObjectiveAfter  float64         `json:"objective_after"`
	Changes         json.RawMessage `json:"changes,omitempty"`
}

func appendAudit(ctx context.Context, tx pgx.Tx, ev Event, res Result, outcome Outcome) error {
	entry, err := json.Marshal(AuditEntry{
		EventID: ev.ID, Scenario: ev.Scenario, Kind: ev.Kind, TimeS: ev.TimeS, Event: ev.Payload,
		Outcome: outcome.String(), Reason: res.Detail, BaseVersion: res.BaseVersion, Version: versionOf(res.State),
		Description: res.Description, ObjectiveBefore: res.ObjectiveBefore, ObjectiveAfter: res.ObjectiveAfter,
		Changes: res.Changes,
	})
	if err != nil {
		return err
	}
	seq, prev := int64(0), audit.GenesisHash
	err = tx.QueryRow(ctx,
		`SELECT seq, hash FROM audit_log WHERE scenario = $1 ORDER BY seq DESC LIMIT 1`, ev.Scenario,
	).Scan(&seq, &prev)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return err
	}
	seq++
	_, err = tx.Exec(ctx,
		`INSERT INTO audit_log (scenario, seq, event_id, entry, prev_hash, hash) VALUES ($1, $2, $3, $4, $5, $6)`,
		ev.Scenario, seq, ev.ID, string(entry), prev, audit.Hash(prev, ev.Scenario, seq, entry))
	return err
}
