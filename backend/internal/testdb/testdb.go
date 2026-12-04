//go:build integration

// Package testdb opens the database integration tests share.
package testdb

import (
	"context"
	"net/url"
	"os"
	"strings"
	"testing"

	"github.com/jackc/pgx/v5"

	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// Open connects to a database reserved for tests, creating it on first use,
// so tests never share tables with a backend running against the same
// Postgres (whose outbox relay would otherwise publish their rows).
func Open(t *testing.T) *store.Store {
	t.Helper()
	admin := os.Getenv("KEPLER_TEST_DSN")
	if admin == "" {
		admin = "postgres://kepler:kepler@localhost:55433/kepler"
	}
	ctx := context.Background()
	conn, err := pgx.Connect(ctx, admin)
	if err != nil {
		t.Fatalf("postgres not reachable (docker compose up -d postgres): %v", err)
	}
	var exists bool
	if err := conn.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'kepler_test')`).Scan(&exists); err != nil {
		t.Fatal(err)
	}
	if !exists {
		if _, err := conn.Exec(ctx, `CREATE DATABASE kepler_test`); err != nil && !strings.Contains(err.Error(), "already exists") {
			t.Fatal(err)
		}
	}
	conn.Close(ctx)
	dsn, err := url.Parse(admin)
	if err != nil {
		t.Fatal(err)
	}
	dsn.Path = "/kepler_test"
	st, err := store.Open(ctx, dsn.String())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(st.Close)
	return st
}
