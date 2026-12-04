// Package fleet ingests satellite telemetry.
package fleet

import (
	"context"
	"sync"
)

// Coalescer is a bounded queue for telemetry in which only the newest report
// per satellite is kept. Telemetry describes current state, so when reports
// arrive faster than they can be stored, the useful response is to skip the
// ones already out of date, not to fall further behind storing them. Memory
// is bounded by the number of satellites, whatever the arrival rate.
type Coalescer[T any] struct {
	mu      sync.Mutex
	pending map[string]T
	order   []string // keys in arrival order of their oldest unserved report
	ready   chan struct{}
}

func NewCoalescer[T any]() *Coalescer[T] {
	return &Coalescer[T]{pending: map[string]T{}, ready: make(chan struct{}, 1)}
}

// Put queues a report, replacing an unserved one with the same key. It
// reports whether it replaced one.
func (c *Coalescer[T]) Put(key string, v T) (replaced bool) {
	c.mu.Lock()
	_, replaced = c.pending[key]
	c.pending[key] = v
	if !replaced {
		c.order = append(c.order, key)
	}
	c.mu.Unlock()
	select {
	case c.ready <- struct{}{}:
	default:
	}
	return replaced
}

// Take blocks until a report is available or ctx ends.
func (c *Coalescer[T]) Take(ctx context.Context) (v T, ok bool) {
	for {
		c.mu.Lock()
		if len(c.order) > 0 {
			key := c.order[0]
			c.order = c.order[1:]
			v = c.pending[key]
			delete(c.pending, key)
			more := len(c.order) > 0
			c.mu.Unlock()
			if more { // let another worker in
				select {
				case c.ready <- struct{}{}:
				default:
				}
			}
			return v, true
		}
		c.mu.Unlock()
		select {
		case <-ctx.Done():
			return v, false
		case <-c.ready:
		}
	}
}

func (c *Coalescer[T]) Len() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.order)
}
