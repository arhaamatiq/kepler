//go:build integration

package bus_test

import (
	"context"
	"errors"
	"fmt"
	"math/rand/v2"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/testdb"
)

func brokers() []string {
	if b := os.Getenv("KEPLER_TEST_BROKERS"); b != "" {
		return strings.Split(b, ",")
	}
	return []string{"localhost:9094"}
}

// A consumer is stopped at random points, sometimes with a record half
// handled, and replaced by a new one, over and over. Its position lives in
// the same transaction as its work, so across every restart each record must
// be handled exactly once.
func TestConsumerHandlesEveryRecordOnceAcrossRestarts(t *testing.T) {
	const records, partitions = 400, 3
	st := testdb.Open(t)
	ctx := context.Background()
	topic := "test-" + uuid.NewString()
	name := "consumer-" + topic

	producer, err := bus.NewProducer(brokers())
	if err != nil {
		t.Fatal(err)
	}
	defer producer.Close()
	if err := bus.EnsureTopics(ctx, producer, partitions, topic); err != nil {
		t.Fatalf("kafka not reachable (docker compose up -d kafka): %v", err)
	}
	batch := make([]*kgo.Record, records)
	for i := range batch {
		batch[i] = &kgo.Record{Topic: topic, Key: []byte(fmt.Sprint(i % 17)), Value: []byte(fmt.Sprint(i))}
	}
	if err := producer.ProduceSync(ctx, batch...).FirstErr(); err != nil {
		t.Fatal(err)
	}

	// The primary key turns a second handling of any record into an error.
	if _, err := st.Pool().Exec(ctx, `CREATE TABLE IF NOT EXISTS bus_test_handled (
		topic text, partition integer, kafka_offset bigint, PRIMARY KEY (topic, partition, kafka_offset))`); err != nil {
		t.Fatal(err)
	}

	// Progress is read from the database, never from memory: a kill that lands
	// during COMMIT leaves the handler with an error for a transaction that
	// did commit, and only the table knows the truth.
	done := func() int {
		var n int
		if err := st.Pool().QueryRow(ctx, `SELECT count(*) FROM bus_test_handled WHERE topic = $1`, topic).Scan(&n); err != nil {
			t.Fatal(err)
		}
		return n
	}

	var failures atomic.Int64
	incarnations := 0
	for done() < records {
		if incarnations++; incarnations > 200 {
			t.Fatalf("no progress: %d of %d handled after 200 restarts", done(), records)
		}
		runCtx, stop := context.WithCancel(ctx)
		dieAfter := int64(20 + rand.IntN(100)) // records this incarnation survives
		var seen atomic.Int64
		handle := func(ctx context.Context, rec *kgo.Record) error {
			if seen.Add(1) > dieAfter {
				stop() // killed before this record's work begins
				return context.Canceled
			}
			tx, err := st.Pool().Begin(ctx)
			if err != nil {
				return err
			}
			defer tx.Rollback(context.Background()) //nolint:errcheck
			if _, err := tx.Exec(ctx, `INSERT INTO bus_test_handled VALUES ($1, $2, $3)`, rec.Topic, rec.Partition, rec.Offset); err != nil {
				if ctx.Err() == nil {
					failures.Add(1)
				}
				return fmt.Errorf("record handled twice: %w", err)
			}
			if _, err := tx.Exec(ctx,
				`INSERT INTO consumer_offsets (consumer, topic, partition, next_offset) VALUES ($1, $2, $3, $4)
				 ON CONFLICT (consumer, topic, partition) DO UPDATE SET next_offset = EXCLUDED.next_offset`,
				name, rec.Topic, rec.Partition, rec.Offset+1); err != nil {
				return err
			}
			if rand.IntN(60) == 0 {
				stop() // killed with the work done but not committed: it must be redone
				return errors.New("crashed before commit")
			}
			if err := tx.Commit(ctx); err != nil {
				return err
			}
			if rand.IntN(60) == 0 {
				stop() // killed right after commit: it must not be redone
			}
			return nil
		}
		consumer, err := bus.NewConsumer(brokers(), name, topic, "", st, partitions, handle)
		if err != nil {
			t.Fatal(err)
		}
		exited := make(chan error, 1)
		go func() { exited <- consumer.Run(runCtx) }()
		deadline := time.After(30 * time.Second)
	wait:
		for {
			select {
			case <-exited:
				break wait
			case <-deadline:
				t.Fatalf("consumer made no progress for 30 s with %d of %d handled", done(), records)
			case <-time.After(100 * time.Millisecond):
				if done() >= records {
					stop()
				}
			}
		}
		stop()
	}

	if failures.Load() != 0 {
		t.Fatalf("%d records were handled twice", failures.Load())
	}
	var rows int
	if err := st.Pool().QueryRow(ctx, `SELECT count(*) FROM bus_test_handled WHERE topic = $1`, topic).Scan(&rows); err != nil {
		t.Fatal(err)
	}
	if rows != records {
		t.Fatalf("want %d records handled exactly once, found %d", records, rows)
	}
	t.Logf("%d records, %d consumer incarnations", records, incarnations)
}
