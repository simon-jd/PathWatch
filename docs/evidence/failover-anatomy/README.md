# Local failover lab

See [findings and limits](findings.md) for the 230 s replay, route
changes, application recovery and detection of forwarding failures.
The [route table](tables.md#route-changes), [matched controls](tables.md#matched-baseline-comparisons)
and [traffic table](tables.md#application-impact-and-f4-detection) cover
the full matrix.

Run one lab at a time. It creates four containers and four internal Docker
bridges. Nothing is published on the host. It uses no deployed addresses,
cloud credentials, remote configuration or host network namespace.

```text
                       primary   10.212.0.0/29   pw-wg0
                      +--------------------------------+
client --- home --- r-home                          r-cloud --- cloud --- server
                      +--------------------------------+
                       backup    10.212.1.0/29   pw-wg1
```

The two LANs are `10.212.2.0/29` and `10.212.3.0/29`. Each router is .2
on its LAN, each endpoint .3. The endpoints have a route to the opposite
LAN via the adjacent router. The only path between LANs uses the eBGP
routes installed by zebra. Home (AS 64512) and cloud (AS 65010) peer on
`10.212.4.0/30` and `10.212.4.4/30` inside kernel WireGuard. Each router
advertises only its own LAN and accepts only the other LAN, with local
preferences 200 on the primary and 100 on the backup. WireGuard uses UDP
27201 and 27202 on separate bridges. Each device gets a new private key
inside its own container.

## Build

Start in this directory on Linux/amd64 with Docker, Bash, Python 3 and the
Go toolchain specified by the repository. Follow [environment.md](environment.md)
to build `oppw-frr:8.4.4` first. Set `LAB_CPUS` to the CPU set reserved for
the build and `LAB_BIN` to an absolute scratch directory for the two lab
executables. The router builds use the distribution runtime libraries and
the corresponding FRR source with a smaller capability request.

```bash
set -euo pipefail
mkdir -p "${LAB_BIN:?set LAB_BIN}"
export LAB_BIN LAB_CPUS
for v in 10 8; do
    tar cf - "Dockerfile.router$v" build-daemons.sh |
        DOCKER_BUILDKIT=0 docker build --cpuset-cpus "${LAB_CPUS:?set LAB_CPUS}" \
            --cpu-shares 128 --force-rm -f "Dockerfile.router$v" -t "oppw-router:$v" -
done
CGO_ENABLED=0 go build -p 4 -trimpath -o "$LAB_BIN/echo" echo.go
CGO_ENABLED=0 go build -p 4 -trimpath -o "$LAB_BIN/querygen" ../../../deploy/cmd/querygen
```

## Functional smoke

```bash
python3 lab.py smoke --version 10.7.1 --profile bfd --helper off
python3 lab.py smoke --version 8.4.4 --profile tuned --helper on
```

`smoke` starts, checks and tears down the lab. For inspection, substitute
`up` to leave a healthy lab running. Use `check` with the same profile to
probe it again and `down` for cleanup. Startup refuses to reuse an existing
lab. Cleanup uses IDs selected by both Docker labels (`project=oppw`,
`lab=failover-anatomy`) and an exact list of `oppw-anatomy-` names. It
removes containers before networks, leaving images and host files intact.

`baseline` uses BGP 60/180 s, `tuned` uses 3/9 s and `bfd` pairs 60/180 s
with a BFD profile of 300 ms transmit/receive and multiplier 3. Helper
`on` leaves FRR's default intact. Helper `off` sets
`bgp graceful-restart-disable` on both routers. CPU selection uses
`OP_MEASURE_CPUS`, then `OP_DEV_CPUS_NOW`, then `LAB_CPUS`.

The startup check waits for both peers and both paths on each router,
checks preferences and the primary kernel routes, and requires both BFD
peers up on each side for the BFD profile. It pings both tunnel peers
and probes the server from the client. The server echoes bytes on TCP
27211. On 27210 it serves HTTPS GET and gRPC Report for the repository's
querygen using a fresh in-memory TLS key and a pinned public certificate.
Report returns a synthetic acknowledgement with the batch ID and count.
This tests transport reachability only. It does not perform durable ingest.
The short querygen run is a connectivity check and supplies no trial data.

## One-way replay

[Replay protocol and decision rule](replay.md) documents the archived
timeout, local fault, observation window and functional checks. The replay
uses a fresh lab and is separate from the repeated application-load trials.

## Matrix

The [trial protocol](matrix.md) defines the workloads, pair order, endpoints
and interpretation of every timeout. Run the separate replay first. Build
the additional lab client from this directory with the same absolute
`LAB_BIN` as above.

```bash
bash build-load.sh
python3 -m unittest test_matrix
python3 matrix.py list
python3 spelling.py --out "${OUT:?}/spelling"
python3 matrix.py smoke F4 --helper on --out "${OUT:?}/short-f4"
```

For a full unit, use a fresh directory and an exclusive measurement window
that supplies `OP_MEASURE_CPUS` to the collector and all four containers.
For example, inside that window:

```bash
python3 matrix.py unit tuned-F1a-a --out "${OUT:?}/tuned-F1a-a"
```

The first column of `matrix.py list` gives the unit names in order. Each
unit has its own `order.json` and numbered trial directories. Keep raw
directories outside the checkout. A trial's `run.json` contains its inputs,
kernel, CPUs, capture status and reduced observations. Recompute a complete
trial from its traces in this directory with:

```bash
python3 -c 'import json, sys, pathlib, results; print(json.dumps(results.analyze(pathlib.Path(sys.argv[1])), indent=2))' "${OUT:?}/tuned-F1a-a/01"
```

## Rebuild the tables

To reproduce the tables from the [270 recorded trials](trials.jsonl), run
`python3 summarize.py tables trials.jsonl` here with Python 3.10 or newer.
The [window log](windows.csv) groups the records by unit. The separate
ping-only replay and functional checks are excluded.

For a new experiment, keep only accepted measurement windows under
`OUT`, one subdirectory per unit name. Store interrupted and overlapping
attempts separately. Include failed captures in their assigned slots.
After the replay, and again when all units are available, run the
corresponding offline steps here.

```bash
python3 summarize.py replay "${OUT:?}/one-way-baseline" > "$OUT/replay.json"
python3 summarize.py collect "$OUT" > "$OUT/trials.jsonl"
python3 summarize.py tables "$OUT/trials.jsonl" > "$OUT/tables.md"
```

`collect` checks each assignment against the schedule, recomputes complete
trials from the raw streams and retains the error class for failed captures.
`tables` works from the reduced records alone. Each row describes five
assignments. OK means capture complete. Pairs counts complete helper on/off
pairs for the same fault, repetition, profile and version. Baseline controls
also match repetitions across faults. Times are medians in milliseconds
with the number observed in parentheses. A dash means no observation or
an inapplicable field. No missing delay contributes a zero.

* **Routes.** S/P/L counts trials with a switch, continuous primary, or
  route loss without a switch. Stale counts trials with a sampled stale
  primary path. Both is the first simultaneous backup state. H/C/T/– counts
  first NOTIFICATION sends by home, cloud, both tied, or neither observed.
* **Traffic.** Failed/total sums calls. N/R/U counts trials with no failures,
  observed recovery, or failure without observed recovery. Recovery is
  relative to injection. Δ starts at simultaneous backup and requires a
  fresh attempt. Gaps report exact observations separately from lower
  bounds (≥). The per-trial records include first and last failed slots.
* **TCP and F4.** E/C/U counts echo, closure or unconfirmed status. Only
  TCP Δ demonstrates a fresh echo on the original socket after both routes
  switched. Without a joint switch, E uses fault application as its reference.
  Alarm and alarm timeout include only F4 trials with stable control checks.
  Subtract Stable F4 from OK for control exceptions in those cells.

## One-way deadline

The 230 s one-way runs had no joint switch. These details come from the
full traces behind the baseline rows. Each direction includes all five
helper pairs. The separate ping-only replay is excluded.

| Drop | Router staying on primary | Established with primary best / samples | Last-read age at final sample | GET successes by cutoff / after cutoff |
| --- | --- | ---: | --- | ---: |
| F1a, home → cloud | home | 2,292 / 2,292 | 178–179 s | 0 / 273 |
| F1b, cloud → home | cloud | 2,292 / 2,292 | 178–179 s | 0 / 272 |

For each run, take the primary neighbor in the router's BGP samples
entirely inside the fault window. Check `bgpState` and the path's
`bestpath.overall` for that peer. In every run, `messageStats.keepalivesRecv`
increased by one between the first and last samples. The first sample
showing the increase ended between +50.850 and +51.197 s. Read
`bgpTimerLastRead` in milliseconds from the last sample. For GETs in
`client-load.jsonl`, select slots due inside the window with code `200`
and split by whether `end_ns` exceeded `fault.json`'s `cutoff_ns`.

## F4 detection

The [F4 rules](faults.py) blocked forwarding between client and server on
the primary tunnel. Router traffic bypassed those rules. In all 40 trials
both kernel routes stayed on primary. At the final check, all BGP peers
were Established with unchanged connection and drop counters, and all
configured BFD peers were up. There were **zero control exceptions and
zero alarm timeouts** by 30 s.

| Profile | Alarms / stable trials | First failed probe due (s) | First alarm (s) | Alarm range (s) | From first failed slot to alarm (s) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 3/9 s | 20/20 | 0.114 | 1.915 | 1.813–2.289 | 1.801 |
| BFD 300 ms × 3 | 20/20 | 0.349 | 2.149 | 1.819–2.245 | 1.801 |
| Combined | 40/40 | 0.231 | 2.032 | 1.813–2.289 | 1.801 |

Times are medians except for ranges. The clock starts just before the
first injection command. The last column subtracts the scheduled time
of the first failed probe in each trial before taking the median. That
slot occurred later in the BFD trials. Both profiles took the same
median time from that slot to the alarm, to the nearest millisecond.

[The client](load.go) called the [PathWatch TCP probe](../../../probe/internal/tcpprobe/tcp.go)
every 500 ms with a 300 ms deadline. All 2,400 probes due in the windows
timed out. With the [fixed 5% reference](matrix.md#reduction-and-decision-rules),
each failure adds about 3.859 to the [upper CUSUM](../../../ingest/internal/anomaly/cusum.go)
before clamping. Three failures give 11.577, below the threshold of 12.
The fourth crossed it in every trace. Three 500 ms intervals and the
last timeout account for about 1.8 s, plus the wait for the first slot.
This is a per-probe lab alarm. The production job evaluates latency
over five-minute windows.

One GET and one Report succeeded during injection in trial 03 of
`bfd-F4-b`. Both finished before the recorded end of injection.
The other 23,999 GETs and 11,999 Reports failed. Neither stream recovered.
To inspect a raw trial, compare `end_ns` in `client-load.jsonl` against
`applied_ns` in `fault.json`. For probes, count consecutive failures
through the first `alarm` and check the recorded `sum` at each completion.

Recompute the timing columns from [the trial records](trials.jsonl).
The [full table](tables.md#application-impact-and-f4-detection) separates
versions, helper modes and timeouts.

```bash
python3 - <<'PY'
import json
from statistics import median

with open("trials.jsonl") as source:
    trials = [r for r in map(json.loads, source) if r["fault"] == "F4"]
for profile in ("tuned", "bfd", "all"):
    group = [r for r in trials if profile in ("all", r["profile"])]
    complete = [r["result"] for r in group if r["status"] == "complete"]
    stable = [r["probe"] for r in complete if r["control_stable"]]
    alarms = [p for p in stable if p["alarm_ms"] is not None]
    print(profile, "assigned, complete, stable, alarms",
          len(group), len(complete), len(stable), len(alarms))
    if alarms:
        due = [p["first_failed_ms"] for p in alarms]
        times = [p["alarm_ms"] for p in alarms]
        delay = [t - d for t, d in zip(times, due)]
        fields = median(due), median(times), min(times), max(times), median(delay)
        print("seconds", *(f"{v / 1000:.3f}" for v in fields))
PY
```
