// Package obs sets up metrics and tracing.
package obs

import (
	"context"
	"os"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	semconv "go.opentelemetry.io/otel/semconv/v1.26.0"
	"go.opentelemetry.io/otel/trace"
)

var latency = []float64{.001, .0025, .005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10}

// Metrics is every series the backend exports.
type Metrics struct {
	Events          *prometheus.CounterVec   // disruptions handled, by kind and outcome
	EndToEnd        *prometheus.HistogramVec // received at ingest -> plan committed
	Overhead        prometheus.Histogram     // end-to-end minus time inside the solver
	Solver          prometheus.Histogram     // time inside the solver
	Stale           prometheus.Counter       // results discarded because the plan had moved
	ConsumerLag     *prometheus.GaugeVec
	OutboxPublished prometheus.Counter
	OutboxBacklog   prometheus.Gauge
	SSEClients      prometheus.Gauge
	SSEDropped      prometheus.Counter
	SSEDelay        prometheus.Histogram // plan committed -> pushed to clients
	Ingest          *prometheus.CounterVec
	IngestShed      prometheus.Counter // requests refused because ingest was saturated
	TelemetryQueue  prometheus.Gauge
	TelemetryStale  prometheus.Counter // reports superseded before a worker reached them
	AgentRequests   *prometheus.CounterVec
	AgentCalls      *prometheus.CounterVec // tool calls by the agent, including those the gateway blocked
}

func NewMetrics(reg prometheus.Registerer) *Metrics {
	m := &Metrics{
		Events: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "kepler_events_total", Help: "Disruptions handled, by kind and outcome."}, []string{"kind", "outcome"}),
		EndToEnd: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "kepler_event_to_commit_seconds", Help: "From a disruption being received to its plan being committed.",
			Buckets: latency}, []string{"kind"}),
		Overhead: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "kepler_commit_overhead_seconds", Help: "Event-to-commit time outside the solver.", Buckets: latency}),
		Solver: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "kepler_solver_seconds", Help: "Time inside the solver per event.", Buckets: latency}),
		Stale: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "kepler_stale_results_total", Help: "Solver results discarded because the plan version had moved."}),
		ConsumerLag: prometheus.NewGaugeVec(prometheus.GaugeOpts{
			Name: "kepler_consumer_lag", Help: "Records behind the end of the partition."}, []string{"consumer", "partition"}),
		OutboxPublished: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "kepler_outbox_published_total", Help: "Outbox rows published to Kafka."}),
		OutboxBacklog: prometheus.NewGauge(prometheus.GaugeOpts{
			Name: "kepler_outbox_backlog", Help: "Outbox rows not yet published."}),
		SSEClients: prometheus.NewGauge(prometheus.GaugeOpts{
			Name: "kepler_sse_clients", Help: "Connected console streams."}),
		SSEDropped: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "kepler_sse_dropped_total", Help: "Streams closed because the client fell behind."}),
		SSEDelay: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "kepler_commit_to_stream_seconds", Help: "From a plan being committed to its change being pushed to clients.",
			Buckets: latency}),
		Ingest: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "kepler_ingest_requests_total", Help: "Ingest requests, by endpoint and status code."}, []string{"endpoint", "code"}),
		IngestShed: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "kepler_ingest_shed_total", Help: "Ingest requests refused because too many were in flight."}),
		TelemetryQueue: prometheus.NewGauge(prometheus.GaugeOpts{
			Name: "kepler_telemetry_queue_depth", Help: "Telemetry reports waiting for a worker."}),
		TelemetryStale: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "kepler_telemetry_superseded_total", Help: "Telemetry reports replaced by a newer one before being stored."}),
		AgentRequests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "kepler_agent_requests_total", Help: "Requests to the operator assistant, by how they ended."}, []string{"stop"}),
		AgentCalls: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "kepler_agent_tool_calls_total", Help: "Tool calls the assistant made, by tool and outcome."}, []string{"tool", "outcome"}),
	}
	reg.MustRegister(m.Events, m.EndToEnd, m.Overhead, m.Solver, m.Stale, m.ConsumerLag, m.OutboxPublished,
		m.OutboxBacklog, m.SSEClients, m.SSEDropped, m.SSEDelay, m.Ingest, m.IngestShed, m.TelemetryQueue, m.TelemetryStale,
		m.AgentRequests, m.AgentCalls)
	return m
}

// Tracing starts exporting spans if OTEL_EXPORTER_OTLP_ENDPOINT is set and
// returns a function that flushes them. Without the variable, spans are
// created and dropped, at negligible cost.
func Tracing(ctx context.Context, service string) (shutdown func(context.Context) error, err error) {
	otel.SetTextMapPropagator(propagation.TraceContext{})
	if os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT") == "" {
		return func(context.Context) error { return nil }, nil
	}
	exp, err := otlptracegrpc.New(ctx)
	if err != nil {
		return nil, err
	}
	res, err := resource.New(ctx, resource.WithAttributes(semconv.ServiceName(service)))
	if err != nil {
		return nil, err
	}
	tp := sdktrace.NewTracerProvider(
		sdktrace.WithBatcher(exp, sdktrace.WithBatchTimeout(time.Second)),
		sdktrace.WithResource(res),
	)
	otel.SetTracerProvider(tp)
	return tp.Shutdown, nil
}

func Tracer() trace.Tracer { return otel.Tracer("kepler") }

// headers adapts Kafka record headers to the propagation API, so one trace
// follows a disruption from the HTTP request, across the topic, through the
// solver and into the commit.
type headers struct{ rec *kgo.Record }

func (h headers) Get(key string) string {
	for _, kv := range h.rec.Headers {
		if kv.Key == key {
			return string(kv.Value)
		}
	}
	return ""
}

func (h headers) Set(key, value string) {
	h.rec.Headers = append(h.rec.Headers, kgo.RecordHeader{Key: key, Value: []byte(value)})
}

func (h headers) Keys() []string {
	keys := make([]string, len(h.rec.Headers))
	for i, kv := range h.rec.Headers {
		keys[i] = kv.Key
	}
	return keys
}

// Inject stores the current trace context in a record about to be produced.
func Inject(ctx context.Context, rec *kgo.Record) {
	otel.GetTextMapPropagator().Inject(ctx, headers{rec})
}

// Extract continues the trace a consumed record belongs to.
func Extract(ctx context.Context, rec *kgo.Record) context.Context {
	return otel.GetTextMapPropagator().Extract(ctx, headers{rec})
}
