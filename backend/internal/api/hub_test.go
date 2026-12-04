package api

import (
	"testing"

	"github.com/arhaamatiq/kepler/backend/internal/store"
)

func TestHubDeliversInOrderAndIgnoresRepeats(t *testing.T) {
	h := NewHub()
	sub := h.Subscribe("s")
	other := h.Subscribe("other")

	for _, v := range []int64{1, 2, 2, 1, 3} { // 2 and 1 arrive again: at-least-once delivery
		h.Publish(store.PlanChange{Scenario: "s", Version: v})
	}
	h.Unsubscribe("s", sub)

	var got []int64
	for f := range sub.C {
		got = append(got, f.Version)
	}
	if len(got) != 3 || got[0] != 1 || got[1] != 2 || got[2] != 3 {
		t.Fatalf("want versions [1 2 3], got %v", got)
	}
	if len(other.C) != 0 {
		t.Fatal("a subscriber received another scenario's changes")
	}
}

func TestHubDropsAClientThatCannotKeepUp(t *testing.T) {
	h := NewHub()
	dropped := 0
	h.Dropped = func() { dropped++ }
	slow := h.Subscribe("s")
	fast := h.Subscribe("s")

	for v := int64(1); v <= 200; v++ {
		h.Publish(store.PlanChange{Scenario: "s", Version: v})
		select { // the fast client reads as it goes; the slow one never does
		case <-fast.C:
		default:
		}
	}
	if dropped != 1 {
		t.Fatalf("want exactly the slow client dropped, got %d drops", dropped)
	}
	n := 0
	for range slow.C { // closed by the hub, so this terminates
		n++
	}
	if n != cap(slow.C) {
		t.Fatalf("slow client should hold a full buffer and no more, got %d", n)
	}
	if h.Clients() != 1 {
		t.Fatalf("want 1 client left, got %d", h.Clients())
	}
}
