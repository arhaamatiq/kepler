package fleet

import (
	"context"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestCoalescerKeepsOnlyTheNewestPerKey(t *testing.T) {
	c := NewCoalescer[int]()
	if c.Put("a", 1) {
		t.Fatal("first put must not report a replacement")
	}
	c.Put("b", 10)
	if !c.Put("a", 2) || !c.Put("a", 3) {
		t.Fatal("later puts for the same key must replace")
	}
	if c.Len() != 2 {
		t.Fatalf("want 2 pending, got %d", c.Len())
	}
	ctx := context.Background()
	first, _ := c.Take(ctx)
	second, _ := c.Take(ctx)
	if first != 3 || second != 10 {
		t.Fatalf("want newest of a (3) then b (10), got %d then %d", first, second)
	}
}

func TestCoalescerTakeStopsWithContext(t *testing.T) {
	c := NewCoalescer[int]()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if _, ok := c.Take(ctx); ok {
		t.Fatal("take on an empty queue must fail when the context ends")
	}
}

// Many producers flooding a few keys, several workers draining: every key's
// final value must be delivered, and the queue must never grow beyond the
// number of keys.
func TestCoalescerUnderConcurrentLoad(t *testing.T) {
	const keys, perKey, workers = 20, 5000, 4
	c := NewCoalescer[int]()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var mu sync.Mutex
	newest := map[int]int{} // key -> highest value any worker has taken
	var delivered atomic.Int64
	var wg sync.WaitGroup
	for w := 0; w < workers; w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				v, ok := c.Take(ctx)
				if !ok {
					return
				}
				// A worker may record an older value after another has taken a
				// newer one, so comparing and storing must be one step.
				mu.Lock()
				newest[v/1_000_000] = max(newest[v/1_000_000], v)
				mu.Unlock()
				delivered.Add(1)
			}
		}()
	}

	var producers sync.WaitGroup
	var maxLen atomic.Int64
	for k := 0; k < keys; k++ {
		producers.Add(1)
		go func(k int) {
			defer producers.Done()
			for i := 1; i <= perKey; i++ {
				c.Put(fmt.Sprint(k), k*1_000_000+i)
				if n := int64(c.Len()); n > maxLen.Load() {
					maxLen.Store(n)
				}
			}
		}(k)
	}
	producers.Wait()
	deadline := time.Now().Add(5 * time.Second)
	for c.Len() > 0 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	time.Sleep(20 * time.Millisecond)
	cancel()
	wg.Wait()

	if n := maxLen.Load(); n > keys {
		t.Fatalf("queue grew to %d with only %d keys", n, keys)
	}
	for k := 0; k < keys; k++ {
		if v := newest[k]; v != k*1_000_000+perKey {
			t.Fatalf("key %d: final value not delivered (got %d)", k, v)
		}
	}
	if n := delivered.Load(); n >= keys*perKey {
		t.Logf("no coalescing happened (%d deliveries); producers were slower than workers", n)
	}
}
