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
  cp probe/internal/spool/recovery_perf_test.go probe/internal/spool/retire_trace_test.go "$source_dir/probe/internal/spool"
  (cd "$source_dir"; go test -c -trimpath -o run ./probe/internal/spool)
  "$source_dir/run" -test.v -test.run '^TestSpoolTrace$' | tee "$out/$rev.trace.log" | sed -n 's/^TRACE //p' > "$out/$rev.trace"
  test -s "$out/$rev.trace"
  if [[ ${TRACE_ONLY:-0} == 1 ]]; then continue; fi
  SPOOL_BENCH_REV="$rev" SPOOL_BENCH_PROFILE="$out/$rev.cpu" run "$rev" >>"$out/profiles.jsonl"
  go tool pprof -top -cum -nodecount=40 "$source_dir/run" "$out/$rev.cpu" > "$out/$rev.cpu.txt"
  go tool pprof -top -alloc_space -nodecount=40 "$source_dir/run" "$out/$rev.cpu.alloc" > "$out/$rev.alloc.txt"
done
cmp "$out/$before.trace" "$out/$after.trace"
cat "$out/$after.trace"
if [[ ${TRACE_ONLY:-0} == 1 ]]; then exit 0; fi
for pair in {1..6}; do
  revisions=("$before" "$after")
  if ((pair % 2 == 0)); then revisions=("$after" "$before"); fi
  for rev in "${revisions[@]}";do
    SPOOL_BENCH_REV="$rev" run "$rev" >>"$out/runs.jsonl"
  done
done
python3 scripts/summarize-spool.py "$out/runs.jsonl"
