// Command kepler is the backend: it accepts disruptions and telemetry, has the
// solver repair the plan, commits each new plan exactly once, and serves the
// result over REST and a live event stream.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/anthropics/anthropic-sdk-go/v2"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"google.golang.org/protobuf/proto"

	"github.com/arhaamatiq/kepler/backend/internal/agent"
	"github.com/arhaamatiq/kepler/backend/internal/api"
	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/coordinator"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/fleet"
	"github.com/arhaamatiq/kepler/backend/internal/mcpserver"
	"github.com/arhaamatiq/kepler/backend/internal/obs"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

type config struct {
	HTTPAddr      string
	MCPAddr       string // agent tools; empty disables them
	Agent         agentConfig
	DSN           string
	Brokers       []string
	SolverAddr    string
	SolverTimeout time.Duration
	Scenarios     []string
	Origin        string
	Partitions    int32
	Workers       int
	InstanceID    string // static Kafka group membership; see bus.NewConsumer
}

// agentConfig describes the operator assistant. It is off unless ToolsURL is
// set: the assistant has no tools of its own, only what the gateway at that
// address lets it reach.
type agentConfig struct {
	ToolsURL string
	Name     string
	Model    string
	Effort   string
}

func env(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func loadConfig() (config, error) {
	c := config{
		HTTPAddr: env("KEPLER_HTTP_ADDR", ":8080"),
		MCPAddr:  os.Getenv("KEPLER_MCP_ADDR"),
		Agent: agentConfig{
			ToolsURL: os.Getenv("KEPLER_AGENT_TOOLS_URL"),
			Name:     env("KEPLER_AGENT_NAME", "operator-assistant"),
			Model:    env("KEPLER_AGENT_MODEL", "claude-opus-5-5"),
			Effort:   env("KEPLER_AGENT_EFFORT", "medium"),
		},
		DSN:        env("KEPLER_POSTGRES_DSN", "postgres://kepler:kepler@localhost:5432/kepler"),
		Brokers:    strings.Split(env("KEPLER_KAFKA_BROKERS", "localhost:9092"), ","),
		SolverAddr: env("KEPLER_SOLVER_ADDR", "localhost:50051"),
		Scenarios:  strings.Split(env("KEPLER_SCENARIOS", "s20_dist1-t096h-12h-1000"), ","),
		Origin:     os.Getenv("KEPLER_CORS_ORIGIN"),
		InstanceID: os.Getenv("KEPLER_INSTANCE_ID"),
	}
	timeout, err := time.ParseDuration(env("KEPLER_SOLVER_TIMEOUT", "30s"))
	if err != nil {
		return c, fmt.Errorf("KEPLER_SOLVER_TIMEOUT: %w", err)
	}
	c.SolverTimeout = timeout
	partitions, err := strconv.Atoi(env("KEPLER_PARTITIONS", "4"))
	if err != nil || partitions < 1 {
		return c, errors.New("KEPLER_PARTITIONS must be a positive integer")
	}
	c.Partitions = int32(partitions)
	c.Workers, err = strconv.Atoi(env("KEPLER_WORKERS", "4"))
	if err != nil || c.Workers < 1 {
		return c, errors.New("KEPLER_WORKERS must be a positive integer")
	}
	return c, nil
}

func main() {
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr, nil)))
	cmd := "serve"
	if len(os.Args) > 1 {
		cmd = os.Args[1]
	}
	cfg, err := loadConfig()
	if prefix := os.Getenv("KEPLER_TOPIC_PREFIX"); prefix != "" {
		bus.SetPrefix(prefix)
	}
	if err == nil {
		switch cmd {
		case "serve":
			err = serve(cfg)
		case "verify-audit":
			err = verifyAudit(cfg)
		case "healthcheck":
			err = healthcheck(cfg)
		default:
			err = fmt.Errorf("unknown command %q (serve, verify-audit, healthcheck)", cmd)
		}
	}
	if err != nil {
		slog.Error("kepler stopped", "err", err)
		os.Exit(1)
	}
}

func healthcheck(cfg config) error {
	port := cfg.HTTPAddr[strings.LastIndex(cfg.HTTPAddr, ":")+1:]
	resp, err := http.Get("http://localhost:" + port + "/readyz")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return fmt.Errorf("readyz returned %s", resp.Status)
	}
	return nil
}

func verifyAudit(cfg config) error {
	ctx := context.Background()
	st, err := store.Open(ctx, cfg.DSN)
	if err != nil {
		return err
	}
	defer st.Close()
	for _, scenario := range cfg.Scenarios {
		n, err := st.VerifyAudit(ctx, scenario)
		if err != nil {
			return fmt.Errorf("%s: chain broken after %d entries read: %w", scenario, n, err)
		}
		fmt.Printf("%s: %d entries, chain intact\n", scenario, n)
	}
	return nil
}

