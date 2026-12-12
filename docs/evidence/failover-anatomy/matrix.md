# Local failover trial protocol

The primary question is whether home retains the primary route for the
entire 230 s of the archived failure. Use [the single replay](replay.md)
first. Keep it separate from these loaded trials. Inspect any mismatch
against the archive before continuing. If unresolved after two days,
continue and label the historical result unreplicated.

## Design fixed before timed trials

| Profile | Keepalive / hold | BFD | Versions | Faults | Window | Trials |
| --- | --- | --- | --- | --- | --- | ---: |
| baseline | 60 / 180 s | off | 8.4.4 | F1a, F1b, F2 | 230 s | 30 |
| tuned | 3 / 9 s | off | 8.4.4, 10.7.1 | all six | 30 s | 120 |
| bfd | 60 / 180 s | 300 ms × 3 | 8.4.4, 10.7.1 | all six | 30 s | 120 |

Each cell has five repetitions per helper mode. Use FRR's default helper
on both routers for **on**, and `bgp graceful-restart-disable` on both
for **off**. Verify the local mode, negotiated timers, both peers and
path preferences at both ends before each injection. Verify both local
and remote BFD intervals and multipliers on active sessions. Use a fresh
topology, keys, daemons and client connections for each trial.

[The schedule](matrix.py) pairs helper modes within version and repetition.
Reverse their order each repetition. Also reverse which version goes first,
with opposite helper order across versions. Alternate the starting order
across faults. Keep each crossover in the same measurement window. The
short profiles split after repetition three. Baseline uses one longer unit
per fault. All processes and containers share the same reserved CPU set.
Record the actual kernel and CPU IDs in every run. Reject overlapping or
preempted units for timing, preserve their records and repeat those units
in new directories. Continue at the first unfinished unit.

## Injection on r-home

| Fault | Operation |
| --- | --- |
| F1a | Drop primary WireGuard UDP from home to cloud in OUTPUT. |
| F1b | Drop primary WireGuard UDP from cloud to home in INPUT. |
| F2 | Install F1a then F1b, keeping both in force. |
| F3a | SIGKILL the local bgpd, verify exit and leave it down. |
| F3b | SIGTERM the local bgpd, wait for exit, start it and reload its saved configuration. |
| F4 | Drop forwarded client/server traffic in both directions on the primary tunnel. Locally generated and received BGP and BFD traffic bypasses FORWARD. |

[Exact arguments](faults.py) are recorded in `fault.json`. Check packet
counters for each UDP rule. F4 requires both FORWARD rules and a positive
total since a lost request may generate no reply. Both BGP peers belong
to one daemon, so F3 can lose both routes. There is no supervisor or
artificial delay before F3b restarts. Leave the impairment in place until
collection finishes. No healing by teardown counts.

## Fixed load and time bounds

Start the following observers together after the lab connectivity check.
Confirm both route monitors are live and allow three more seconds of
warmup, then take the pre-fault snapshots. Reject missing or unhealthy
warmup. All matrix cells include the same traffic.

| Stream | Offered load | Success |
| --- | --- | --- |
| fping | 100 ms period, 90 ms timeout | ICMP reply |
| querygen GET | 20/s, fresh TCP and TLS, 3 s deadline | HTTP 200 and body read to EOF |
| querygen Report | 10/s, one shared gRPC channel, 3 s deadline | Accepted acknowledgement for matching batch ID and count |
| TCP echo | One socket, 8-byte sequence every 100 ms | Matching bytes on the original socket |
| PathWatch TCP probe | 2/s, new connection, 300 ms timeout | Probe connects to the echo port |

[build-load.sh](build-load.sh) assembles a temporary Go module with the
repository's querygen, TCP probe and CUSUM. It substitutes a per-call
[scheduler](load.go) for interval summaries and checks the GET body read
and Report acknowledgement. Absolute slots run independently of responses.
Check every sequence, due time and completion against the final slot.
Record launches delayed by a period or more. Drain outstanding RPCs and
GETs through their native deadlines. gRPC may reconnect internally. Only
the separate TCP echo stream tests survival of the same socket.

Use the common Linux monotonic clock in nanoseconds. Zero is immediately
before launching the first injection command in the router. Record the
end of the command sequence as well. The window includes both endpoints.
FRR logs alone use UTC wall time, anchored at injection. Use full precision
for comparisons, then report elapsed milliseconds.

## Reduction and decision rules

* On each side retain the first backup install, any withdrawals, primary
  restoration after withdrawal and final route. Apply [replay route
  semantics](replay.md). For a round trip, use the first instant both
  kernel routes are on backup simultaneously. Without this event leave
  the post-switch delta empty. Keep the absolute observations.
* For each primary peer record GR timers, stale samples, sampling gaps
  and the first sending side for a NOTIFICATION, including Hard Reset.
  Retain ties and absence of evidence. The one-second snapshots can miss
  short stale intervals. Missing bgpd during F3a is expected.
* For fping, GET and Report take the longest interval between successful
  replies, starting with the last warm reply. Include the unfinished tail
  through cutoff and mark it as a lower bound when it is longest.
* Count all GET and Report slots due in the window, including timeouts
  completing later. The failure interval runs from the first to last
  failed slot and can contain successes. Recovery is the earliest success
  completion inside the window on an attempt started after injection
  completes and scheduled after the last failed slot. Distinguish zero
  failures from no observed recovery. For post-switch delay also require
  the attempt to start at or after the joint backup event and subtract
  that event time. With no failures use the first such completion.
* TCP survival needs an echo of a sequence sent at or after the joint
  switch. Keep closure and missing proof distinct. Without a joint switch
  use injection completion as a reachability reference only. A buffered
  pre-switch echo cannot demonstrate survival.
* For F4 check both primary routes throughout, unchanged BGP connection
  and drop counts, established sessions and any configured BFD peers up
  in the final snapshots. Record exceptions separately. Run the original
  upper CUSUM with K=0.5, H=12 on probe errors, one update per completion.
  For failure indicator x use z=(x−p)/√(p(1−p)) with fixed reference
  p=0.05. Record the first alarm by cutoff relative to injection, or a
  timeout. This is a lab failure detector using the existing probe and
  algorithm. Production ingest uses five-minute latency windows and a
  learned baseline. These trials do not measure its alert delivery.

For each cell retain every repetition, failed capture and timeout. Report
counts over the five assigned trials and medians of observed times with
their sample counts. Never replace a timeout by a successful time or zero.
A failed capture provides no route verdict. Compare only matched trials
and report how many pairs are available. The short profiles answer only
the 30 s question. A longer GR timer can outlast that window.

For the 230 s question use **continuous home primary** as the endpoint
in the six baseline cells. Compare each one-way direction against F2
at fixed helper mode and compare helper modes at fixed direction. A
counterexample rules out necessity in these trials. If all five trials
show the endpoint in a cell and none in either matched single-factor
control, report a reproducible joint pattern for that direction. Require
complete controls for this statement. Report mixed counts directly.
If no cell reproduces it, say so. Separate the fping outage from the
route endpoint and check the stale and notification traces before offering
a mechanism. The original rule and negotiated GR state are unknown, so
these comparisons cannot prove a unique historical cause.
