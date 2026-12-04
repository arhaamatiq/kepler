// Package api is the HTTP face of Kepler: REST for reads and ingest, and a
// server-sent event stream that pushes plan changes to the console.
package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"strconv"
	"time"

	"github.com/google/uuid"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/proto"

	solverv1 "github.com/arhaamatiq/kepler/backend/gen/solverv1"
	"github.com/arhaamatiq/kepler/backend/internal/agent"
	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/obs"
	"github.com/arhaamatiq/kepler/backend/internal/proposal"
	"github.com/arhaamatiq/kepler/backend/internal/solver"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

type Server struct {
	Store     *store.Store
	Solver    *solver.Client
	Producer  *kgo.Client
	Hub       *Hub
	Metrics   *obs.Metrics
	Registry  *prometheus.Registry
	Scenarios []string
	Origin    string // allowed CORS origin for the console; empty disables CORS
	Review    *proposal.Service
	Agent     *agent.Agent // nil when no assistant is configured

	// asking bounds the assistant requests in flight: each holds a model
	// call open for seconds.
	asking chan struct{}

	// ingest bounds the produces in flight. When it is full the server says
	// so with 503 instead of queueing requests it cannot serve promptly.
	ingest chan struct{}
}

func (s *Server) Handler() http.Handler {
	s.ingest = make(chan struct{}, 256)
	s.asking = make(chan struct{}, 8)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusNoContent) })
	mux.HandleFunc("GET /readyz", s.ready)
	mux.Handle("GET /metrics", promhttp.HandlerFor(s.Registry, promhttp.HandlerOpts{}))

	mux.HandleFunc("GET /v1/scenarios", s.listScenarios)
	mux.HandleFunc("GET /v1/scenarios/{id}", s.scenario)
	mux.HandleFunc("GET /v1/scenarios/{id}/plan", s.plan)
	mux.HandleFunc("GET /v1/scenarios/{id}/fleet", s.fleet)
	mux.HandleFunc("GET /v1/scenarios/{id}/changes", s.changes)
	mux.HandleFunc("GET /v1/scenarios/{id}/events", s.events)
	mux.HandleFunc("GET /v1/scenarios/{id}/audit", s.audit)
	mux.HandleFunc("GET /v1/scenarios/{id}/audit/verify", s.verifyAudit)
	mux.HandleFunc("GET /v1/scenarios/{id}/stream", s.stream)
	mux.HandleFunc("POST /v1/scenarios/{id}/disruptions", s.postDisruption)
	mux.HandleFunc("POST /v1/scenarios/{id}/telemetry", s.postTelemetry)
	mux.HandleFunc("GET /v1/events/{event}", s.eventStatus)
	mux.HandleFunc("GET /v1/agent", s.agentStatus)
	mux.HandleFunc("POST /v1/scenarios/{id}/agent", s.askAgent)
	mux.HandleFunc("GET /v1/scenarios/{id}/proposals", s.listProposals)
	mux.HandleFunc("POST /v1/proposals/{proposal}/confirm", s.decideProposal(true))
	mux.HandleFunc("POST /v1/proposals/{proposal}/reject", s.decideProposal(false))

	return otelhttp.NewHandler(s.cors(mux), "http")
}

