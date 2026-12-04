package audit

import (
	"strings"
	"testing"
)

func chain(scenario string, entries ...string) []Row {
	rows := make([]Row, 0, len(entries))
	prev := GenesisHash
	for i, e := range entries {
		h := Hash(prev, scenario, int64(i+1), []byte(e))
		rows = append(rows, Row{Seq: int64(i + 1), Entry: []byte(e), PrevHash: prev, Hash: h})
		prev = h
	}
	return rows
}

func TestVerifyAcceptsAnIntactChain(t *testing.T) {
	if err := Verify("s", chain("s", "a", "b", "c")); err != nil {
		t.Fatal(err)
	}
	if err := Verify("s", nil); err != nil {
		t.Fatal(err)
	}
}

func TestVerifyDetectsTampering(t *testing.T) {
	cases := map[string]func([]Row) []Row{
		"edited entry":  func(r []Row) []Row { r[1].Entry = []byte("B"); return r },
		"deleted entry": func(r []Row) []Row { return append(r[:1], r[2:]...) },
		"swapped entries": func(r []Row) []Row {
			r[1], r[2] = r[2], r[1]
			return r
		},
		"rewritten entry with recomputed hash": func(r []Row) []Row {
			r[1].Entry = []byte("B")
			r[1].Hash = Hash(r[1].PrevHash, "s", r[1].Seq, r[1].Entry)
			return r
		},
		"truncated head": func(r []Row) []Row { return r[1:] },
	}
	for name, tamper := range cases {
		t.Run(name, func(t *testing.T) {
			if err := Verify("s", tamper(chain("s", "a", "b", "c"))); err == nil {
				t.Fatal("tampering went undetected")
			}
		})
	}
}

func TestChainsAreBoundToTheirScenario(t *testing.T) {
	err := Verify("other", chain("s", "a"))
	if err == nil || !strings.Contains(err.Error(), "hash") {
		t.Fatalf("a chain replayed under another scenario must not verify, got %v", err)
	}
}

func TestHashSeparatesFieldBoundaries(t *testing.T) {
	a := Hash(GenesisHash, "ab", 1, []byte("c"))
	b := Hash(GenesisHash, "a", 1, []byte("bc"))
	if string(a) == string(b) {
		t.Fatal("different (scenario, entry) pairs hashed alike")
	}
}
