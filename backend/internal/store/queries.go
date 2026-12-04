package store

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"github.com/arhaamatiq/kepler/backend/internal/audit"
)

// Offsets returns where a consumer should resume on each partition of a topic.
func (s *Store) Offsets(ctx context.Context, consumer, topic string) (map[int32]int64, error) {
	rows, err := s.pool.Query(ctx,
		`SELECT partition, next_offset FROM consumer_offsets WHERE consumer = $1 AND topic = $2`, consumer, topic)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := map[int32]int64{}
	for rows.Next() {
		var p int32
		var o int64
		if err := rows.Scan(&p, &o); err != nil {
			return nil, err
		}
		out[p] = o
	}
	return out, rows.Err()
}

// Changes lists committed plan versions after `after`, oldest first.
func (s *Store) Changes(ctx context.Context, scenario string, after int64, limit int) ([]PlanChange, error) {
	rows, err := s.pool.Query(ctx,
		`SELECT v.version, v.base_version, v.event_id, v.event, e.kind, v.time_s, v.objective_before,
		        v.objective_after, v.solver_ms, v.changes, e.received_at, v.committed_at
		 FROM plan_versions v JOIN events e USING (event_id)
		 WHERE v.scenario = $1 AND v.version > $2 ORDER BY v.version LIMIT $3`, scenario, after, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []PlanChange{}
	for rows.Next() {
		c := PlanChange{Scenario: scenario}
		if err := rows.Scan(&c.Version, &c.BaseVersion, &c.EventID, &c.Event, &c.Kind, &c.TimeS, &c.ObjectiveBefore,
			&c.ObjectiveAfter, &c.SolverMs, &c.Changes, &c.ReceivedAt, &c.CommittedAt); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

const changeColumns = `v.version, v.base_version, v.event_id, v.event, e.kind, v.time_s, v.objective_before,
	v.objective_after, v.solver_ms, v.changes, e.received_at, v.committed_at`

func (s *Store) oneChange(ctx context.Context, scenario, where string, args ...any) (*PlanChange, error) {
	c := PlanChange{Scenario: scenario}
	err := s.pool.QueryRow(ctx,
		`SELECT `+changeColumns+` FROM plan_versions v JOIN events e USING (event_id)
		 WHERE v.scenario = $1 AND `+where+` ORDER BY v.version DESC LIMIT 1`, append([]any{scenario}, args...)...,
	).Scan(&c.Version, &c.BaseVersion, &c.EventID, &c.Event, &c.Kind, &c.TimeS, &c.ObjectiveBefore,
		&c.ObjectiveAfter, &c.SolverMs, &c.Changes, &c.ReceivedAt, &c.CommittedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &c, err
}

// Change returns one committed plan version, or the latest if version is 0.
// It returns nil if there is none.
func (s *Store) Change(ctx context.Context, scenario string, version int64) (*PlanChange, error) {
	if version == 0 {
		return s.oneChange(ctx, scenario, `true`)
	}
	return s.oneChange(ctx, scenario, `v.version = $2`, version)
}

// ChangeTouching returns the latest plan version that scheduled, moved or
// dropped the task, or nil if none did.
func (s *Store) ChangeTouching(ctx context.Context, scenario, task string) (*PlanChange, error) {
	probe, err := json.Marshal([]map[string]string{{"task": task}})
	if err != nil {
		return nil, err
	}
	return s.oneChange(ctx, scenario, `v.changes @> $2::jsonb`, string(probe))
}

// EventRecord is how an event was handled.
type EventRecord struct {
	ID          uuid.UUID       `json:"event_id"`
	Scenario    string          `json:"scenario"`
	Kind        string          `json:"kind"`
	TimeS       int32           `json:"time_s"`
	Payload     json.RawMessage `json:"event"`
	Outcome     string          `json:"outcome"`
	Detail      string          `json:"detail,omitempty"`
	Version     *int64          `json:"version,omitempty"`
	ReceivedAt  time.Time       `json:"received_at"`
	CommittedAt time.Time       `json:"committed_at"`
}

// Events lists the most recent disruptions of a scenario, newest first.
func (s *Store) Events(ctx context.Context, scenario string, limit int) ([]EventRecord, error) {
	rows, err := s.pool.Query(ctx,
		`SELECT event_id, kind, time_s, payload, outcome, detail, version, received_at, committed_at
		 FROM events WHERE scenario = $1 ORDER BY committed_at DESC LIMIT $2`, scenario, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []EventRecord{}
	for rows.Next() {
		e := EventRecord{Scenario: scenario}
		if err := rows.Scan(&e.ID, &e.Kind, &e.TimeS, &e.Payload, &e.Outcome, &e.Detail, &e.Version,
			&e.ReceivedAt, &e.CommittedAt); err != nil {
			return nil, err
		}
		out = append(out, e)
	}
	return out, rows.Err()
}

// EventByID reports whether an event has been handled, and how.
func (s *Store) EventByID(ctx context.Context, id uuid.UUID) (*EventRecord, error) {
	e := EventRecord{ID: id}
	err := s.pool.QueryRow(ctx,
		`SELECT scenario, kind, time_s, payload, outcome, detail, version, received_at, committed_at
		 FROM events WHERE event_id = $1`, id,
	).Scan(&e.Scenario, &e.Kind, &e.TimeS, &e.Payload, &e.Outcome, &e.Detail, &e.Version, &e.ReceivedAt, &e.CommittedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &e, err
}

// AuditRow is an audit entry with its chain fields, for display and verification.
type AuditRow struct {
	Seq        int64           `json:"seq"`
	EventID    uuid.UUID       `json:"event_id"`
	Entry      json.RawMessage `json:"entry"`
	PrevHash   []byte          `json:"prev_hash"`
	Hash       []byte          `json:"hash"`
	RecordedAt time.Time       `json:"recorded_at"`
}

// Audit returns a scenario's audit chain in sequence order. limit <= 0 means all.
func (s *Store) Audit(ctx context.Context, scenario string, afterSeq int64, limit int) ([]AuditRow, error) {
	if limit <= 0 {
		limit = 1 << 30
	}
	rows, err := s.pool.Query(ctx,
		`SELECT seq, event_id, entry, prev_hash, hash, recorded_at FROM audit_log
		 WHERE scenario = $1 AND seq > $2 ORDER BY seq LIMIT $3`, scenario, afterSeq, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []AuditRow{}
	for rows.Next() {
		var r AuditRow
		var entry string
		if err := rows.Scan(&r.Seq, &r.EventID, &entry, &r.PrevHash, &r.Hash, &r.RecordedAt); err != nil {
			return nil, err
		}
		r.Entry = json.RawMessage(entry)
		out = append(out, r)
	}
	return out, rows.Err()
}

// VerifyAudit recomputes a scenario's whole chain and returns its length.
func (s *Store) VerifyAudit(ctx context.Context, scenario string) (int, error) {
	rows, err := s.Audit(ctx, scenario, 0, 0)
	if err != nil {
		return 0, err
	}
	chain := make([]audit.Row, len(rows))
	for i, r := range rows {
		chain[i] = audit.Row{Seq: r.Seq, Entry: r.Entry, PrevHash: r.PrevHash, Hash: r.Hash}
	}
	return len(chain), audit.Verify(scenario, chain)
}

// OutboxMessage is a row waiting to be published.
type OutboxMessage struct {
	ID      int64
	Topic   string
	Key     string
	Payload []byte
}

// PublishOutbox hands unpublished rows, oldest first, to publish and marks
// them once it returns nil. Rows stay locked for the duration, so two relays
// never publish the same row at once; a crash before the mark leaves the row
// to be published again, which consumers must tolerate.
func (s *Store) PublishOutbox(ctx context.Context, batch int, publish func([]OutboxMessage) error) (int, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer tx.Rollback(ctx) //nolint:errcheck
	rows, err := tx.Query(ctx,
		`SELECT id, topic, key, payload FROM outbox WHERE published_at IS NULL
		 ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED`, batch)
	if err != nil {
		return 0, err
	}
	var msgs []OutboxMessage
	var ids []int64
	for rows.Next() {
		var m OutboxMessage
		if err := rows.Scan(&m.ID, &m.Topic, &m.Key, &m.Payload); err != nil {
			rows.Close()
			return 0, err
		}
		msgs = append(msgs, m)
		ids = append(ids, m.ID)
	}
	rows.Close()
	if err := rows.Err(); err != nil || len(msgs) == 0 {
		return 0, err
	}
	if err := publish(msgs); err != nil {
		return 0, err
	}
	if _, err := tx.Exec(ctx, `UPDATE outbox SET published_at = now() WHERE id = ANY($1)`, ids); err != nil {
		return 0, err
	}
	return len(msgs), tx.Commit(ctx)
}

// OutboxBacklog is the number of rows not yet published.
func (s *Store) OutboxBacklog(ctx context.Context) (int64, error) {
	var n int64
	err := s.pool.QueryRow(ctx, `SELECT count(*) FROM outbox WHERE published_at IS NULL`).Scan(&n)
	return n, err
}

// Telemetry is the latest report from one satellite.
type Telemetry struct {
	Scenario  string   `json:"scenario"`
	Satellite string   `json:"satellite"`
	TimeS     int32    `json:"time_s"`
	Healthy   bool     `json:"healthy"`
	Power     *float64 `json:"power,omitempty"`
	Storage   *float64 `json:"storage,omitempty"`
}

// SaveTelemetry keeps the newest report per satellite; one that arrives after
// a newer report is ignored. It reports whether this report took the
// satellite from healthy to unhealthy. Reading the previous state and writing
// the new one are a single statement, so concurrent workers cannot both see
// the same transition.
func (s *Store) SaveTelemetry(ctx context.Context, t Telemetry) (wentDown bool, err error) {
	var stored, wasHealthy bool
	err = s.pool.QueryRow(ctx,
		`WITH prev AS (
		     SELECT healthy FROM telemetry WHERE scenario = $1 AND satellite = $2 FOR UPDATE
		 ), up AS (
		     INSERT INTO telemetry (scenario, satellite, time_s, healthy, power, storage)
		     VALUES ($1, $2, $3, $4, $5, $6)
		     ON CONFLICT (scenario, satellite) DO UPDATE
		     SET time_s = EXCLUDED.time_s, healthy = EXCLUDED.healthy, power = EXCLUDED.power,
		         storage = EXCLUDED.storage, received_at = now()
		     WHERE telemetry.time_s <= EXCLUDED.time_s
		     RETURNING 1
		 )
		 SELECT EXISTS (SELECT 1 FROM up), COALESCE((SELECT healthy FROM prev), true)`,
		t.Scenario, t.Satellite, t.TimeS, t.Healthy, t.Power, t.Storage,
	).Scan(&stored, &wasHealthy)
	return stored && wasHealthy && !t.Healthy, err
}

func (s *Store) LatestTelemetry(ctx context.Context, scenario string) (map[string]Telemetry, error) {
	rows, err := s.pool.Query(ctx,
		`SELECT satellite, time_s, healthy, power, storage FROM telemetry WHERE scenario = $1`, scenario)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := map[string]Telemetry{}
	for rows.Next() {
		t := Telemetry{Scenario: scenario}
		if err := rows.Scan(&t.Satellite, &t.TimeS, &t.Healthy, &t.Power, &t.Storage); err != nil {
			return nil, err
		}
		out[t.Satellite] = t
	}
	return out, rows.Err()
}