func (s *Server) cors(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if s.Origin != "" {
			w.Header().Set("Access-Control-Allow-Origin", s.Origin)
			w.Header().Set("Access-Control-Allow-Headers", "Content-Type, Idempotency-Key, Last-Event-ID")
			w.Header().Set("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
			if r.Method == http.MethodOptions {
				w.WriteHeader(http.StatusNoContent)
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	if err := json.NewEncoder(w).Encode(v); err != nil {
		slog.Warn("write response", "err", err)
	}
}

func fail(w http.ResponseWriter, code int, msg string) {
	writeJSON(w, code, map[string]string{"error": msg})
}

func (s *Server) known(w http.ResponseWriter, r *http.Request) (string, bool) {
	id := r.PathValue("id")
	for _, sc := range s.Scenarios {
		if sc == id {
			return id, true
		}
	}
	fail(w, http.StatusNotFound, fmt.Sprintf("unknown scenario %q", id))
	return "", false
}

func queryInt(r *http.Request, name string, fallback int64) int64 {
	if v, err := strconv.ParseInt(r.URL.Query().Get(name), 10, 64); err == nil {
		return v
	}
	return fallback
}

func (s *Server) ready(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
	defer cancel()
	if err := s.Store.Ping(ctx); err != nil {
		fail(w, http.StatusServiceUnavailable, "database: "+err.Error())
		return
	}
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) listScenarios(w http.ResponseWriter, r *http.Request) {
	type row struct {
		ID         string  `json:"id"`
		Satellites int     `json:"satellites"`
		Tasks      int     `json:"tasks"`
		HorizonS   int32   `json:"horizon_s"`
		Epoch      string  `json:"epoch"`
		Version    int64   `json:"version"`
		NowS       int32   `json:"now_s"`
		Objective  float64 `json:"objective"`
	}
	out := []row{}
	for _, id := range s.Scenarios {
		sc, err := s.Solver.Scenario(r.Context(), id)
		if err != nil {
			fail(w, http.StatusBadGateway, err.Error())
			return
		}
		st, err := s.Store.State(r.Context(), id)
		if err != nil && !errors.Is(err, store.ErrNoPlan) {
			fail(w, http.StatusInternalServerError, err.Error())
			return
		}
		out = append(out, row{id, len(sc.Satellites), len(sc.Tasks), sc.HorizonS, sc.Epoch, st.Version, st.NowS, st.Objective})
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) scenario(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	sc, err := s.Solver.Scenario(r.Context(), id)
	if err != nil {
		fail(w, http.StatusBadGateway, err.Error())
		return
	}
	body, err := protojson.MarshalOptions{UseProtoNames: true, EmitUnpopulated: true}.Marshal(sc)
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "max-age=3600") // static for the life of the scenario
	_, _ = w.Write(body)
}

// Assignment is one scheduled observation, joined with scenario data so the
// console does not need the solver's index tables.
type Assignment struct {
	Task      string  `json:"task"`
	Satellite string  `json:"satellite"`
	StartS    int32   `json:"start_s"`
	EndS      int32   `json:"end_s"`
	Priority  float64 `json:"priority"`
	Urgent    bool    `json:"urgent"`
}

type OutageView struct {
	Satellite string `json:"satellite"`
	FromS     int32  `json:"from_s"`
	UntilS    int32  `json:"until_s"`
}

func (s *Server) plan(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	st, sc, snap, err := s.load(r.Context(), id)
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	assignments := make([]Assignment, len(snap.Tasks))
	for i, t := range snap.Tasks {
		task := sc.Tasks[t]
		assignments[i] = Assignment{
			Task: task.Id, Satellite: sc.Satellites[snap.Satellites[i]].Id,
			StartS: snap.Starts[i], EndS: snap.Ends[i], Priority: task.Priority, Urgent: task.UrgentPool,
		}
	}
	outages := make([]OutageView, len(snap.Outages))
	for i, o := range snap.Outages {
		outages[i] = OutageView{sc.Satellites[o.Satellite].Id, o.FromS, o.UntilS}
	}
	revealed := map[string]int32{}
	for t, at := range snap.Arrivals {
		revealed[sc.Tasks[t].Id] = at
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"scenario": id, "version": st.Version, "now_s": st.NowS, "objective": st.Objective,
		"updated_at": st.UpdatedAt, "assignments": assignments, "outages": outages, "urgent_revealed": revealed,
	})
}

func (s *Server) load(ctx context.Context, id string) (store.State, *solverv1.Scenario, *solverv1.Snapshot, error) {
	st, err := s.Store.State(ctx, id)
	if err != nil {
		return st, nil, nil, err
	}
	sc, err := s.Solver.Scenario(ctx, id)
	if err != nil {
		return st, nil, nil, err
	}
	snap := &solverv1.Snapshot{}
	return st, sc, snap, proto.Unmarshal(st.Snapshot, snap)
}

func (s *Server) fleet(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	st, err := s.Store.State(r.Context(), id)
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	state, err := s.Solver.FleetState(r.Context(), st)
	if err != nil {
		fail(w, http.StatusBadGateway, err.Error())
		return
	}
	reports, err := s.Store.LatestTelemetry(r.Context(), id)
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	type row struct {
		Satellite         string           `json:"satellite"`
		State             string           `json:"state"`
		OutageUntilS      *int32           `json:"outage_until_s"`
		Orbit             int32            `json:"orbit"`
		PowerMargin       *float64         `json:"power_margin"`
		StorageMargin     *float64         `json:"storage_margin"`
		ObservationsAhead int32            `json:"observations_ahead"`
		NextObservationS  *int32           `json:"next_observation_s"`
		NextPassS         *int32           `json:"next_pass_s"`
		Telemetry         *store.Telemetry `json:"telemetry,omitempty"`
	}
	rows := make([]row, len(state.Satellites))
	for i, sat := range state.Satellites {
		rows[i] = row{
			Satellite: sat.Satellite, State: sat.State, OutageUntilS: sat.OutageUntilS, Orbit: sat.Orbit,
			PowerMargin: sat.PowerMargin, StorageMargin: sat.StorageMargin, ObservationsAhead: sat.ObservationsAhead,
			NextObservationS: sat.NextObservationS, NextPassS: sat.NextPassS,
		}
		if t, ok := reports[sat.Satellite]; ok {
			rows[i].Telemetry = &t
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"scenario": id, "version": st.Version, "now_s": st.NowS, "satellites": rows})
}

func (s *Server) changes(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	out, err := s.Store.Changes(r.Context(), id, queryInt(r, "after", 0), int(min(queryInt(r, "limit", 100), 1000)))
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) events(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	out, err := s.Store.Events(r.Context(), id, int(min(queryInt(r, "limit", 100), 1000)))
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) audit(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	out, err := s.Store.Audit(r.Context(), id, queryInt(r, "after", 0), int(min(queryInt(r, "limit", 200), 2000)))
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) verifyAudit(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	n, err := s.Store.VerifyAudit(r.Context(), id)
	if err != nil {
		writeJSON(w, http.StatusOK, map[string]any{"scenario": id, "entries": n, "intact": false, "error": err.Error()})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"scenario": id, "entries": n, "intact": true})
}

func (s *Server) eventStatus(w http.ResponseWriter, r *http.Request) {
	id, err := uuid.Parse(r.PathValue("event"))
	if err != nil {
		fail(w, http.StatusBadRequest, "event id must be a UUID")
		return
	}
	rec, err := s.Store.EventByID(r.Context(), id)
	if err != nil {
		fail(w, http.StatusInternalServerError, err.Error())
		return
	}
	if rec == nil {
		fail(w, http.StatusNotFound, "event not handled yet")
		return
	}
	writeJSON(w, http.StatusOK, rec)
}

// postDisruption accepts a disruption and makes it durable on Kafka before
// answering. It does not wait for the plan: the caller follows the event id
// on the stream or polls /v1/events/{id}.
func (s *Server) postDisruption(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	var d event.Disruption
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&d); err != nil {
		s.count("disruptions", http.StatusBadRequest)
		fail(w, http.StatusBadRequest, "body is not a valid event: "+err.Error())
		return
	}
	if err := d.Validate(); err != nil {
		s.count("disruptions", http.StatusBadRequest)
		fail(w, http.StatusBadRequest, err.Error())
		return
	}
	// A client that retries sends the same key and gets the same event id, so
	// a retry after a lost response cannot become a second disruption.
	eventID := uuid.New()
	if key := r.Header.Get("Idempotency-Key"); key != "" {
		parsed, err := uuid.Parse(key)
		if err != nil {
			s.count("disruptions", http.StatusBadRequest)
			fail(w, http.StatusBadRequest, "Idempotency-Key must be a UUID")
			return
		}
		eventID = parsed
	}
	env := event.Envelope{ID: eventID, Scenario: id, ReceivedAt: time.Now().UTC(), Event: d}
	code := s.produce(r.Context(), bus.TopicDisruptions, id, env)
	s.count("disruptions", code)
	if code != http.StatusAccepted {
		w.Header().Set("Retry-After", "1")
		fail(w, code, "ingest is saturated or the broker is unavailable; retry with the same Idempotency-Key")
		return
	}
	writeJSON(w, http.StatusAccepted, map[string]any{"event_id": eventID, "scenario": id})
}

