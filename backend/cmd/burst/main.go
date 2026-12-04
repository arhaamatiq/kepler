// Command burst measures how the backend rides out a demand spike.
//
// It sends disruptions at a fixed rate for a fixed time (open loop: the
// sender does not slow down when the backend does), samples consumer lag
// every second from Kafka's end offsets and the offsets stored in Postgres,
// and reports how long lag takes to return to zero once the burst ends.
//
// Run it against a stack that has just been started, so the scenario's whole
// horizon is available for events:
//
//	go run ./cmd/burst -rate 10 -duration 10m
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"net/http"
	"os"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/google/uuid"

	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/harness"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

type report struct {
	Scenario        string  `json:"scenario"`
	RatePerS        float64 `json:"rate_per_s"`
	DurationS       float64 `json:"duration_s"`
	Sent            int64   `json:"sent"`
	Accepted        int64   `json:"accepted"`
	Shed            int64   `json:"shed_with_503"`
	Failed          int64   `json:"failed"`
	Handled         int     `json:"handled"`
	PeakLag         int64   `json:"peak_lag"`
	LagAtBurstEnd   int64   `json:"lag_at_burst_end"`
	RecoveryS       float64 `json:"seconds_to_zero_lag_after_burst"`
	EventToCommitMs struct {
		P50, P95, P99, Max float64
	} `json:"event_to_commit_ms"`
	OutsideSolverMs struct {
		P50, P95, P99 float64
	} `json:"outside_solver_ms"`
	StreamAgeMs struct {
		P50, P95, P99 float64
		Received      int
	} `json:"commit_to_stream_client_ms"`
	LagSamples []int64 `json:"lag_per_second"`
}

func main() {
	base := flag.String("base", "http://localhost:8080", "backend URL")
	dsn := flag.String("dsn", "postgres://kepler:kepler@localhost:55433/kepler", "the backend's database")
	brokers := flag.String("brokers", "localhost:9094", "Kafka brokers")
	prefix := flag.String("topic-prefix", "kepler", "the backend's KEPLER_TOPIC_PREFIX")
	scenarioID := flag.String("scenario", "", "scenario id; default is the backend's first")
	rate := flag.Float64("rate", 10, "disruptions per second")
	duration := flag.Duration("duration", 10*time.Minute, "length of the burst")
	out := flag.String("out", "", "write the report to this file")
	flag.Parse()
	bus.SetPrefix(*prefix)

	rep, err := run(*base, *dsn, *brokers, *scenarioID, *rate, *duration)
	body, _ := json.MarshalIndent(rep, "", "  ")
	fmt.Println(string(body))
	if *out != "" {
		_ = os.WriteFile(*out, append(body, '\n'), 0o644)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "FAIL:", err)
		os.Exit(1)
	}
}