// retry keeps calling fn until it succeeds or ctx ends. Dependencies come up
// in no particular order under Compose and Kubernetes.
func retry(ctx context.Context, what string, fn func() error) error {
	for wait := 250 * time.Millisecond; ; wait = min(2*wait, 5*time.Second) {
		err := fn()
		if err == nil {
			return nil
		}
		slog.Info("waiting for "+what, "err", err)
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(wait):
		}
	}
}

func serve(cfg config) error {
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	flush, err := obs.Tracing(ctx, "kepler-backend")
	if err != nil {
		return err
	}
	defer flush(context.Background()) //nolint:errcheck
	registry := prometheus.NewRegistry()
	registry.MustRegister(collectors.NewGoCollector(), collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}))
	metrics := obs.NewMetrics(registry)

	var st *store.Store
	if err := retry(ctx, "postgres", func() (err error) { st, err = store.Open(ctx, cfg.DSN); return }); err != nil {
		return err
	}
	defer st.Close()

	sol, err := solver.Dial(cfg.SolverAddr, cfg.SolverTimeout)
	if err != nil {
		return err
	}
	defer sol.Close()
	for _, scenario := range cfg.Scenarios {
		if err := retry(ctx, "solver", func() error { return seed(ctx, st, sol, scenario) }); err != nil {
			return err
		}
	}

	producer, err := bus.NewProducer(cfg.Brokers)
	if err != nil {
		return err
	}
	defer producer.Close()
	if err := retry(ctx, "kafka", func() error {
		return bus.EnsureTopics(ctx, producer, cfg.Partitions, bus.TopicDisruptions, bus.TopicTelemetry, bus.TopicPlanChanges)
	}); err != nil {
		return err
	}

	coord := &coordinator.Coordinator{
		Plans: st, Planner: sol, PlansTopic: bus.TopicPlanChanges,
		Hooks: coordinator.Hooks{Stale: metrics.Stale.Inc},
	}
	consumer, err := bus.NewConsumer(cfg.Brokers, coordinatorName(), bus.TopicDisruptions, cfg.InstanceID, st, cfg.Workers,
		func(ctx context.Context, rec *kgo.Record) error { return handleRecord(ctx, coord, metrics, rec) })
	if err != nil {
		return err
	}
	consumer.Lag = func(partition int32, lag int64) {
		metrics.ConsumerLag.WithLabelValues(consumer.Name, strconv.Itoa(int(partition))).Set(float64(lag))
	}

	hub := api.NewHub()
	hub.Dropped = metrics.SSEDropped.Inc
	server := &api.Server{
		Store: st, Solver: sol, Producer: producer, Hub: hub, Metrics: metrics, Registry: registry,
		Scenarios: cfg.Scenarios, Origin: cfg.Origin,
	}
	server.Review = server.Proposals(sol)
	if cfg.Agent.ToolsURL != "" {
		// Credentials come from the environment (ANTHROPIC_API_KEY or a
		// stored profile); a missing one surfaces on the first request.
		model := anthropic.NewClient()
		server.Agent = &agent.Agent{
			Model: &model.Beta.Messages, ModelID: cfg.Agent.Model, Effort: cfg.Agent.Effort,
			Connect: agent.Gateway(cfg.Agent.ToolsURL, cfg.Agent.Name, mcpserver.AgentHeader),
		}
		slog.Info("operator assistant enabled", "model", cfg.Agent.Model, "tools", cfg.Agent.ToolsURL)
	}
	httpServer := &http.Server{Addr: cfg.HTTPAddr, Handler: server.Handler(), ReadHeaderTimeout: 5 * time.Second}
	// The agent's tools get a listener of their own so that it can be left
	// unpublished: the only way in is meant to be the policy gateway.
	tools := &mcpserver.Server{Store: st, Solver: sol, Proposals: server.Review, Scenarios: cfg.Scenarios}
	mcpServer := &http.Server{Addr: cfg.MCPAddr, Handler: tools.Handler(), ReadHeaderTimeout: 5 * time.Second}

	var wg sync.WaitGroup
	failed := make(chan error, 8)
	run := func(name string, fn func() error) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := fn(); err != nil && ctx.Err() == nil {
				failed <- fmt.Errorf("%s: %w", name, err)
			}
		}()
	}
	run("coordinator", func() error { return consumer.Run(ctx) })
	run("outbox relay", func() error {
		(&bus.Relay{Store: st, Producer: producer, Published: func(n int) { metrics.OutboxPublished.Add(float64(n)) }}).Run(ctx)
		return nil
	})
	run("plan stream", func() error { return feedHub(ctx, cfg.Brokers, hub, metrics) })
	run("telemetry", func() error {
		return (&fleet.Telemetry{
			Store: st, Producer: producer, Brokers: cfg.Brokers, Workers: cfg.Workers,
			QueueDepth: func(n int) { metrics.TelemetryQueue.Set(float64(n)) },
			Superseded: metrics.TelemetryStale.Inc,
		}).Run(ctx)
	})
	run("gauges", func() error {
		tick := time.NewTicker(2 * time.Second)
		defer tick.Stop()
		for {
			select {
			case <-ctx.Done():
				return nil
			case <-tick.C:
				if n, err := st.OutboxBacklog(ctx); err == nil {
					metrics.OutboxBacklog.Set(float64(n))
				}
			}
		}
	})
	run("http", func() error {
		slog.Info("listening", "addr", cfg.HTTPAddr, "scenarios", cfg.Scenarios)
		if err := httpServer.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
			return err
		}
		return nil
	})

	if cfg.MCPAddr != "" {
		run("mcp", func() error {
			slog.Info("serving agent tools", "addr", cfg.MCPAddr)
			if err := mcpServer.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
				return err
			}
			return nil
		})
	}

	select {
	case <-ctx.Done():
	case err = <-failed:
		stop()
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = httpServer.Shutdown(shutdown)
	_ = mcpServer.Shutdown(shutdown)
	wg.Wait()
	return err
}