func (s *Server) postTelemetry(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	var t store.Telemetry
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(&t); err != nil || t.Satellite == "" {
		s.count("telemetry", http.StatusBadRequest)
		fail(w, http.StatusBadRequest, "body must be a telemetry report with a satellite")
		return
	}
	t.Scenario = id
	code := s.produce(r.Context(), bus.TopicTelemetry, id+"/"+t.Satellite, t)
	s.count("telemetry", code)
	if code != http.StatusAccepted {
		w.Header().Set("Retry-After", "1")
		fail(w, code, "ingest is saturated or the broker is unavailable")
		return
	}
	w.WriteHeader(http.StatusAccepted)
}

func (s *Server) count(endpoint string, code int) {
	s.Metrics.Ingest.WithLabelValues(endpoint, strconv.Itoa(code)).Inc()
}

func (s *Server) produce(ctx context.Context, topic, key string, v any) int {
	select {
	case s.ingest <- struct{}{}:
		defer func() { <-s.ingest }()
	default:
		s.Metrics.IngestShed.Inc()
		return http.StatusServiceUnavailable
	}
	value, err := json.Marshal(v)
	if err != nil {
		return http.StatusInternalServerError
	}
	ctx, span := obs.Tracer().Start(ctx, "ingest "+topic)
	defer span.End()
	rec := &kgo.Record{Topic: topic, Key: []byte(key), Value: value}
	obs.Inject(ctx, rec)
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if err := s.Producer.ProduceSync(ctx, rec).FirstErr(); err != nil {
		slog.Warn("produce failed", "topic", topic, "err", err)
		return http.StatusServiceUnavailable
	}
	return http.StatusAccepted
}

