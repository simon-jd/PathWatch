# Probe spool under an ingest outage

Retiring only the batches removed by a durable manifest cut allocations by **61.8%** and allocated bytes by **31.1%** over a 131,072-result outage replay. All six pairs reduced allocation volume. Timing varied substantially across trials.

## Workload

The repository's [outage drill](docs/evidence/README.md#ingest-outage-and-backfill-one-machine) replayed 11 batches. The probe code and recovery tests showed that a much deeper backlog could trigger repeated directory scans. Git history also contains BGP and proxy measurements, which this storage experiment does not address. The issue query returned no records.

| Arm | Source |
| --- | --- |
| A, original | `fe265bc9e694dd0529765af7992c203d9e98d983` |
| B, retire removed entries | `52e76d064c9d009d2bb0f4e2b8987a7c6f00857b` |
| Shared replay workload | `c53cc419649c7cce0cdd36dabacb622d781983e2` |
| Adversarial trace and summary | `daa7022c6e0e3bb00bf2c9bc7f147ebb777af081` |

One probe owns a local 64 MiB spool. It appends 1,024 batches of 128 results, closes, reopens with full validation, then drains every batch with a durable ACK. The deterministic corpus covers DNS, TCP, TLS and HTTP/1.1, one logical minute per batch and a timeout every 31st row. Production random IDs are checked for stability across restart. The measured backlog contains 32,382,147 committed bytes and zero drops. Every run compares all 131,072 ordered results, computes their digest and confirms the spool is still empty after another reopen.

Each fresh process warms eight append/read/ACK cycles, forces GC, measures the workload and cools down with eight cycles after validation. Reported throughput divides rows by the sum of append, Open and Next + ACK durations. It excludes fixture generation, Close, post-drain comparisons and network calls. The drain rate counts Next + ACK only. Profiling and timed passes are separate.

The host was an Apple M3 Pro with six performance and six efficiency cores and 36 GB RAM. It ran macOS 27.0.1 (26A434) on local APFS with Go 1.27.3 arm64, `go test -c -trimpath` and GOMAXPROCS=6. A host lock serialized participating benchmarks. Other builds and tests shared the machine.

## Six paired runs

All [12 observations](docs/evidence/spool-perf/mac/runs.jsonl) enter the medians, including a noisy first pair that overlapped other testing and took 29.37 s for A and 45.50 s for B. Trial order alternated AB and BA three times. Percentiles use nearest rank over 1,024 transactions per phase, so P99.9 is the second slowest observation. CV is sample standard deviation divided by the mean. Allocations include recovery and exclude setup.

| Arm | Append P50 / P95 / P99 / P99.9, ms | Next + ACK P50 / P95 / P99 / P99.9, ms | Results/s | CV | Drain results/s | Allocated MiB | Allocations |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| A | 13.004 / 16.618 / 18.712 / 21.452 | 10.082 / 13.054 / 15.538 / 19.630 | 5,377 | 8.02% | 12,515 | 813.1 | 5,307,376 |
| B | 12.366 / 15.600 / 17.091 / 21.556 | 9.908 / 12.072 / 13.713 / 19.490 | 5,666 | 23.20% | 13,111 | 560.6 | 2,025,214 |

Both allocation metrics fell in six of six pairs, giving a two-sided exact sign-test p = 0.03125 for each under independent equiprobable signs. GC cycles fell from 13 to 9. Median reopen time changed from 273 to 269 ms. Median combined rate rose 5.4% and drain rate rose 4.8%, each improving in five pairs (p = 0.21875). Append p99 fell 8.7% while append p99.9 rose 0.5%. Next + ACK p99 fell in only three pairs. The timing differences remain uncertain.

## Cause and trade-offs

The [original CPU profile](docs/evidence/spool-perf/mac/pprof.txt) put 82.28% of sampled CPU in the syscall leaf. Directory cleanup after commits accounted for 30.17% of cumulative CPU and 28.11% of sampled allocation bytes. These CPU views overlap. The allocation profile includes fixture setup. [Both profiled runs](docs/evidence/spool-perf/mac/profiles.jsonl) are independent of the table.

An exclusive writer already knows which entries the manifest retired. The old implementation built a live-name map and scanned the directory after every commit. Across fill and drain that scanned roughly a million live names. The new code unlinks only the displaced prefix after the manifest commits and syncs the directory after removal. It retains the full scan on every Open and after failed writes. An ambiguous commit or cleanup failure blocks further writes until the caller reopens the spool. Stray files added outside the single-owner protocol may persist until recovery.

