// Package bus holds the Kafka plumbing: topics, the producer used by ingest
// and the outbox relay, and the consumer whose position lives in Postgres.
package bus

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
)

// Topic names. They are fixed for the life of a process; SetPrefix exists so
// that a test run can use topics of its own on a shared broker.
var (
	TopicDisruptions = "kepler.disruptions"
	TopicTelemetry   = "kepler.telemetry"
	TopicPlanChanges = "kepler.plan-changes"
)

// SetPrefix renames the topics. Call it once, before anything is started.
func SetPrefix(prefix string) {
	TopicDisruptions = prefix + ".disruptions"
	TopicTelemetry = prefix + ".telemetry"
	TopicPlanChanges = prefix + ".plan-changes"
}

// NewProducer returns a client that waits for all in-sync replicas and is
// idempotent, so a retried produce cannot write a record twice.
func NewProducer(brokers []string) (*kgo.Client, error) {
	return kgo.NewClient(
		kgo.SeedBrokers(brokers...),
		kgo.RequiredAcks(kgo.AllISRAcks()),
		kgo.ProducerBatchCompression(kgo.NoCompression()),
		kgo.ProducerLinger(0),
		kgo.RecordDeliveryTimeout(30*time.Second),
	)
}

// EnsureTopics creates topics that do not exist yet. Disruptions for one
// scenario must stay ordered, so they are keyed by scenario; the partition
// count only bounds how many scenarios are handled in parallel.
func EnsureTopics(ctx context.Context, cl *kgo.Client, partitions int32, topics ...string) error {
	adm := kadm.NewClient(cl)
	resp, err := adm.CreateTopics(ctx, partitions, 1, nil, topics...)
	if err != nil {
		return err
	}
	for _, t := range resp.Sorted() {
		if t.Err != nil && !errors.Is(t.Err, kerr.TopicAlreadyExists) {
			return fmt.Errorf("create topic %s: %w", t.Topic, t.Err)
		}
	}
	return nil
}

// Offsets tells a consumer where to resume.
type Offsets interface {
	Offsets(ctx context.Context, consumer, topic string) (map[int32]int64, error)
}

// Handler processes one record. Returning an error leaves the record
// unconsumed; the consumer retries it with backoff and does not move past it.
type Handler func(ctx context.Context, rec *kgo.Record) error

// Consumer reads a topic as a consumer group whose offsets live in Postgres.
// The handler stores a record's offset in the same transaction as the work it
// did, so after a crash the group resumes exactly after the last record whose
// effects were committed, whatever Kafka believes.
type Consumer struct {
	Name    string // key under which offsets are stored
	Topic   string
	Workers int // partitions handled in parallel
	Handle  Handler
	Lag     func(partition int32, lag int64)

	cl      *kgo.Client
	offsets Offsets
}

// NewConsumer joins the group `name`. A non-empty instanceID makes the member
// static: a process that restarts under the same id takes its partitions back
// at once, where a new dynamic member would wait out the dead one's session
// timeout before the group rebalances.
func NewConsumer(brokers []string, name, topic, instanceID string, offsets Offsets, workers int, handle Handler) (*Consumer, error) {
	c := &Consumer{Name: name, Topic: topic, Workers: max(1, workers), Handle: handle, offsets: offsets}
	opts := []kgo.Opt{
		kgo.SeedBrokers(brokers...),
		kgo.ConsumerGroup(name),
		kgo.ConsumeTopics(topic),
		kgo.DisableAutoCommit(),
		kgo.BlockRebalanceOnPoll(),
		kgo.AdjustFetchOffsetsFn(c.resume),
		kgo.FetchMaxWait(250 * time.Millisecond),
		kgo.SessionTimeout(10 * time.Second),
		kgo.HeartbeatInterval(2 * time.Second),
	}
	if instanceID != "" {
		opts = append(opts, kgo.InstanceID(instanceID))
	}
	cl, err := kgo.NewClient(opts...)
	if err != nil {
		return nil, err
	}
	c.cl = cl
	return c, nil
}

// resume replaces the positions Kafka offers with the ones in the database.
func (c *Consumer) resume(ctx context.Context, offered map[string]map[int32]kgo.Offset) (map[string]map[int32]kgo.Offset, error) {
	stored, err := c.offsets.Offsets(ctx, c.Name, c.Topic)
	if err != nil {
		return nil, err
	}
	for p := range offered[c.Topic] {
		if next, ok := stored[p]; ok {
			offered[c.Topic][p] = kgo.NewOffset().At(next)
		} else {
			offered[c.Topic][p] = kgo.NewOffset().AtStart()
		}
		slog.Info("resuming from database", "consumer", c.Name, "topic", c.Topic, "partition", p, "next_offset", stored[p])
	}
	return offered, nil
}

// Run polls until ctx is cancelled. Each poll's records are processed before
// the next poll, partitions in parallel and records within a partition in
// order; a slow handler therefore slows fetching instead of piling up work.
func (c *Consumer) Run(ctx context.Context) error {
	// With rebalances blocked during a poll, a plain Close after an
	// interrupted poll waits forever for a rebalance it is itself blocking.
	defer c.cl.CloseAllowingRebalance()
	limit := make(chan struct{}, c.Workers)
	for {
		fetches := c.cl.PollRecords(ctx, 256)
		if ctx.Err() != nil {
			return nil
		}
		if errs := fetches.Errors(); len(errs) > 0 {
			slog.Warn("fetch error", "consumer", c.Name, "err", errs[0].Err)
			c.cl.AllowRebalance()
			select {
			case <-ctx.Done():
				return nil
			case <-time.After(500 * time.Millisecond):
			}
			continue
		}
		var wg sync.WaitGroup
		fetches.EachPartition(func(p kgo.FetchTopicPartition) {
			if len(p.Records) == 0 {
				return
			}
			if c.Lag != nil {
				c.Lag(p.Partition, p.HighWatermark-p.Records[len(p.Records)-1].Offset-1)
			}
			wg.Add(1)
			limit <- struct{}{}
			go func() {
				defer wg.Done()
				defer func() { <-limit }()
				for _, rec := range p.Records {
					if !c.untilHandled(ctx, rec) {
						return
					}
				}
			}()
		})
		wg.Wait()
		c.cl.AllowRebalance()
	}
}

// untilHandled retries one record until it succeeds or ctx ends. Skipping a
// failing record would lose it; moving past it would break ordering.
func (c *Consumer) untilHandled(ctx context.Context, rec *kgo.Record) bool {
	backoff := 50 * time.Millisecond
	for {
		err := c.Handle(ctx, rec)
		if err == nil {
			return true
		}
		if ctx.Err() != nil {
			return false
		}
		slog.Warn("handler failed; will retry", "consumer", c.Name, "partition", rec.Partition, "offset", rec.Offset, "err", err)
		select {
		case <-ctx.Done():
			return false
		case <-time.After(backoff):
		}
		backoff = min(2*backoff, 2*time.Second)
	}
}
