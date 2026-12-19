package spool

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"reflect"
	"runtime"
	"runtime/pprof"
	"slices"
	"testing"
	"time"

	"pathwatch.local/pathwatch/probe/internal/result"
)

const (
	replayBatches = 1024
	batchLength   = 128
	capacity      = 64 << 20
)

func samples(batch int) []result.Result {
	rows := make([]result.Result, batchLength)
	protocols := []result.Kind{result.DNS, result.TCP, result.TLS, result.HTTP1}
	for i := range rows {
		k := batch*batchLength + i
		rows[i] = result.Result{
			TargetID: fmt.Sprintf("edge-region-%03d", i), ProbeID: "site-probe-17", Family: "ipv4", Addr: fmt.Sprintf("192.0.2.%d", i+1),
			Kind: protocols[i%4], StartedAt: time.Unix(1767225600+int64(batch)*60, int64(i*1000)).UTC(),
			Phases: map[string]time.Duration{"resolve": time.Duration(250+k%8192) * time.Microsecond},
		}
		if k%31 == 0 {
			rows[i].Err = "timeout"
		}
	}
	return rows
}

func latencyQuantiles(ns []int64) []float64 {
	slices.Sort(ns)
	var values []float64
	for _, p := range []float64{.50, .95, .99, .999} {
		values = append(values, float64(ns[int(math.Ceil(float64(len(ns))*p))-1])/1e6)
	}
	return values
}

func TestSpoolRecoveryWorkload(t *testing.T) {
	rev := os.Getenv("SPOOL_BENCH_REV")
	if rev == "" {
		t.Skip("opt-in recovery replay")
	}
	dir := t.TempDir()
	q := mustOpen(t, dir, capacity)
	exercise := func() {
		for i := 0; i < 8; i++ {
			if err := q.Append(samples(i)); err != nil {
				t.Fatal(err)
			}
			_, rs, ack, err := q.Next()
			if err != nil || !reflect.DeepEqual(rs, samples(i)) {
				t.Fatal("roundtrip", err)
			}
			if err := ack(); err != nil {
				t.Fatal(err)
			}
		}
	}
	data := make([][]result.Result, replayBatches)
	for i := range data {
		data[i] = samples(i)
	}
	exercise()
	runtime.GC()
	profile := os.Getenv("SPOOL_BENCH_PROFILE")
	var f *os.File
	if profile != "" {
		var err error
		f, err = os.Create(profile)
		if err != nil {
			t.Fatal(err)
		}
		if err := pprof.StartCPUProfile(f); err != nil {
			t.Fatal(err)
		}
	}
	var a, b runtime.MemStats
	runtime.ReadMemStats(&a)
	appendNS := make([]int64, replayBatches)
	for i, rs := range data {
		start := time.Now()
		if err := q.Append(rs); err != nil {
			t.Fatal(err)
		}
		appendNS[i] = time.Since(start).Nanoseconds()
	}
	before := q.Stats()
	if before.Batches != replayBatches || before.Dropped != 0 {
		t.Fatal(before)
	}
	ids := make([]string, replayBatches)
	for i, e := range q.state.Entries {
		ids[i] = e.ID
	}
	if err := q.Close(); err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	q = mustOpen(t, dir, capacity)
	recovery := time.Since(start)
	if q.Stats() != before {
		t.Fatal("state drift on restart")
	}
	drainNS := make([]int64, replayBatches)
	received := make([][]result.Result, replayBatches)
	for i := range received {
		begin := time.Now()
		id, rs, ack, err := q.Next()
		if err != nil || id != ids[i] {
			t.Fatalf("invalid replay %d %v", i, err)
		}
		if err := ack(); err != nil {
			t.Fatal(err)
		}
		drainNS[i] = time.Since(begin).Nanoseconds()
		received[i] = rs
	}
	runtime.ReadMemStats(&b)
	if f != nil {
		pprof.StopCPUProfile()
		if err := f.Close(); err != nil {
			t.Fatal(err)
		}
		runtime.GC()
		heap, err := os.Create(profile + ".alloc")
		if err != nil {
			t.Fatal(err)
		}
		if err = pprof.Lookup("allocs").WriteTo(heap, 0); err != nil {
			t.Fatal(err)
		}
		if err = heap.Close(); err != nil {
			t.Fatal(err)
		}
	}
	if q.Stats() != (Stats{}) {
		t.Fatal("spool not empty after drain")
	}
	if err := q.Close(); err != nil {
		t.Fatal(err)
	}
	q = mustOpen(t, dir, capacity)
	defer q.Close()
	if _, _, _, err := q.Next(); !errors.Is(err, ErrEmpty) {
		t.Fatal("acknowledged entries recovered", err)
	}
	hash := sha256.New()
	var appendTotal, drainTotal time.Duration
	for i, rs := range received {
		if !reflect.DeepEqual(data[i], rs) {
			t.Fatalf("result mismatch at batch %d", i)
		}
		if err := json.NewEncoder(hash).Encode(rs); err != nil {
			t.Fatal(err)
		}
		appendTotal += time.Duration(appendNS[i])
		drainTotal += time.Duration(drainNS[i])
	}
	exercise()
	seconds := (appendTotal + recovery + drainTotal).Seconds()
	evidence := map[string]any{
		"sha": rev, "profile": profile != "", "go": runtime.Version(), "arch": runtime.GOARCH, "os": runtime.GOOS, "procs": runtime.GOMAXPROCS(0),
		"data_sha256": fmt.Sprintf("%x", hash.Sum(nil)), "committed_bytes": before.Bytes, "batches": before.Batches, "results_per_batch": batchLength,
		"append_ms": latencyQuantiles(appendNS), "next_ack_ms": latencyQuantiles(drainNS), "append_seconds": appendTotal.Seconds(),
		"drain_seconds": drainTotal.Seconds(), "open_seconds": recovery.Seconds(), "total_seconds": seconds,
		"results_per_second": replayBatches * batchLength / seconds, "drained_per_second": replayBatches * batchLength / drainTotal.Seconds(),
		"allocated_bytes": b.TotalAlloc - a.TotalAlloc, "allocations": b.Mallocs - a.Mallocs, "gc_cycles": b.NumGC - a.NumGC, "gc_pause_ms": float64(b.PauseTotalNs-a.PauseTotalNs) / 1e6,
	}
	raw, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Printf("SPOOL %s\n", raw)
}
