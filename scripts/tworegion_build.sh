#!/usr/bin/env bash
# Build the two-region lab binaries in official Docker images (no host toolchain needed):
#   edge-proxy  Rust release, x86_64-unknown-linux-gnu (rust:1.99.1-slim-bookworm, glibc 2.36)
#   echo        bench/echo.go, static linux/amd64 (golang image)
# Both run on VM-B (francecentral, x86_64). VM-A (westus, Arm64) needs no compiled PathWatch
# binary: it runs h2load from Ubuntu's nghttp2-client and the Python prober/agent.
# Containers are named acr-pw-build-*, limited to 2 CPUs and niced: other measurements share
# this host. Offline + locked: crates come from the checkout's own cargo cache (.cache/cargo).
#
#   scripts/tworegion_build.sh fmt     cargo fmt --check (proxy workspace)
#   scripts/tworegion_build.sh test    unit test of the TCP_NODELAY switch (debug build)
#   scripts/tworegion_build.sh build   release proxy + echo into build/tworegion/bin
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
RUST_IMAGE=${RUST_IMAGE:-rust:1.99.1-slim-bookworm}
GO_IMAGE=${GO_IMAGE:-golang:1.26.8-bookworm}
OUT="$ROOT/build/tworegion/bin"
TARGET="$ROOT/build/tworegion/cargo-target"
LOG="$ROOT/build/tworegion/build-$(date -u +%Y%m%dT%H%M%SZ).log"
mkdir -p "$OUT" "$TARGET" "$ROOT/.cache/cargo"
UIDGID="$(id -u):$(id -g)"

rust() {  # rust <name> <command...>
  local name=$1; shift
  docker run --rm --name "acr-pw-build-$name" --cpus 2 --user "$UIDGID" \
    -e HOME=/tmp -e CARGO_HOME=/cargo -e CARGO_TARGET_DIR=/target -e CARGO_BUILD_JOBS=2 \
    -v "$ROOT/proxy:/src/proxy:ro" -v "$ROOT/.cache/cargo:/cargo" -v "$TARGET:/target" \
    -w /src/proxy "$RUST_IMAGE" nice -n 19 "$@"
}

case "${1:-build}" in
  fmt)
    docker run --rm --name acr-pw-build-fmt --user "$UIDGID" -e HOME=/tmp \
      -v "$ROOT/proxy:/src/proxy:ro" -w /src/proxy "$RUST_IMAGE" \
      sh -c 'rustup component add rustfmt >/dev/null 2>&1 || true; cargo fmt --all --check' ;;
  test)
    rust test cargo test --offline --locked -p edge-proxy --lib downstream_nodelay 2>&1 | tee -a "$LOG" | tail -15 ;;
  build)
    rust release cargo build --offline --locked --release -p edge-proxy >>"$LOG" 2>&1
    install -m 0755 "$TARGET/release/edge-proxy" "$OUT/edge-proxy"
    docker run --rm --name acr-pw-build-echo --cpus 2 --user "$UIDGID" \
      -e HOME=/tmp -e GOCACHE=/tmp/gocache -e GOPATH=/tmp/gopath -e CGO_ENABLED=0 -e GOOS=linux -e GOARCH=amd64 \
      -v "$ROOT/bench/echo.go:/src/echo.go:ro" -v "$OUT:/out" -w /tmp "$GO_IMAGE" \
      nice -n 19 go build -trimpath -o /out/echo /src/echo.go >>"$LOG" 2>&1
    rustc_v=$(docker run --rm --name acr-pw-build-ver "$RUST_IMAGE" rustc --version)
    go_v=$(docker run --rm --name acr-pw-build-ver "$GO_IMAGE" go version)
    dirty=true
    [ -z "$(git -C "$ROOT" status --porcelain -- proxy bench/echo.go)" ] && dirty=false
    cat > "$OUT/build-info.json" <<EOF
{
  "git_sha": "$(git -C "$ROOT" rev-parse HEAD)",
  "git_dirty_proxy_or_echo": $dirty,
  "rust_image": "$RUST_IMAGE",
  "rustc": "$rustc_v",
  "go_image": "$GO_IMAGE",
  "go": "$go_v",
  "edge_proxy_sha256": "$(sha256sum "$OUT/edge-proxy" | cut -d' ' -f1)",
  "echo_sha256": "$(sha256sum "$OUT/echo" | cut -d' ' -f1)",
  "edge_proxy_arch": "$(file -b "$OUT/edge-proxy" | cut -d, -f2 | sed 's/^ //')",
  "built_utc": "$(date -u +%FT%TZ)"
}
EOF
    cat "$OUT/build-info.json" ;;
  *) echo "usage: $0 fmt|test|build" >&2; exit 2 ;;
esac
