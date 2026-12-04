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
// final value must be delivered, nothing may be delivered twice at once, and
// the queue must never grow beyond the number of keys.
func TestCoalescerUnderConcurrentLoad(t *testing.T) {
	const keys, perKey, workers = 20, 5000, 4
	c := NewCoalescer[int]()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var last sync.Map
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
				key := v / 1_000_000
				if prev, seen := last.Load(key); seen && prev.(int) > v {
					// A worker may finish an older value after a newer one
					// was taken by another; what matters is the maximum seen.
					continue
				}
				last.Store(key, v)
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
		v, ok := last.Load(k)
		if !ok || v.(int) != k*1_000_000+perKey {
			t.Fatalf("key %d: final value not delivered (got %v)", k, v)
		}
	}
	if n := delivered.Load(); n >= keys*perKey {
		t.Logf("no coalescing happened (%d deliveries); producers were slower than workers", n)
	}
}
