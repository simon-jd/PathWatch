//go:build ignore

// Compiled with querygen by build-load.sh for this lab only.
package main

import (
	"context"
	"encoding/json"
	"io"
	"math"
	"os"
	"sync"
	"time"

	"golang.org/x/sys/unix"
	"pathwatch.local/pathwatch/anomaly"
	"pathwatch.local/pathwatch/probe/internal/result"
	"pathwatch.local/pathwatch/probe/internal/tcpprobe"
)

func mono() int64 {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts); err != nil {
		panic(err)
	}
	return ts.Nano()
}

type observation struct {
	Kind  string  `json:"kind"`
	Seq   int     `json:"seq"`
	Due   int64   `json:"due_ns"`
	Start int64   `json:"start_ns"`
	End   int64   `json:"end_ns"`
	Code  string  `json:"code"`
	Alarm bool    `json:"alarm,omitempty"`
	Sum   float64 `json:"sum,omitempty"`
}

func trace(ctx context.Context, cfg config) {
	if cfg.rps != 20 || cfg.reportRps != 10 {
		panic("expected 20 GETs and 10 Reports per second")
	}
	probe, err := tcpprobe.New(tcpprobe.Config{ProbeID: "lab", Timeout: 300 * time.Millisecond})
	if err != nil {
		panic(err)
	}
	target := result.Target{ID: "echo", Host: "10.212.3.3", Port: 27211}

	// Close stdin to stop scheduling, then allow outstanding calls their full deadlines.
	stop := make(chan struct{})
	go func() { _, _ = io.Copy(io.Discard, os.Stdin); close(stop) }()
	enc := json.NewEncoder(os.Stdout)
	var lock sync.Mutex
	emit := func(row any) {
		lock.Lock()
		defer lock.Unlock()
		if err := enc.Encode(row); err != nil {
			panic(err)
		}
	}
	var wg sync.WaitGroup
	detector := anomaly.CUSUM{K: 0.5, H: 12}
	var probeLock sync.Mutex
	nextProbe := 0
	launch := func(kind string, seq int, due int64) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			row := observation{Kind: kind, Seq: seq, Due: due, Start: mono()}
			switch kind {
			case "get":
				row.Code = get(ctx, cfg, time.Now())
			case "report":
				row.Code = postReport(ctx, cfg, time.Now(), uint64(seq+1))
			case "probe":
				answers, err := probe.Probe(ctx, target)
				if err != nil || len(answers) != 1 || answers[0].Addr != target.Host {
					panic("unexpected TCP probe result")
				}
				x := 0.0
				row.Code = "OK"
				if answers[0].Err != "" {
					x, row.Code = 1, answers[0].Err
				}
				probeLock.Lock()
				if seq != nextProbe {
					panic("out-of-order TCP probe")
				}
				nextProbe++
				const p = 0.05
				row.Alarm = detector.Update((x - p) / math.Sqrt(p*(1-p)))
				row.Sum = detector.Sum
				probeLock.Unlock()
			}
			row.End = mono()
			emit(row)
		}()
	}
	// Absolute deadlines preserve all slots, even when an earlier call is still blocked.
	base := mono()
	for i := 0; ; i++ {
		due := base + int64(i)*int64(50*time.Millisecond)
		time.Sleep(time.Duration(due - mono()))
		select {
		case <-stop:
			wg.Wait()
			emit(map[string]int64{"stopped_ns": mono(), "next_ns": due})
			return
		default:
		}
		launch("get", i, due)
		if i%2 == 0 {
			launch("report", i/2, due)
		}
		if i%10 == 0 {
			launch("probe", i/10, due)
		}
	}
}
