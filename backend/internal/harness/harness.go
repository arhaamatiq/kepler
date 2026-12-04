// Package harness holds what the chaos and burst tools share: a client that
// retries until accepted, a generator of valid disruptions, and a measure of
// consumer lag taken from the source of truth.
package harness

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"net"
	"net/http"
	"sync/atomic"
	"time"

	"github.com/google/uuid"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/arhaamatiq/kepler/backend/internal/bus"
	"github.com/arhaamatiq/kepler/backend/internal/event"
	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// Scenario is the part of the scenario description the tools need.
type Scenario struct {
	ID         string
	HorizonS   int32    `json:"horizon_s"`
	Satellites []string // ids
	UrgentPool []string // task ids that can be revealed as urgent requests
}

func LoadScenario(base, id string) (Scenario, error) {
	var raw struct {
		HorizonS   int32 `json:"horizon_s"`
		Satellites []struct {
			ID string `json:"id"`
		} `json:"satellites"`
		Tasks []struct {
			ID     string `json:"id"`
			Urgent bool   `json:"urgent_pool"`
		} `json:"tasks"`
	}
	if err := GetJSON(base+"/v1/scenarios/"+id, &raw); err != nil {
		return Scenario{}, err
	}
	sc := Scenario{ID: id, HorizonS: raw.HorizonS}
	for _, s := range raw.Satellites {
		sc.Satellites = append(sc.Satellites, s.ID)
	}
	for _, t := range raw.Tasks {
		if t.Urgent {
			sc.UrgentPool = append(sc.UrgentPool, t.ID)
		}
	}
	return sc, nil
}

// Disruption returns a random event at scenario time t that the solver will
// accept or, for an urgent request naming a task already revealed, reject:
// both are outcomes the pipeline has to record exactly once.
func (sc Scenario) Disruption(t int32) event.Disruption {
	switch r := rand.IntN(100); {
	case r < 75:
		return event.Disruption{Type: event.Outage, TimeS: t, UntilS: t + 30,
			Satellites: []string{sc.Satellites[rand.IntN(len(sc.Satellites))]}}
	case r < 90:
		return event.Disruption{Type: event.Cloud, TimeS: t, Windows: []int32{rand.Int32N(3000), rand.Int32N(3000)}}
	default:
		return event.Disruption{Type: event.Urgent, TimeS: t, Tasks: []string{sc.UrgentPool[rand.IntN(len(sc.UrgentPool))]}}
	}
}

// Post sends one disruption and reports the HTTP status, or 0 if the request
// did not complete.
func Post(base, scenario string, id uuid.UUID, body []byte) int {
	req, _ := http.NewRequest(http.MethodPost, base+"/v1/scenarios/"+scenario+"/disruptions", bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Idempotency-Key", id.String())
	resp, err := client.Do(req)
	if err != nil {
		return 0
	}
	resp.Body.Close()
	return resp.StatusCode
}

var client = &http.Client{Timeout: 10 * time.Second}

// PostUntilAccepted retries with the same idempotency key until the backend
// takes the event: at-least-once from the client's side.
func PostUntilAccepted(base, scenario string, id uuid.UUID, body []byte, retries *atomic.Int64) {
	for Post(base, scenario, id, body) != http.StatusAccepted {
		retries.Add(1)
		time.Sleep(50 * time.Millisecond)
	}
}

// Lag is how far the coordinator's stored position is behind the end of the
// disruptions topic, summed over partitions.
func Lag(ctx context.Context, brokers string, st *store.Store) (int64, error) {
	cl, err := kgo.NewClient(kgo.SeedBrokers(brokers))
	if err != nil {
		return 0, err
	}
	defer cl.Close()
	ends, err := kadm.NewClient(cl).ListEndOffsets(ctx, bus.TopicDisruptions)
	if err != nil {
		return 0, err
	}
	stored, err := st.Offsets(ctx, bus.TopicDisruptions+".coordinator", bus.TopicDisruptions)
	if err != nil {
		return 0, err
	}
	var behind int64
	ends.Each(func(o kadm.ListedOffset) { behind += o.Offset - stored[o.Partition] })
	return behind, nil
}

func Ready(base string) bool {
	resp, err := (&http.Client{Timeout: 2 * time.Second}).Get(base + "/readyz")
	if err != nil {
		return false
	}
	resp.Body.Close()
	return resp.StatusCode == http.StatusNoContent
}

func Dial(addr string) bool {
	conn, err := net.DialTimeout("tcp", addr, time.Second)
	if err != nil {
		return false
	}
	conn.Close()
	return true
}

func GetJSON(url string, v any) error {
	resp, err := client.Get(url)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("%s: %s", url, resp.Status)
	}
	return json.NewDecoder(resp.Body).Decode(v)
}

// Until polls ok until it holds or the limit passes.
func Until(limit time.Duration, ok func() bool) error {
	deadline := time.Now().Add(limit)
	for !ok() {
		if time.Now().After(deadline) {
			return fmt.Errorf("gave up after %s", limit)
		}
		time.Sleep(50 * time.Millisecond)
	}
	return nil
}
