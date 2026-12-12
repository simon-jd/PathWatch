#!/usr/bin/env bash
# One h2load run on site a for bench/tworegion_nodelay.py, with the flags of bench/run.py
# load_command("h2", ...): -t4 -c100 -m16 -D<s> --rps=<rate/100> --connect-to,
# --connection-active-timeout=<s+10> --connection-inactivity-timeout=10. Measurement runs log
# every request to a FIFO read by bench/collect.py (same histogram as the loopback matrix).
#   tworegion_load.sh <dir> <target-ip> <rate> <duration-s> warmup|measure
set -euo pipefail
dir=$1 target=$2 rate=$3 duration=$4 kind=$5
mkdir -p "$dir"
cmd=(h2load -t4 -c100 -m16 "-D$duration" "--rps=$(python3 -c "print($rate / 100)")")
# Ubuntu's h2load may predate --connect-to; /etc/hosts maps the SNI name to site b either way.
if h2load --help 2>&1 | grep -q -- '--connect-to'; then cmd+=("--connect-to=$target:18443"); fi
cmd+=("--connection-active-timeout=$((duration + 10))" "--connection-inactivity-timeout=10")
if [ "$kind" = warmup ]; then
  printf '%s\n' "${cmd[*]} https://bench.pathwatch.test:18443/" > "$dir/warmup-command.txt"
  exec "${cmd[@]}" https://bench.pathwatch.test:18443/ > "$dir/warmup.txt" 2>&1
fi
fifo="$dir/requests.fifo"
rm -f "$fifo"
mkfifo -m 600 "$fifo"
python3 /opt/pathwatch/bench/collect.py "$fifo" "$dir/h2" > "$dir/collector.txt" 2>&1 &
collector=$!
cmd+=("--log-file=$fifo" https://bench.pathwatch.test:18443/)
printf '%s\n' "${cmd[*]}" > "$dir/command.txt"
rc=0
"${cmd[@]}" > "$dir/load.txt" 2>&1 || rc=$?
wait "$collector" || { echo "collector failed" >&2; rc=97; }
rm -f "$fifo"
echo "$rc" > "$dir/returncode"
exit "$rc"