// coordinatorName is the consumer group, and the key its offsets are stored
// under. It follows the topic so separate topic sets never share a position.
func coordinatorName() string { return bus.TopicDisruptions + ".coordinator" }

// seed stores a scenario's initial plan the first time the backend sees it.
func seed(ctx context.Context, st *store.Store, sol *solver.Client, scenario string) error {
	if _, err := sol.Scenario(ctx, scenario); err != nil {
		return err
	}
	if _, err := st.State(ctx, scenario); !errors.Is(err, store.ErrNoPlan) {
		return err
	}
	snap, err := sol.Initial(ctx, scenario)
	if err != nil {
		return err
	}
	raw, err := proto.Marshal(snap)
	if err != nil {
		return err
	}
	sc, _ := sol.Scenario(ctx, scenario)
	objective := 0.0
	for _, t := range snap.Tasks {
		objective += sc.Tasks[t].Priority
	}
	created, err := st.Seed(ctx, store.State{Scenario: scenario, Version: snap.Version, NowS: snap.NowS, Objective: objective, Snapshot: raw})
	if created {
		slog.Info("seeded initial plan", "scenario", scenario, "observations", len(snap.Tasks), "objective", objective)
	}
	return err
}

// handleRecord decodes one disruption and sees it through to a commit, inside
// the trace that began when the event was accepted over HTTP.
func handleRecord(ctx context.Context, coord *coordinator.Coordinator, m *obs.Metrics, rec *kgo.Record) error {
	var envelope event.Envelope
	if err := json.Unmarshal(rec.Value, &envelope); err != nil {
		// Unreadable bytes can never be handled; retrying would block the
		// partition forever. Log loudly and let the next commit pass it.
		slog.Error("skipping unreadable disruption record", "partition", rec.Partition, "offset", rec.Offset, "err", err)
		return nil
	}
	ctx, span := obs.Tracer().Start(obs.Extract(ctx, rec), "replan")
	defer span.End()
	span.SetAttributes(attribute.String("kepler.scenario", envelope.Scenario), attribute.String("kepler.event", envelope.ID.String()),
		attribute.String("kepler.kind", envelope.Event.Type))

	src := store.Source{Consumer: coordinatorName(), Topic: rec.Topic, Partition: rec.Partition, Offset: rec.Offset}
	done, err := coord.Handle(ctx, src, envelope)
	if err != nil {
		span.RecordError(err)
		return err
	}
	span.SetAttributes(attribute.String("kepler.outcome", done.Outcome.String()))
	m.Events.WithLabelValues(envelope.Event.Type, done.Outcome.String()).Inc()
	if done.Outcome == store.Committed {
		// End to end as the operator experiences it: from the request being
		// accepted to the plan being durable.
		total := time.Since(envelope.ReceivedAt)
		m.EndToEnd.WithLabelValues(envelope.Event.Type).Observe(total.Seconds())
		m.Solver.Observe(done.Solver.Seconds())
		m.Overhead.Observe(max(0, total-done.Solver).Seconds())
	}
	return nil
}

// feedHub reads committed plan changes off Kafka and pushes them to console
// clients. It reads from the end: history is served from the database.
func feedHub(ctx context.Context, brokers []string, hub *api.Hub, m *obs.Metrics) error {
	cl, err := kgo.NewClient(
		kgo.SeedBrokers(brokers...),
		kgo.ConsumeTopics(bus.TopicPlanChanges),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtEnd()),
		kgo.FetchMaxWait(100*time.Millisecond),
	)
	if err != nil {
		return err
	}
	defer cl.Close()
	for {
		fetches := cl.PollFetches(ctx)
		if ctx.Err() != nil {
			return nil
		}
		fetches.EachRecord(func(rec *kgo.Record) {
			var change store.PlanChange
			if err := json.Unmarshal(rec.Value, &change); err != nil {
				slog.Warn("unreadable plan change", "offset", rec.Offset, "err", err)
				return
			}
			if hub.Publish(change) {
				m.SSEDelay.Observe(time.Since(change.CommittedAt).Seconds())
			}
		})
	}
}
