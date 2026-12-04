package bus

import (
	"context"
	"log/slog"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// Relay publishes outbox rows to Kafka. A row is written in the transaction
// that commits a plan, so a plan change is announced if and only if it
// happened. Delivery is at least once: a crash between publishing and marking
// a row repeats it, and consumers ignore versions they have already seen.
type Relay struct {
	Store     *store.Store
	Producer  *kgo.Client
	Published func(n int)
}

func (r *Relay) Run(ctx context.Context) {
	wake := r.listen(ctx)
	for {
		for {
			n, err := r.Store.PublishOutbox(ctx, 200, r.publish(ctx))
			if err != nil && ctx.Err() == nil {
				slog.Warn("outbox relay", "err", err)
			}
			if n > 0 && r.Published != nil {
				r.Published(n)
			}
			if err != nil || n == 0 {
				break
			}
		}
		// Woken by NOTIFY from the committing transaction; the timer is only
		// a safety net for a missed notification.
		select {
		case <-ctx.Done():
			return
		case <-wake:
		case <-time.After(500 * time.Millisecond):
		}
	}
}

func (r *Relay) publish(ctx context.Context) func([]store.OutboxMessage) error {
	return func(msgs []store.OutboxMessage) error {
		recs := make([]*kgo.Record, len(msgs))
		for i, m := range msgs {
			recs[i] = &kgo.Record{Topic: m.Topic, Key: []byte(m.Key), Value: m.Payload}
		}
		return r.Producer.ProduceSync(ctx, recs...).FirstErr()
	}
}

// listen returns a channel that receives whenever a transaction announces new
// outbox rows. It reconnects on failure; the relay's timer covers the gaps.
func (r *Relay) listen(ctx context.Context) <-chan struct{} {
	wake := make(chan struct{}, 1)
	go func() {
		for ctx.Err() == nil {
			if err := listenOnce(ctx, r.Store.Pool(), wake); err != nil && ctx.Err() == nil {
				slog.Warn("outbox listener", "err", err)
				time.Sleep(time.Second)
			}
		}
	}()
	return wake
}

func listenOnce(ctx context.Context, pool *pgxpool.Pool, wake chan<- struct{}) error {
	conn, err := pool.Acquire(ctx)
	if err != nil {
		return err
	}
	defer conn.Release()
	if _, err := conn.Exec(ctx, "LISTEN "+store.OutboxChannel); err != nil {
		return err
	}
	for {
		if _, err := conn.Conn().WaitForNotification(ctx); err != nil {
			return err
		}
		select {
		case wake <- struct{}{}:
		default:
		}
	}
}
