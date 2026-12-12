# One-way replay protocol

## What the archived timeout establishes

[run-ppi84rri](../raw/task-03-azure/cloud-failover/run-ppi84rri/run.json)
ended with `TimeoutError`. In its [baseline-1 directory](../raw/task-03-azure/cloud-failover/run-ppi84rri/baseline-1/)
both routers initially had two established peers, no BFD sessions and
a primary kernel route. Relative to `impair.json`, all 756 home route
samples from +0.108 to +230.096 s showed `pw-wg0`. Of 2,324 fping lines,
the first 21 were replies and the remaining 2,303 timed out, including
the tail after the 230 s deadline. The last reply was recorded at +0.069 s.
These are observations from the archive. Polling could miss a brief switch.

The run lacks the exact rule, live GR mode, negotiated timers and a
during-fault cloud route trace. The [later diagnostic](../raw/task-03-azure/one-way-active-diagnostic.json)
used home OUTPUT loss, 3/9 s timers and `Helper*`. Its snapshots show the
cloud hold timer expiring first. It motivates testing that direction and
mode. It cannot establish the cause of the earlier timeout.

## Local reconstruction and decision rule

Use FRR 8.4.4 with 60/180 s keepalive/hold, no BFD and default helper
on both sides. Verify the negotiated timers and helper mode on all four
neighbor views. Require two valid routes per side with preferences 200/100
and the primary installed. After the endpoint check, only the 100 ms
fping stream runs as client traffic during this replay. This preserves
the original probe workload. The matrix will measure GET, Report and
persistent TCP separately from this single replay.

Insert this rule inside `r-home`. The destination is the cloud router on
the primary bridge. Reverse traffic and the backup UDP port remain unfiltered.

```sh
iptables -w 5 -I OUTPUT 1 -d 10.212.0.3 -p udp --sport 27201 --dport 27201 -m comment --comment oppw-F1a -j DROP
```

* Start at `fault.json.start_ns`, immediately before launching iptables
  inside the router. Record its completion, exact arguments and the wall
  clock anchor for the FRR logs. All event deltas use the common Linux
  monotonic clock in nanoseconds. The cutoff is start + 230 s inclusive.
* On each router, observe `ip -4 -o monitor route` locally, stamping reads
  before Docker transfers the output. Require a test route deletion on
  each stream before injection. Record all events, including withdrawals.
  A switch is the first installation of the opposite LAN via the backup
  peer and `pw-wg1`, even if transient. A later installation stays outside
  the window. Cloud and home outcomes are independent.
* **Reproduced** means home stayed on `pw-wg0` throughout the window
  (`r-home=primary`). **Switched** means at least one home backup install.
  A withdrawal without any backup is a distinct timeout
  (`no_backup_with_route_loss`). Keep both timeout types in the results.
  `status=complete` means capture finished, irrespective of route outcome.
* Require a positive OUTPUT drop counter, at least ten healthy warmup
  samples, consecutive fping sequence numbers through the cutoff and
  observed loss. Count replies and timeouts at line receipt. Check the
  terminal kernel snapshot against the route stream when no later event
  intervened. Keep failed or interrupted captures separate from timeouts.
  The rule stays installed through both final snapshots and counter
  collection. Teardown removes the disposable namespaces.
* Inspect the two `*-frr.txt` logs for the first primary-peer
  `%NOTIFICATION: sent` or `%NOTIFICATION(Hard Reset): sent` after injection. Compare both routers' wall stamps,
  reporting ties or missing evidence explicitly. Review `*-bgp.jsonl` for
  the primary path's stale flag, GR timers and neighbor state. The roughly
  one-second samples can miss brief stale periods. Keep vtysh errors as
  observation gaps. A helper setting alone does not prove stale retention.

If home switches, compare peer age and last read, notification history,
stale flags and the traffic trace before starting the matrix. Local links
use separate bridges, fresh WireGuard sessions, different port numbers and
a [rebuilt daemon](environment.md). The old tunnels shared an underlay and
their recorded handshake epochs predated injection by about 101 s.
Original rule details, WAN timing and daemon state cannot be recovered
from the archive. Avoid attributing any difference to a single factor
without the matched trials.

## Commands

Use the build and CPU settings in [README.md](README.md). Set `OUT` to a
scratch directory. Each command requires a new output subdirectory.

```bash
python3 -m unittest test_replay
python3 replay.py smoke --out "${OUT:?}/short-baseline"
python3 replay.py smoke --profile tuned --out "${OUT:?}/short-tuned"
```

The 4 s baseline smoke checks that the OUTPUT rule drops traffic while
both primary routes remain installed. The 24 s tuned smoke exercises the
switch path on both routers. Both functional checks passed locally on
2026-12-12 with development CPUs 24–31. Neither contributes trial results.

For the separate full replay, run the following inside a reserved
measurement window supplying `OP_MEASURE_CPUS`.

```bash
python3 replay.py replay --out "${OUT:?}/one-way-baseline"
```

## Result on 2026-12-12

**Reproduced on home.** The [kernel trace on home](replay-01/r-home-route.jsonl)
contains only the monitor checks and shutdown marker. The remote LAN stayed
on `pw-wg0`. [Cloud](replay-01/r-cloud-route.jsonl) installed backup at
+173.631 s. No simultaneous switch occurred. All 2,299 in-window
[fping observations](replay-01/client-fping.jsonl) were timeouts. The
last reply preceded injection by 6.326 ms, so the unfinished gap was at
least 230.006 s. The [OUTPUT counter](replay-01/iptables.txt) recorded
1,749 dropped packets. It counts outer UDP packets, not ping attempts.

| Time from injection | Primary session evidence |
| --- | --- |
| Before injection | [Both peers](replay-01/before.json) showed 8 s uptime, a 6 s last-read age, 60/180 s timers, `Helper*` and a 360 s stale-path timer. |
| +51.087 to +52.083 s | Successive [home samples](replay-01/r-home-bgp.jsonl) show received keepalives increasing from 1 to 2 and last-read age falling from 57 s to 0. The [cloud count](replay-01/r-cloud-bgp.jsonl) stayed at 1. These are sample completion times. |
| +173.561 s | [Cloud logged](replay-01/r-cloud-frr.txt) a Hold Timer Expired NOTIFICATION send. [Home](replay-01/r-home-frr.txt) logged no send. |
| +230 s | The [terminal snapshot](replay-01/after.json) shows home still Established with last-read age 178 s and zero NOTIFICATIONs received. Cloud was in Connect. |

Home had a valid primary path and an Established primary session in all
230 in-window BGP samples. Neither side showed a stale primary path in
its 230 samples. The reverse keepalive refreshed home's hold timer,
leaving its last read younger than 180 s at the deadline. The cloud send
does not establish delivery. This explains why home could still prefer
the primary without any observed GR stale retention. The trace ends too
early to assign an eventual home switch time. This single observation
cannot establish whether helper mode was necessary or how the archived
failure unfolded.

[Run summary](replay-01-summary.json) · [Inputs and traces](replay-01/) ·
[Environment](environment.md#timed-replay-2026-12-12-utc).
The copy removes a trailing space from one FRR line and omits the empty
observer error file. Recompute the summary here with
`python3 summarize.py replay replay-01`.
