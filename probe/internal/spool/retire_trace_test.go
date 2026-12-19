package spool

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"
)

// Exercise eviction, delayed and duplicate ACKs under one writer. IDs are
// random. Check their stability locally and hash the ordered logical state.
func TestSpoolTrace(t *testing.T) {
	const limit = 8192
	dir := t.TempDir()
	q := mustOpen(t, dir, limit)
	h := sha256.New()
	encode := json.NewEncoder(h)
	record := func(value any) {
		if err := encode.Encode(value); err != nil {
			t.Fatal(err)
		}
	}
	var stale func() error
	for i := 0; i < 128; i++ {
		rs := fixture()
		rs[0].TargetID = fmt.Sprintf("probe-%d / 站点", i)
		rs[0].Err = strings.Repeat("x", (i*341)%1400)
		if i%11 == 0 {
			rs[0].Err = strings.Repeat("y", 6300)
		}
		if err := q.Append(rs); err != nil {
			t.Fatal(err)
		}
		if stale != nil && i%4 == 0 {
			if err := stale(); err != nil {
				t.Fatal(err)
			}
		}
		id, result, ack, err := q.Next()
		if err != nil {
			t.Fatal(err)
		}
		record(result)
		if i%3 == 0 {
			if err = ack(); err != nil {
				t.Fatal(err)
			}
			if err = ack(); err != nil {
				t.Fatal(err)
			}
		}
		stale = ack
		stats := q.Stats()
		record(stats)
		if i%8 == 0 {
			if err = q.Close(); err != nil {
				t.Fatal(err)
			}
			q = mustOpen(t, dir, limit)
			if q.Stats() != stats {
				t.Fatal("lost state after reopen")
			}
			if i%3 != 0 {
				got, _, _, err := q.Next()
				if err != nil || got != id {
					t.Fatal("replay identity", err)
				}
			}
			stale = nil
		}
		if i%9 == 0 {
			rs[0].Err = strings.Repeat("z", limit)
			if q.Append(rs) == nil || q.Stats() != stats {
				t.Fatal("oversize append changed state")
			}
		}
		files, err := os.ReadDir(dir)
		if err != nil {
			t.Fatal(err)
		}
		if len(files) != stats.Batches+2 {
			t.Fatalf("%d files after step %d: %+v", len(files), i, stats)
		}
	}
	if q.Stats().Dropped == 0 {
		t.Fatal("expected eviction")
	}
	fmt.Printf("TRACE %x\n", h.Sum(nil))
}
