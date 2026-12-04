// Package audit implements the hash chain that makes the plan-change log
// tamper-evident: each entry's hash covers the previous entry's hash, so an
// edited, removed or reordered row breaks every hash after it.
package audit

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
)

// GenesisHash is the prev_hash of the first entry in every chain.
var GenesisHash = make([]byte, sha256.Size)

// Hash binds an entry to its position and to everything before it. Lengths
// are written before the variable-size fields so that no two different
// (scenario, entry) pairs can serialise to the same bytes.
func Hash(prev []byte, scenario string, seq int64, entry []byte) []byte {
	h := sha256.New()
	h.Write(prev)
	var n [8]byte
	binary.BigEndian.PutUint64(n[:], uint64(len(scenario)))
	h.Write(n[:])
	h.Write([]byte(scenario))
	binary.BigEndian.PutUint64(n[:], uint64(seq))
	h.Write(n[:])
	binary.BigEndian.PutUint64(n[:], uint64(len(entry)))
	h.Write(n[:])
	h.Write(entry)
	return h.Sum(nil)
}

// Row is one stored audit entry.
type Row struct {
	Seq      int64
	Entry    []byte
	PrevHash []byte
	Hash     []byte
}

// Verify walks a chain in sequence order and reports the first break.
func Verify(scenario string, rows []Row) error {
	prev := GenesisHash
	for i, r := range rows {
		if want := int64(i + 1); r.Seq != want {
			return fmt.Errorf("seq %d: expected seq %d (entry missing or reordered)", r.Seq, want)
		}
		if !bytes.Equal(r.PrevHash, prev) {
			return fmt.Errorf("seq %d: prev_hash does not match the entry before it", r.Seq)
		}
		if !bytes.Equal(r.Hash, Hash(prev, scenario, r.Seq, r.Entry)) {
			return fmt.Errorf("seq %d: hash does not match its contents", r.Seq)
		}
		prev = r.Hash
	}
	return nil
}