// stream pushes plan changes as server-sent events. A client that reconnects
// sends Last-Event-ID (a plan version) and first receives what it missed from
// the database, then the live feed, with no gap and no repeat in between.
func (s *Server) stream(w http.ResponseWriter, r *http.Request) {
	id, ok := s.known(w, r)
	if !ok {
		return
	}
	flusher, ok := w.(http.Flusher)
	if !ok {
		fail(w, http.StatusInternalServerError, "streaming unsupported")
		return
	}
	after := queryInt(r, "after", -1)
	if v, err := strconv.ParseInt(r.Header.Get("Last-Event-ID"), 10, 64); err == nil {
		after = v
	}

	// Subscribe before reading history, so nothing committed in between is lost.
	sub := s.Hub.Subscribe(id)
	defer s.Hub.Unsubscribe(id, sub)
	s.Metrics.SSEClients.Inc()
	defer s.Metrics.SSEClients.Dec()

	h := w.Header()
	h.Set("Content-Type", "text/event-stream")
	h.Set("Cache-Control", "no-cache")
	h.Set("X-Accel-Buffering", "no")
	w.WriteHeader(http.StatusOK)

	sent := after
	if after >= 0 {
		missed, err := s.Store.Changes(r.Context(), id, after, 1000)
		if err != nil {
			return
		}
		for _, c := range missed {
			data, _ := json.Marshal(c)
			fmt.Fprintf(w, "id: %d\nevent: plan\ndata: %s\n\n", c.Version, data)
			sent = c.Version
		}
	}
	fmt.Fprint(w, ": connected\n\n")
	flusher.Flush()

	heartbeat := time.NewTicker(15 * time.Second)
	defer heartbeat.Stop()
	for {
		select {
		case <-r.Context().Done():
			return
		case frame, open := <-sub.C:
			if !open {
				return // dropped for falling behind; the client reconnects and catches up
			}
			if frame.Version <= sent {
				continue
			}
			fmt.Fprintf(w, "id: %d\nevent: plan\ndata: %s\n\n", frame.Version, frame.Data)
			sent = frame.Version
			flusher.Flush()
		case <-heartbeat.C:
			fmt.Fprint(w, ": keepalive\n\n")
			flusher.Flush()
		}
	}
}