The new CPU profile still attributes 64.07% of samples to atomic writes and 75.93% to the syscall leaf. The manifest still costs O(queue depth) bytes to rewrite. The current durability protocol performs two synced atomic replacements on append, then one replacement and one synced removal on ACK. Saving CPU alone leaves those storage waits in place.

## Correctness and reproduction

- The [128-step trace](docs/evidence/spool-perf/mac/trace.txt) compared ordered state and results across both versions under eviction, oversized candidates, delayed and duplicate ACKs and restarts. Tests cover multi-entry eviction, failed cleanup, failed manifest writes, corruption, concurrent append/ACK and crash recovery.
- The offline suites and checks passed on Linux, as did the probe race tests. During ClickHouse testing, the old fixture stalled even though `/ping` succeeded. SQL had no deadline and the fixture still capped workers at 128. The deployed module already used 512. A parity regression failed on that mismatch. [Test-only changes](https://github.com/simon-jd/PathWatch/commit/4f5096f70565ec31293df96b304659564dc23a65) align the bounded pools, add a 30 s SQL deadline and keep the existing two-CPU, 2 GiB container limits.
- Two stale alert cases also failed. One signal fell below the current default threshold. The other expected two alarms from one sustained shift. The revised inputs cross H=12 and exercise two distinct episodes with a recovery window. The production detector and alert count assertions are unchanged. The [33 passing server tests](docs/evidence/spool-perf/checks.txt) on ClickHouse 26.3.32.14 cover response loss, SIGKILL and restart recovery. The crash worker runs as a child process. The optional recorded lab replay requires a separate capture. The storage timings use no ClickHouse service.

Use a full checkout, Git, tar, Python 3 and Go 1.27.3. The first command reproduces the comparison and profiles in a new directory. The repository test targets require the [development tools](README.md) and Docker for ClickHouse.

~~~bash
bash scripts/spool-perf.sh 52e76d064c9d009d2bb0f4e2b8987a7c6f00857b spool-results
python3 scripts/summarize-spool.py docs/evidence/spool-perf/mac/runs.jsonl
go test -race -count=1 ./probe/...
PATHWATCH_TEST_DOCKER=1 make test check
~~~

## Supplemental Linux runs under disk contention

The same two revisions and full workload also ran on Ubuntu 26.04.1, kernel 7.0.0-48-generic, Go 1.27.3 amd64 and an Intel Core i9-13900K. The host had 24 cores, 32 logical CPUs, 123 GiB of RAM visible to Linux and a Samsung SSD 980 PRO 2 TB ext4 volume. CPU affinity was 4–7 and 16–17 with GOMAXPROCS=6.

Host monitoring reported 100 °C at the critical threshold during the fourth pair. The active B run finished and further measurements stopped. The [seven completed trials](docs/evidence/spool-perf/linux/runs.jsonl) are below. Only the first three complete pairs enter the comparison. The final unmatched trial is retained. These runs are separate from the six macOS pairs.

| Pair | Arm | Append P50 / P95 / P99 / P99.9, ms | Next + ACK P50 / P95 / P99 / P99.9, ms | Results/s | Allocated MiB | Allocations |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 1 | A | 54.12 / 83.57 / 114.72 / 347.78 | 31.11 / 47.26 / 55.17 / 91.93 | 1,378 | 805.3 | 5,285,002 |
| 1 | B | 42.22 / 71.43 / 127.55 / 289.64 | 32.30 / 57.33 / 85.13 / 134.47 | 1,503 | 566.0 | 2,025,534 |
| 2 | B | 56.56 / 85.79 / 171.61 / 299.01 | 30.88 / 51.16 / 118.91 / 203.27 | 1,327 | 564.0 | 2,025,329 |
| 2 | A | 43.42 / 72.86 / 132.07 / 233.47 | 32.89 / 56.39 / 70.87 / 183.55 | 1,498 | 802.9 | 5,285,017 |
| 3 | A | 44.05 / 91.79 / 106.88 / 191.16 | 37.22 / 62.40 / 81.49 / 141.64 | 1,372 | 804.3 | 5,285,224 |
| 3 | B | 44.13 / 79.27 / 110.36 / 159.98 | 53.85 / 70.63 / 117.74 / 171.37 | 1,256 | 565.2 | 2,025,361 |
| Unpaired | B | 47.66 / 80.45 / 91.85 / 106.98 | 30.74 / 58.58 / 66.57 / 109.30 | 1,416 | 564.4 | 2,025,323 |

All three pairs reduced heap traffic. Median allocations fell 61.7% and allocated bytes fell 29.7%. Median throughput **fell 3.7%** from 1,378 to 1,327 results/s with CVs of 5.0% and 9.3%. Median Next + ACK p99 increased from 70.9 to 117.7 ms. The [two profile passes](docs/evidence/spool-perf/linux/profiles.jsonl) lasted 100.3 and 103.5 s with [CPU samples](docs/evidence/spool-perf/linux/pprof.txt) covering only 4.64 and 5.29 CPU seconds. The [logical traces](docs/evidence/spool-perf/linux/trace.txt) and all replay digests matched the original measurements.

Background jobs shared the host. The [one-minute load average](docs/evidence/spool-perf/linux/load.csv) ranged from 16.95 to 44.81. [System-wide disk samples](docs/evidence/spool-perf/linux/io.csv) recorded mean flush waits of 2.95–5.77 ms per ten-second interval. These counters include unrelated work. [Finish markers](docs/evidence/spool-perf/linux/observations.csv) align each trial with the two elapsed-time clocks using output timestamps. The noisy Linux results reinforce the allocation finding and limit confidence in any general latency gain.

To repeat the full protocol on a suitable Linux host, run from a checkout on ext4 with the same CPU IDs available. The script includes all six pairs. The early stop was specific to the observed host condition.

~~~bash
mkdir .bench-tmp
TMPDIR="$PWD/.bench-tmp" taskset -c 4-7,16,17 bash scripts/spool-perf.sh 52e76d064c9d009d2bb0f4e2b8987a7c6f00857b linux-results
~~~

## Two independent Linux replications

After the thermal stop, two fresh GitHub-hosted runners each completed all six alternating pairs and the probe race suite. Both used the original A and B revisions, eight warmup and cooldown cycles, Go 1.27.3 with GOMAXPROCS=6, four virtual CPUs, Ubuntu 24.04.5, kernel 7.0.0-1020-azure and ext4 on the MSFT NVMe virtual device. Each runner measured both arms on the same disk. Neither result is combined with the interrupted series.

- [Run 1](https://github.com/simon-jd/PathWatch/actions/runs/50549414634) used AMD EPYC 9V45. [Machine record, raw measurements and profiles](docs/evidence/spool-perf/hosted/50549414634/)
- [Run 2](https://github.com/simon-jd/PathWatch/actions/runs/50549680976) used Intel Xeon Platinum 8573C. [Machine record, raw measurements and profiles](docs/evidence/spool-perf/hosted/50549680976/)

| Run | Arm | Append P50 / P95 / P99 / P99.9, ms | Next + ACK P50 / P95 / P99 / P99.9, ms | Results/s | CV | Allocated MiB | Allocations |
|---|---|---|---|---:|---:|---:|---:|
| 1 | A | 1.483 / 1.996 / 16.440 / 21.861 | 1.431 / 1.894 / 15.446 / 21.717 | 34,343 | 9.1% | 798.4 | 5,284,648 |
| 1 | B | 1.188 / 1.513 / 13.047 / 25.723 | 1.096 / 1.369 / 10.249 / 28.202 | 39,961 | 11.8% | 560.0 | 2,025,124 |
| 2 | A | 2.094 / 2.819 / 14.474 / 21.454 | 2.081 / 2.726 / 10.751 / 20.867 | 25,217 | 2.9% | 801.3 | 5,284,842 |
| 2 | B | 1.700 / 2.112 / 6.695 / 20.543 | 1.608 / 2.035 / 8.882 / 19.000 | 31,265 | 3.3% | 560.8 | 2,025,182 |

Median throughput rose 16.4% and 24.0%, improving in six of six pairs on each runner (two-sided sign p = 0.03125 per runner under independent pairs). Next + ACK p99 improved in five of six pairs per runner. P99.9 changed direction across machines, increasing 29.9% on run 1 and decreasing 9.0% on run 2. The tail remains sensitive to storage stalls. Reopen time rose 1.5% and 0.6%.

In the separate original profiles, append and drain together accounted for 95.4% and 93.7% of measured time. Cleanup covered 33.16% and 29.17% of sampled CPU respectively. Removing per-commit directory scans cut allocations 61.7% on each runner while preserving file and directory barriers. The full result digest and the adversarial recovery trace matched the original macOS reference. The virtual disk benchmarks measure calls through the guest filesystem. They cannot establish physical power-loss behavior or predict a busy host's response times.

Run the full comparison and race tests with `gh workflow run spool-replay.yml --ref main` from a checkout with Actions access. The workflow archives system metadata, result digests, timings and profiles as the `spool-replay` artifact. To review both archived series offline, run the following from the repository root.

~~~bash
for run in 50549414634 50549680976; do
  python3 scripts/summarize-spool.py "docs/evidence/spool-perf/hosted/$run/runs.jsonl"
done
~~~
