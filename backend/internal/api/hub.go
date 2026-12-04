package api

import (
	"encoding/json"
	"sync"

	"github.com/arhaamatiq/kepler/backend/internal/store"
)

// Hub fans plan changes out to connected SSE clients.
//
// Each subscriber has a small buffer. A client that cannot keep up is dropped
// instead of slowing the others or growing memory without bound; it reconnects
// with Last-Event-ID and catches up from the database.
type Hub struct {
	mu      sync.Mutex
	subs    map[string]map[*Subscriber]struct{}
	last    map[string]int64 // highest version broadcast per scenario
	Dropped func()
}

type Subscriber struct {
	C chan Frame
}

// Frame is one SSE message.
type Frame struct {
	Version int64
	Data    []byte
}

func NewHub() *Hub {
	return &Hub{subs: map[string]map[*Subscriber]struct{}{}, last: map[string]int64{}}
}

func (h *Hub) Subscribe(scenario string) *Subscriber {
	s := &Subscriber{C: make(chan Frame, 64)}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.subs[scenario] == nil {
		h.subs[scenario] = map[*Subscriber]struct{}{}
	}
	h.subs[scenario][s] = struct{}{}
	return s
}

func (h *Hub) Unsubscribe(scenario string, s *Subscriber) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if _, ok := h.subs[scenario][s]; ok {
		delete(h.subs[scenario], s)
		close(s.C)
	}
}

// Publish broadcasts a change. The outbox delivers at least once, so a
// version at or below the last one seen is a repeat and is ignored.
func (h *Hub) Publish(c store.PlanChange) (delivered bool) {
	data, err := json.Marshal(c)
	if err != nil {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if c.Version <= h.last[c.Scenario] {
		return false
	}
	h.last[c.Scenario] = c.Version
	for s := range h.subs[c.Scenario] {
		select {
		case s.C <- Frame{Version: c.Version, Data: data}:
		default:
			delete(h.subs[c.Scenario], s)
			close(s.C)
			if h.Dropped != nil {
				h.Dropped()
			}
		}
	}
	return true
}

// Clients is the number of connected subscribers.
func (h *Hub) Clients() int {
	h.mu.Lock()
	defer h.mu.Unlock()
	n := 0
	for _, set := range h.subs {
		n += len(set)
	}
	return n
}
