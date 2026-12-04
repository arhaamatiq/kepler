package fleet

import (
	"context"
	"encoding/json"
	"log/slog"
	"sync"
	"time"

	"github.com/google/uuid"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// namespace makes the ids of derived events deterministic: the same report
// always yields the same outage id, so reprocessing it cannot create a second
// disruption.
var namespace = uuid.MustParse("6f1c3c2e-8f0a-4f57-9d57-5a2f3b1e7c10")

// Telemetry consumes satellite reports, stores the latest per satellite and
// turns a healthy-to-unhealthy transition into an outage disruption.
type Telemetry struct {
	Store      *store.Store
	Producer   *kgo.Client
	Brokers    []string
	Workers    int
	QueueDepth func(n int)
	Superseded func()
}

func (t *Telemetry) Run(ctx context.Context) error {
	cl, err := kgo.NewClient(
		kgo.SeedBrokers(t.Brokers...),
		kgo.ConsumerGroup(bus.TopicTelemetry+".store"),
		kgo.ConsumeTopics(bus.TopicTelemetry),
		kgo.FetchMaxWait(250*time.Millisecond),
	)
	if err != nil {
		return err
	}
	defer cl.Close()

	queue := NewCoalescer[store.Telemetry]()
	var wg sync.WaitGroup
	for range max(1, t.Workers) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				report, ok := queue.Take(ctx)
				if !ok {
					return
				}
				t.handle(ctx, report)
			}
		}()
	}
	defer wg.Wait()

	for {
		fetches := cl.PollFetches(ctx)
		if ctx.Err() != nil {
			return nil
		}
		fetches.EachRecord(func(rec *kgo.Record) {
			var report store.Telemetry
			if err := json.Unmarshal(rec.Value, &report); err != nil || report.Satellite == "" {
				slog.Warn("dropping malformed telemetry", "offset", rec.Offset, "err", err)
				return
			}
			if queue.Put(report.Scenario+"/"+report.Satellite, report) && t.Superseded != nil {
				t.Superseded()
			}
		})
		if t.QueueDepth != nil {
			t.QueueDepth(queue.Len())
		}
	}
}

func (t *Telemetry) handle(ctx context.Context, report store.Telemetry) {
	wentDown, err := t.Store.SaveTelemetry(ctx, report)
	if err != nil {
		if ctx.Err() == nil {
			slog.Warn("store telemetry", "satellite", report.Satellite, "err", err)
		}
		return
	}
	if !wentDown {
		return
	}
	env := event.Envelope{
		ID:         uuid.NewSHA1(namespace, []byte(report.Scenario+"|"+report.Satellite+"|outage|"+time.Duration(report.TimeS).String())),
		Scenario:   report.Scenario,
		ReceivedAt: time.Now().UTC(),
		Event:      event.Disruption{Type: event.Outage, TimeS: report.TimeS, Satellites: []string{report.Satellite}},
	}
	value, _ := json.Marshal(env)
	rec := &kgo.Record{Topic: bus.TopicDisruptions, Key: []byte(report.Scenario), Value: value}
	if err := t.Producer.ProduceSync(ctx, rec).FirstErr(); err != nil {
		slog.Warn("publish derived outage", "satellite", report.Satellite, "err", err)
		return
	}
	slog.Info("satellite reported unhealthy; outage raised", "scenario", report.Scenario, "satellite", report.Satellite, "event", env.ID)
}