func run(base, dsn, brokers, scenarioID string, rate float64, duration time.Duration) (*report, error) {
	ctx := context.Background()
	rep := &report{RatePerS: rate, DurationS: duration.Seconds()}
	if scenarioID == "" {
		var list []struct {
			ID string `json:"id"`
		}
		if err := harness.GetJSON(base+"/v1/scenarios", &list); err != nil || len(list) == 0 {
			return rep, fmt.Errorf("no scenario: %v", err)
		}
		scenarioID = list[0].ID
	}
	rep.Scenario = scenarioID
	sc, err := harness.LoadScenario(base, scenarioID)
	if err != nil {
		return rep, err
	}
	var plan struct {
		NowS    int32 `json:"now_s"`
		Version int64 `json:"version"`
	}
	if err := harness.GetJSON(base+"/v1/scenarios/"+scenarioID+"/plan", &plan); err != nil {
		return rep, err
	}
	st, err := store.Open(ctx, dsn)
	if err != nil {
		return rep, err
	}
	defer st.Close()

	// Events must move forward in scenario time; spread them over what is left.
	total := int(rate * duration.Seconds())
	room := sc.HorizonS*95/100 - plan.NowS
	if int(room) < total {
		return rep, fmt.Errorf("scenario has %d s left, too little for %d events; restart the stack", room, total)
	}
	step := float64(room) / float64(total)

	// A stream client, as the console is one: how old is a plan change by the
	// time it arrives over server-sent events?
	_, stopStream := streamAges(base, scenarioID)

	var sent, accepted, shed, failed atomic.Int64
	var wg sync.WaitGroup
	slots := make(chan struct{}, 512) // bound on concurrent requests from this tool, not on the server
	tick := time.NewTicker(time.Duration(float64(time.Second) / rate))
	sampling := make(chan struct{})
	var mu sync.Mutex
	go func() { // lag, once a second, until told to stop
		for {
			select {
			case <-sampling:
				return
			case <-time.After(time.Second):
				if lag, err := harness.Lag(ctx, brokers, st); err == nil {
					mu.Lock()
					rep.LagSamples = append(rep.LagSamples, lag)
					rep.PeakLag = max(rep.PeakLag, lag)
					mu.Unlock()
				}
			}
		}
	}()

	for i := 0; i < total; i++ {
		<-tick.C
		t := plan.NowS + 1 + int32(float64(i)*step)
		body, _ := json.Marshal(sc.Disruption(t))
		sent.Add(1)
		wg.Add(1)
		slots <- struct{}{}
		go func() {
			defer wg.Done()
			defer func() { <-slots }()
			switch harness.Post(base, scenarioID, uuid.New(), body) {
			case http.StatusAccepted:
				accepted.Add(1)
			case http.StatusServiceUnavailable:
				shed.Add(1) // the server said it was saturated; an open-loop sender does not retry
			default:
				failed.Add(1)
			}
		}()
	}
	tick.Stop()
	wg.Wait()
	burstEnd := time.Now()
	rep.Sent, rep.Accepted, rep.Shed, rep.Failed = sent.Load(), accepted.Load(), shed.Load(), failed.Load()
	rep.LagAtBurstEnd, _ = harness.Lag(ctx, brokers, st)

	recovered := harness.Until(10*time.Minute, func() bool {
		lag, err := harness.Lag(ctx, brokers, st)
		return err == nil && lag == 0
	})
	rep.RecoveryS = time.Since(burstEnd).Seconds()
	close(sampling)
	if recovered != nil {
		return rep, fmt.Errorf("lag did not return to zero: %w", recovered)
	}

	changes, err := st.Changes(ctx, scenarioID, plan.Version, total+10)
	if err != nil {
		return rep, err
	}
	rep.Handled = len(changes)
	var whole, outside []float64
	for _, c := range changes {
		ms := float64(c.CommittedAt.Sub(c.ReceivedAt).Microseconds()) / 1000
		whole = append(whole, ms)
		outside = append(outside, ms-c.SolverMs)
	}
	rep.EventToCommitMs.P50, rep.EventToCommitMs.P95, rep.EventToCommitMs.P99 = pct(whole, 50), pct(whole, 95), pct(whole, 99)
	rep.EventToCommitMs.Max = pct(whole, 100)
	rep.OutsideSolverMs.P50, rep.OutsideSolverMs.P95, rep.OutsideSolverMs.P99 = pct(outside, 50), pct(outside, 95), pct(outside, 99)
	seen := stopStream()
	rep.StreamAgeMs.Received = len(seen)
	rep.StreamAgeMs.P50, rep.StreamAgeMs.P95, rep.StreamAgeMs.P99 = pct(seen, 50), pct(seen, 95), pct(seen, 99)
	if rep.RecoveryS > 60 {
		return rep, fmt.Errorf("lag took %.0f s to clear, over the 60 s target", rep.RecoveryS)
	}
	return rep, nil
}

// streamAges connects to the plan-change stream and records, for each change,
// the time from its commit to its arrival here. The returned function stops
// the client and yields the samples in milliseconds.
func streamAges(base, scenario string) (*sync.Mutex, func() []float64) {
	var mu sync.Mutex
	var samples []float64
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		req, _ := http.NewRequestWithContext(ctx, http.MethodGet, base+"/v1/scenarios/"+scenario+"/stream", nil)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			return
		}
		defer resp.Body.Close()
		lines := bufio.NewScanner(resp.Body)
		lines.Buffer(make([]byte, 1<<20), 16<<20)
		for lines.Scan() {
			data, ok := strings.CutPrefix(lines.Text(), "data: ")
			if !ok {
				continue
			}
			var change struct {
				CommittedAt time.Time `json:"committed_at"`
			}
			if json.Unmarshal([]byte(data), &change) == nil && !change.CommittedAt.IsZero() {
				mu.Lock()
				samples = append(samples, float64(time.Since(change.CommittedAt).Microseconds())/1000)
				mu.Unlock()
			}
		}
	}()
	return &mu, func() []float64 {
		cancel()
		<-done
		mu.Lock()
		defer mu.Unlock()
		return samples
	}
}

func pct(xs []float64, q float64) float64 {
	if len(xs) == 0 {
		return 0
	}
	sort.Float64s(xs)
	return xs[min(len(xs)-1, int(q/100*float64(len(xs))))]
}
