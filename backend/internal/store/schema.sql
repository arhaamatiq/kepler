-- Kepler plan store.
--
-- plan_state is the single source of truth for each scenario's live plan.
-- Every change to it happens in one transaction together with the version
-- record, the audit entry, the outbox message and the Kafka offset of the
-- event that caused it, so a crash at any point leaves either all of them
-- or none.

CREATE TABLE IF NOT EXISTS plan_state (
    scenario    text        PRIMARY KEY,
    version     bigint      NOT NULL,
    now_s       integer     NOT NULL,
    objective   double precision NOT NULL,
    snapshot    bytea       NOT NULL,   -- kepler.solver.v1.Snapshot, protobuf
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per disruption ever received, keyed by its idempotency id. A
-- redelivered or re-sent event finds its row here and is skipped.
CREATE TABLE IF NOT EXISTS events (
    event_id     uuid        PRIMARY KEY,
    scenario     text        NOT NULL,
    kind         text        NOT NULL,
    time_s       integer     NOT NULL,
    payload      jsonb       NOT NULL,
    outcome      text        NOT NULL,  -- committed, rejected
    detail       text        NOT NULL DEFAULT '',
    version      bigint,                -- plan version it produced, if any
    received_at  timestamptz NOT NULL,
    committed_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS plan_versions (
    scenario         text        NOT NULL,
    version          bigint      NOT NULL,
    base_version     bigint      NOT NULL,
    event_id         uuid        NOT NULL REFERENCES events (event_id),
    event            text        NOT NULL,   -- human-readable description
    time_s           integer     NOT NULL,
    objective_before double precision NOT NULL,
    objective_after  double precision NOT NULL,
    solver_ms        double precision NOT NULL,
    changes          jsonb       NOT NULL,   -- [{task, kind, before, after, reason}]
    committed_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scenario, version),
    UNIQUE (event_id)
);

-- "Which change last touched this task?" is asked of the changes column.
CREATE INDEX IF NOT EXISTS plan_versions_changes ON plan_versions USING gin (changes jsonb_path_ops);

-- Where each consumer resumes. Written in the same transaction as the work
-- the offset covers; Kafka's own committed offsets are never consulted.
CREATE TABLE IF NOT EXISTS consumer_offsets (
    consumer    text    NOT NULL,
    topic       text    NOT NULL,
    partition   integer NOT NULL,
    next_offset bigint  NOT NULL,
    PRIMARY KEY (consumer, topic, partition)
);

-- Transactional outbox: messages that must reach Kafka if and only if the
-- transaction that wrote them commits. A relay publishes and marks them.
CREATE TABLE IF NOT EXISTS outbox (
    id           bigserial   PRIMARY KEY,
    topic        text        NOT NULL,
    key          text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz
);
CREATE INDEX IF NOT EXISTS outbox_unpublished ON outbox (id) WHERE published_at IS NULL;

-- Append-only, hash-chained audit log, one chain per scenario. hash covers
-- prev_hash, scenario, seq and the exact entry bytes.
CREATE TABLE IF NOT EXISTS audit_log (
    scenario    text        NOT NULL,
    seq         bigint      NOT NULL CHECK (seq > 0),
    event_id    uuid        NOT NULL,
    entry       text        NOT NULL,   -- canonical JSON: event, outcome, diff, reasons
    prev_hash   bytea       NOT NULL,
    hash        bytea       NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scenario, seq),
    UNIQUE (event_id)
);

CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only: % rejected', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END $$;

DROP TRIGGER IF EXISTS audit_log_no_update ON audit_log;
CREATE TRIGGER audit_log_no_update
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();

DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log;
CREATE TRIGGER audit_log_no_truncate
    BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only();

-- Latest telemetry per satellite.
CREATE TABLE IF NOT EXISTS telemetry (
    scenario    text        NOT NULL,
    satellite   text        NOT NULL,
    time_s      integer     NOT NULL,
    healthy     boolean     NOT NULL,
    power       double precision,
    storage     double precision,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scenario, satellite)
);

-- A change an agent has asked for, held until a person decides on it. The
-- row carries the preview that person is shown. Nothing here touches the
-- plan: a confirmed proposal becomes an ordinary event with the same id and
-- takes the same road as every other disruption.
CREATE TABLE IF NOT EXISTS proposals (
    id               uuid        PRIMARY KEY,
    scenario         text        NOT NULL,
    proposed_by      text        NOT NULL,
    reason           text        NOT NULL DEFAULT '',
    event            jsonb       NOT NULL,
    base_version     bigint      NOT NULL,   -- plan version the preview was computed from
    summary          text        NOT NULL,
    objective_before double precision NOT NULL,
    objective_after  double precision NOT NULL,
    changes          jsonb       NOT NULL,
    status           text        NOT NULL DEFAULT 'pending',  -- pending, confirmed, rejected, expired
    decided_by       text,
    decided_at       timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS proposals_by_scenario ON proposals (scenario, created_at DESC);
