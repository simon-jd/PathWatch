# Why did home keep the primary route for 230 seconds?

**Dropping only home → cloud traffic on the primary reproduced the
timeout with graceful restart (GR) helper on (5/5) and off (5/5).**
With FRR 8.4.4, 60/180 s BGP timers and no BFD, reversing the drop made
cloud keep the primary instead. With both directions blocked, both routers
switched in 10/10 trials. The [matched controls](tables.md#matched-baseline-comparisons) show that
helper was neither necessary nor sufficient for home to keep the primary. The
[archived drill](replay.md#what-the-archived-timeout-establishes) lacks the
exact rule and negotiated state, so its cause remains uncertain.

In the [ping-only replay](replay.md#result-on-2026-12-12), cloud logged
Hold Timer Expired and switched at +173.631 s. Home had received another
keepalive, resetting its 180 s hold timer. In all 20 [loaded one-way trials](README.md#one-way-deadline),
the side that kept the primary received one more keepalive around +51 s.
Its session showed Established throughout sampling. The final sample
put the last read 178–179 s earlier. Neither router showed a stale primary
in the 30 baseline trials.

Neither one-way baseline recovered by cutoff. All 45,982 pings timed out.
Of 92,000 GETs due, 545 succeeded, all **after** cutoff. All 46,000 Reports
failed. The original TCP socket closed in all ten home → cloud trials.
In the reverse direction, neither closure nor a fresh echo was observed.

## When did traffic return?

[Route changes](tables.md#route-changes) and [application impact](tables.md#application-impact-and-f4-detection)
cover all 54 cells, five trials each. The medians below pool trials across
helper modes and tested versions within each row. **Both** runs from fault
injection to simultaneous backup. **Δ** runs from that event to a fresh
success after the last failed slot, or the first fresh success if no calls
failed. Each delay is computed per trial. The shared gRPC channel can
reconnect. Only a new echo on the original TCP socket demonstrates survival.

| Timers | Primary loss | Trials | Both (s) | GET Δ (ms) | Report Δ (s) | TCP Δ (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 60/180 s | both ways | 10 | 172.143 | 29.8 | 40.579 | all closed |
| 3/9 s | home → cloud | 20 | 9.402 | 32.2 | 3.798 | 3.792 |
| 3/9 s | cloud → home | 20 | 11.600 | 29.4 | 2.397 | 1.521 |
| 3/9 s | both ways | 20 | 6.393 | 27.8 | 2.248 | 2.237 |
| BFD 300 ms × 3 | home → cloud | 20 | 0.838 | 25.0 | 0.666 | 0.673 |
| BFD 300 ms × 3 | cloud → home | 20 | 0.823 | 27.3 | 0.734 | 0.710 |
| BFD 300 ms × 3 | both ways | 20 | 0.832 | 26.2 | 0.656 | 0.667 |

* **With BFD, replies paused but met the 3 s deadline.** All 36,000 GETs
  and 18,000 Reports succeeded in the 60 BFD trials above. The median
  longest Report reply gap was still 1.565 s.
* **One home daemon served both paths.** Killing it (F3a) left both routes
  withdrawn and requests unrecovered at 30 s in 40/40 trials. Restarting
  it (F3b) restored both primaries in 40/40. Cloud briefly used backup in
  14, home in none. Median GET, Report and original-socket echo times from
  injection were 5.386, 6.468 and 6.461 s respectively.

## What caught the forwarding black hole?

**PathWatch's TCP probe and CUSUM flagged all 40 F4 trials in a median
2.032 s from injection** (range 1.813–2.289 s). Both routers kept their
primary routes for 30 s. BGP connection counters stayed unchanged and
every configured BFD peer was up at the final check. Neither GET nor
Report recovered in that window.

The [lab detector](README.md#f4-detection) fired on the fourth consecutive
TCP timeout in every trial. It used a fixed 5% reference failure rate and
updated twice per second. Production uses five-minute latency windows and
a learned baseline. These times measure local detection only.

## Limits

The [local lab](README.md) used fresh sessions and two WireGuard tunnels
on separate Docker bridges on [one host](environment.md).
The old tunnels shared an underlay. All [planned cells](matrix.md) ran.
Only the six baseline cells test 230 s. Fault directions ran in separate
windows. One-second BGP samples can miss brief stale states. Route events
read together share a timestamp. Report tests acknowledgement only.
