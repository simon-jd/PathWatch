#!/usr/bin/env bash
# Assemble a lab-only querygen in a temporary copy of the module. Keep the
# deployment binary unchanged. Use the original TCP probe and CUSUM sources.
set -euo pipefail
root=$(cd ../../.. && pwd)
mkdir -p "${LAB_BIN:?set LAB_BIN}"
tmp=$(mktemp -d "$LAB_BIN/trace.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
cp "$root"/go.{mod,sum} "$tmp"
mkdir -p "$tmp"/{probe/trial,anomaly}
ln -s "$root/probe/internal" "$tmp/probe/internal"
ln -s "$root/proto" "$tmp/proto"
cp "$root/ingest/internal/anomaly/cusum.go" "$tmp/anomaly/"
sed '/^\/\/go:build ignore/d' load.go > "$tmp/probe/trial/load.go"
python3 - "$root/deploy/cmd/querygen/main.go" "$tmp/probe/trial/main.go" <<'PY'
import sys
from pathlib import Path

s = Path(sys.argv[1]).read_text()
for old, new in [
    ("run(ctx, cfg, os.Stdout)", "trace(ctx, cfg)"),
    ("_, _ = io.Copy(io.Discard, resp.Body)", "_, readErr := io.Copy(io.Discard, resp.Body)"),
    ("resp.Body.Close()", 'resp.Body.Close()\n if readErr != nil { return "body_error" }'),
    ("if _, err := cfg.reports.Report(ctx, req);", "if ack, err := cfg.reports.Report(ctx, req);"),
    ('}\n\treturn "OK"', '''} else if ack.GetBatchId() != req.BatchId ||
        ack.GetStatus() != pb.AckStatus_ACK_STATUS_ACCEPTED || ack.GetCommittedResultCount() != 1 {
        return "bad_ack"
    }
    return "OK"'''),
]:
    if s.count(old) != 1:
        raise SystemExit("querygen source changed, check the lab adaptation")
    s = s.replace(old, new)
Path(sys.argv[2]).write_text(s)
PY
(cd "$tmp" && CGO_ENABLED=0 go build -p 4 -trimpath -o "$LAB_BIN/load" ./probe/trial)
