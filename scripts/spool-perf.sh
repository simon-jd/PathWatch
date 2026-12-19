#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root. Rebuild both sides with the same workload.
before=fe265bc9e694dd0529765af7992c203d9e98d983
after=$(git rev-parse "${1:-HEAD}^{commit}")
out=${2:-spool-measurements}
mkdir "$out"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export GOMAXPROCS=6
run() {
  local rev=$1
  "$work/$rev/run" -test.v -test.run '^TestSpoolRecoveryWorkload$' | sed -n 's/^SPOOL //p'
}
for rev in "$before" "$after"; do
  source_dir="$work/$rev"
  mkdir "$source_dir"
  git archive "$rev" go.mod go.sum probe/internal/result probe/internal/spool | tar -xf - -C "$source_dir"
  cp probe/internal/spool/recovery_perf_test.go "$source_dir/probe/internal/spool"
  (cd "$source_dir"; go test -c -trimpath -o run ./probe/internal/spool)
  SPOOL_BENCH_REV="$rev" SPOOL_BENCH_PROFILE="$out/$rev.cpu" run "$rev" >>"$out/profiles.jsonl"
  go tool pprof -top -cum -nodecount=40 "$source_dir/run" "$out/$rev.cpu" > "$out/$rev.cpu.txt"
  go tool pprof -top -alloc_space -nodecount=40 "$source_dir/run" "$out/$rev.cpu.alloc" > "$out/$rev.alloc.txt"
done
for pair in {1..6}; do
  revisions=("$before" "$after")
  if ((pair % 2 == 0)); then revisions=("$after" "$before"); fi
  for rev in "${revisions[@]}";do
    SPOOL_BENCH_REV="$rev" run "$rev" >>"$out/runs.jsonl"
  done
done
python3 - "$out/runs.jsonl" <<'PY'
import json,sys,statistics
runs=list(map(json.loads,open(sys.argv[1])))
assert len(runs)==12 and len({r['data_sha256'] for r in runs})==1
for rev in dict.fromkeys(r['sha'] for r in runs):
    side=[r for r in runs if r['sha']==rev]
    assert len(side)==6 and all(r['batches']==1024 and r['results_per_batch']==128 and not r['profile'] for r in side)
    print(rev, 'median results/s', statistics.median(r["results_per_second"] for r in side))
PY
