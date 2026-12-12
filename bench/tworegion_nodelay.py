#!/usr/bin/env python3
"""Cross-region TCP_NODELAY A/B for pathwatch-proxy (two-region lab, run from the operator host).

Replicates the 2026-10-27 loopback re-test (docs/evidence/proxy-bench.md, "H2 复测：下游
TCP_NODELAY"; bench/run.py `one`/`load_command`) across a real inter-region RTT:
  * generator: h2load -t4 -c100 -m16 --rps=rate/100, 15 s warm-up then 120 s measured, every
    request logged to a FIFO and binned by bench/collect.py (bench/analyze.py histogram)
  * proxy restarted for every cell, echo backend started once; same proxy config
    (bench/tworegion-proxy.toml = bench/pathwatch-proxy.toml with a NIC listener)
  * one variable: PATHWATCH_DOWNSTREAM_NODELAY=0 ("nagle", the pre-a7b255b behaviour) vs unset
    ("nodelay", production); TOKIO_WORKER_THREADS=2 as in run.py
  * modes interleaved: even rounds nodelay first, odd rounds nagle first; reported value is the
    median over rounds of each quantile, as in the original summary
Differences (recorded in the manifest): h2load on site a, proxy+echo on site b (~150 ms RTT
instead of loopback), Ubuntu's nghttp2-client instead of the pinned build, no CPU pinning, no
LD_PRELOAD observer (the duration check uses h2load's own "duration is over for thread #N" lines,
and the wall time is taken around the ssh call, so it includes ssh overhead), CPU from
/proc/<pid>/stat ticks only (no pidstat), CPU per request and achieved rps (completed requests /
h2load-reported elapsed time) reported as the median of the per-round values, default rates 1000
and 5000 (h2load caps at -c100 x -m16 = 1600 streams in flight; at ~150 ms RTT that is ~10k rps,
so 10k/20k cannot be offered).

Every planned (rate, mode, round) cell must be 'measured': generator exit 0, same proxy pid,
successes with latency quantiles, h2 counts reconciled with the collector, and warm-up and
measurement durations accepted by bench/analyze.py validate_duration. A group with a missing or
other cell is reported as incomplete and the command exits 1. `analyze` re-derives every cell's
status from its raw files, so it can be re-run offline. Before any cell, `run` compares the
sha256 of the files the VMs execute (REMOTE_INPUTS) with the local files and refuses on a
mismatch; the manifest records both and whether they were unchanged at the end.

  tworegion_nodelay.py run --outputs state.json --key KEY --known-hosts FILE --out DIR
  tworegion_nodelay.py analyze DIR            writes DIR/summary.json and DIR/summary.md
"""

import argparse
import hashlib
import json
import shlex
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
from analyze import duration_evidence, parse_h2_counts, validate_duration  # noqa: E402

MODES = {"nodelay": {}, "nagle": {"PATHWATCH_DOWNSTREAM_NODELAY": "0"}}
REMOTE_BENCH = "/opt/pathwatch/bench"
REMOTE_RAW = "/tmp/pw-nodelay"
# Files the VMs execute from their own copies (installed by pw-setup.sh, redeployed by
# pw-nodelay.sh): local path relative to the repo -> path on the VM, per site.
REMOTE_INPUTS = {
    "a": {"bench/tworegion_load.sh": f"{REMOTE_BENCH}/tworegion_load.sh",
          "bench/collect.py": f"{REMOTE_BENCH}/collect.py",
          "bench/analyze.py": f"{REMOTE_BENCH}/analyze.py",
          "lab/tworegion/vm_setup.sh": "/opt/pathwatch/lab/vm_setup.sh"},
    "b": {"bench/tworegion-proxy.toml": f"{REMOTE_BENCH}/tworegion-proxy.toml",
          "lab/tworegion/vm_setup.sh": "/opt/pathwatch/lab/vm_setup.sh"},
}
NSG_NOTE = ("Network security groups: besides SSH from the operator's /32, each site accepts inbound "
            "traffic only from the peer site's two public IPs (UDP 51820/51821, ICMP; TCP 18443 on site b "
            "from site a's path-1 address); everything else is denied.")


class Hosts:
    def __init__(self, outputs, key, known_hosts):
        self.key = key
        self.known_hosts = known_hosts
        o = {s: v.get("value", v) for s, v in ((s, outputs[f"site_{s}"]) for s in "ab")}
        self.addr = {s: o[s]["public_ips"][0] for s in "ab"}
        self.user = {s: o[s]["admin_username"] for s in "ab"}
        self.meta = {s: {"location": o[s]["location"], "vm_size": o[s]["vm_size"]} for s in "ab"}

    def _opts(self):
        return ["-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
                "-o", f"UserKnownHostsFile={self.known_hosts}", "-o", "ServerAliveInterval=15"]

    def ssh(self, site, command, check=True, timeout=600):
        p = subprocess.run(["ssh", "-i", self.key, *self._opts(), f"{self.user[site]}@{self.addr[site]}", command],
                           capture_output=True, text=True, timeout=timeout)
        if check and p.returncode:
            raise RuntimeError(f"site {site}: remote command failed rc={p.returncode}: {p.stderr[-400:]}")
        return p.stdout

    def fetch(self, site, remote_dir, local_dir):
        local_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["scp", "-i", self.key, *self._opts(), "-q", "-r",
                        f"{self.user[site]}@{self.addr[site]}:{remote_dir}/.", str(local_dir)], check=True)


def input_hashes(h):
    """{"local": {rel: sha256}, "remote": {site: {rel: sha256 or None}}} for REMOTE_INPUTS."""
    local = {rel: hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
             for files in REMOTE_INPUTS.values() for rel in files}
    remote = {}
    for site, files in REMOTE_INPUTS.items():
        found = {}
        for line in h.ssh(site, "sha256sum " + " ".join(map(shlex.quote, files.values())), check=False).splitlines():
            digest, _, path = line.partition(" ")
            found[path.strip()] = digest
        remote[site] = {rel: found.get(path) for rel, path in files.items()}
    return {"local": local, "remote": remote}


def hash_mismatches(hashes):
    return [f"site {site}: {rel}" for site, files in hashes["remote"].items()
            for rel, digest in files.items() if digest != hashes["local"][rel]]


def parse_rc(text):
    return int(text.strip().rsplit("rc=", 1)[-1]) if "rc=" in text else None


def proc_ticks(h, pid):
    fields = h.ssh("b", f"cat /proc/{int(pid)}/stat").rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def start_proxy(h, mode):
    env = {"TOKIO_WORKER_THREADS": "2", "RUST_LOG": "warn", **MODES[mode]}
    envargs = " ".join(f"-E {k}={shlex.quote(v)}" for k, v in env.items())
    h.ssh("b", "sudo systemctl stop pw-proxy 2>/dev/null; sudo systemctl reset-failed pw-proxy 2>/dev/null; "
               f"sudo systemd-run --unit pw-proxy -p User={h.user['b']} -p KillSignal=SIGINT {envargs} "
               f"/opt/pathwatch/bin/edge-proxy {REMOTE_BENCH}/tworegion-proxy.toml >/dev/null", check=True)
    for _ in range(100):
        if h.ssh("b", "ss -Hltn 'sport = :18443' | wc -l", check=False).strip() not in ("", "0"):
            pid = int(h.ssh("b", "systemctl show -p MainPID --value pw-proxy").strip())
            environ = h.ssh("b", f"sudo tr '\\0' '\\n' < /proc/{pid}/environ | grep -E '^(PATHWATCH|TOKIO)_' || true")
            return pid, sorted(environ.split())
        time.sleep(0.2)
    raise RuntimeError("proxy did not listen on 18443")


def stop_proxy(h):
    h.ssh("b", "sudo systemctl stop pw-proxy; sudo systemctl reset-failed pw-proxy 2>/dev/null || true", check=False)


def backend_stats(h):
    return json.loads(h.ssh("b", "curl -s --max-time 2 http://127.0.0.1:19091/stats"))


def cell(h, out, mode, rate, round_no, duration, warmup):
    name = f"h2-r{round_no}-{rate}-{mode}"
    d = out / name
    d.mkdir()
    remote = f"{REMOTE_RAW}/{name}"
    result = {"mode": mode, "proxy_env": MODES[mode], "rate": rate, "round": round_no, "duration_s": duration,
              "warmup_s": warmup, "offered_requests": rate * duration, "status": "running",
              "start_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        pid, environ = start_proxy(h, mode)
        result["proxy_environ_checked"] = environ
        if MODES[mode] and "PATHWATCH_DOWNSTREAM_NODELAY=0" not in environ:
            raise RuntimeError("nagle cell without the switch in the proxy environment")
        load = f"{REMOTE_BENCH}/tworegion_load.sh {remote} {h.addr['b']} {rate}"
        t0 = time.monotonic()
        rc = h.ssh("a", f"{load} {warmup} warmup; echo rc=$?", check=False, timeout=warmup + 60)
        result["warmup_wall_elapsed_s"] = time.monotonic() - t0
        result["warmup_returncode"] = parse_rc(rc)
        if result["warmup_returncode"] != 0:
            raise RuntimeError(f"warm-up failed rc={result['warmup_returncode']}")
        before, ticks0 = backend_stats(h), proc_ticks(h, pid)
        t0 = time.monotonic()
        rc = h.ssh("a", f"{load} {duration} measure; echo rc=$?", check=False, timeout=duration + 120)
        result["wall_elapsed_s"] = time.monotonic() - t0
        ticks1, after = proc_ticks(h, pid), backend_stats(h)
        result["returncode"] = parse_rc(rc)
        result["proxy_pid_unchanged"] = int(h.ssh("b", "systemctl show -p MainPID --value pw-proxy").strip()) == pid
        h.fetch("a", remote, d)
        result["backend_delta"] = {k: after[k] - before[k] for k in before if isinstance(before[k], (int, float))}
        clk = int(h.ssh("b", "getconf CLK_TCK").strip())
        result["cpu_proc_seconds"] = (ticks1 - ticks0) / clk
        counts = parse_h2_counts((d / "load.txt").read_text())
        hist = json.loads((d / "h2.json").read_text())
        if hist["records"] != counts["done"] or hist["success"] != counts["succeeded"]:
            raise RuntimeError("h2 collector/count mismatch")
        result.update(
            counts=counts,
            latency=hist["quantiles"],
            h2_count_reconciliation="matched",
            command=(d / "command.txt").read_text().strip(),
            warmup_counts=parse_h2_counts((d / "warmup.txt").read_text()),
            cpu_us_per_completed=result["cpu_proc_seconds"] * 1e6 / counts["done"] if counts["done"] else None,
            configured_window_rps=counts["done"] / duration,
            unfinished_at_end=counts["started"] - counts["done"],
        )
        result.update(evaluate(d, result))
    except Exception as e:
        result["status"] = "measurement_failed"
        result["failure"] = repr(e)
    finally:
        try:
            (d / "proxy-journal.txt").write_text(h.ssh("b", "sudo journalctl -u pw-proxy --no-pager -o short-iso-precise -n 200", check=False))
        finally:
            stop_proxy(h)
        result["end_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (d / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"cell": name, "status": result["status"], "latency": result.get("latency")}), flush=True)
    return result


def evaluate(d, r):
    """Status of one cell from its result.json fields and raw files (used by run and analyze).

    measurement_failed: an exception before the counts were read; generator_failed: h2load rc != 0
    or the proxy restarted; no_successes: nothing succeeded, so no latency; duration_invalid: the
    warm-up or measurement duration fails validate_duration (or its raw file is missing)."""
    if r.get("failure") or "counts" not in r:
        return {"status": "measurement_failed"}
    if r.get("returncode") != 0 or not r.get("proxy_pid_unchanged"):
        return {"status": "generator_failed"}
    if not r["counts"].get("succeeded") or r.get("latency") is None:
        return {"status": "no_successes"}
    try:
        warm = duration_evidence("h2", (d / "warmup.txt").read_text(), r["warmup_s"],
                                 r.get("warmup_wall_elapsed_s"), r.get("warmup_returncode"))
        meas = duration_evidence("h2", (d / "load.txt").read_text(), r["duration_s"],
                                 r.get("wall_elapsed_s"), r.get("returncode"))
    except OSError as e:
        return {"status": "duration_invalid", "duration_error": repr(e)}
    reported = meas["reported_elapsed_s"]
    upd = {"warmup": warm, "measurement": meas,
           "achieved_rps": r["counts"]["done"] / reported if reported else None}
    try:
        validate_duration("h2", warm, r["warmup_s"], "warmup")
        validate_duration("h2", meas, r["duration_s"], "measurement")
    except ValueError as e:
        return {**upd, "status": "duration_invalid", "duration_error": str(e)}
    return {**upd, "status": "measured"}


def plan(rates, rounds):
    cells = []
    for r in range(rounds):
        order = ["nodelay", "nagle"] if r % 2 == 0 else ["nagle", "nodelay"]
        for rate in rates:
            for mode in order:
                cells.append((mode, rate, r))
    return cells


def run(a):
    """Run the plan; True iff every planned group is complete (see summarize)."""
    out = Path(a.out)
    h = Hosts(json.loads(Path(a.outputs).read_text()), a.key, a.known_hosts)
    hashes = input_hashes(h)
    if hash_mismatches(hashes):
        raise SystemExit("VM copies differ from the local files (bin/pw-nodelay.sh redeploys them): "
                         + ", ".join(hash_mismatches(hashes)))
    out.mkdir(parents=True, exist_ok=False)
    rates = [int(x) for x in a.rates.split(",")]
    cells = plan(rates, a.rounds)
    head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    build_info = json.loads(h.ssh("b", "cat /opt/pathwatch/bin/build-info.json"))
    manifest = {
        "git_sha": head,
        "git_dirty_bench_lab_proxy": bool(subprocess.check_output(
            ["git", "-C", str(ROOT), "status", "--porcelain", "--", "bench", "lab", "proxy"], text=True).strip()),
        "input_sha256": hashes,
        "sites": {"generator": {"site": "a", **h.meta["a"]}, "proxy_and_echo": {"site": "b", **h.meta["b"]}},
        "versions": {s: json.loads(h.ssh(s, "sudo /opt/pathwatch/lab/vm_setup.sh versions")) for s in "ab"},
        "build_info": build_info,
        # The proxy binary is built from the commit in build_info; later commits may touch only
        # scripts. False here means: compare the proxy source of the two commits before citing.
        "build_info_git_sha_equals_head": build_info.get("git_sha") == head,
        "proxy_config": h.ssh("b", f"cat {REMOTE_BENCH}/tworegion-proxy.toml"),
        "parameters": {"rates": rates, "rounds": a.rounds, "duration_s": a.duration, "warmup_s": a.warmup,
                       "modes": MODES, "h2load": "-t4 -c100 -m16 --rps=rate/100", "planned_cells": len(cells),
                       "order": "even rounds nodelay first, odd rounds nagle first"},
        "differences_from_loopback_matrix": __doc__.split("Differences", 1)[1].split("\n\n", 1)[0].strip(),
        "rtt_underlay_ping": h.ssh("a", f"ping -q -c 20 -i 0.2 {h.addr['b']}", check=False),
        "start_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    h.ssh("a", f"rm -rf {REMOTE_RAW}; mkdir -p {REMOTE_RAW}")
    results = []
    try:
        for mode, rate, r in cells:
            results.append(cell(h, out, mode, rate, r, a.duration, a.warmup))
            (out / "progress.json").write_text(json.dumps({"completed": len(results), "planned": len(cells)}) + "\n")
    finally:
        stop_proxy(h)
        manifest["end_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        manifest["completed_cells"] = len(results)
        manifest["measured_cells"] = sum(r["status"] == "measured" for r in results)
        try:
            manifest["input_hashes_unchanged"] = input_hashes(h) == hashes
        except Exception as e:  # noqa: BLE001 - the manifest must still be written
            manifest["input_hashes_unchanged"] = None
            manifest["input_hashes_end_error"] = repr(e)
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return summarize(out)


def ms(bounds):
    return bounds[0] / 1000  # lower bound of the histogram bin, as in proxy-bench.md


ANALYSIS_FILES = ("bench/analyze.py", "bench/tworegion_nodelay.py")


def provenance():
    """Which code produced a summary: git HEAD, whether bench/ or lab/ had uncommitted changes, and
    the sha256 of the analysis files. A summary regenerated offline after a parser fix therefore
    names its own code instead of the run's (manifest.json keeps the run's git_sha and hashes)."""
    def git(*args):
        try:
            return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True,
                                           stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    dirty = git("status", "--porcelain", "--", "bench", "lab")
    return {"git_sha": git("rev-parse", "HEAD"),
            "git_dirty_bench_lab": None if dirty is None else bool(dirty),
            "sha256": {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in ANALYSIS_FILES}}


def summarize(out):
    """Median-over-rounds table for every planned (rate, mode); True iff every group is complete.

    The plan (rates, rounds) comes from manifest.json; each cell's status is re-derived by
    evaluate(). A group with a missing round or a cell that is not 'measured' gets no medians.
    Cells whose re-derived status differs from the status the run wrote into result.json are
    listed under status_changed_since_run (result.json and manifest.json are never rewritten)."""
    out = Path(out)
    mpath = out / "manifest.json"
    if not mpath.exists():
        raise SystemExit(f"{mpath} missing: the planned cells are unknown")
    manifest = json.loads(mpath.read_text())
    params = manifest["parameters"]
    cells = {}
    changed = {}
    for p in sorted(out.glob("h2-r*/result.json")):
        r = json.loads(p.read_text())
        run_status = r.get("status")
        r.update(evaluate(p.parent, r))
        if run_status != r["status"]:
            changed[p.parent.name] = {"run": run_status, "analysis": r["status"]}
        cells[(r["rate"], r["mode"], r["round"])] = r
    planned = {(rate, mode, n) for rate in params["rates"] for mode in MODES for n in range(params["rounds"])}
    summary = []
    for rate in params["rates"]:
        for mode in MODES:
            rs = {n: cells.get((rate, mode, n)) for n in range(params["rounds"])}
            good = [r for r in rs.values() if r is not None and r["status"] == "measured"]
            entry = {"rate": rate, "mode": mode, "rounds_planned": params["rounds"],
                     "rounds": sorted(r["round"] for r in good),
                     "missing_rounds": [n for n, r in rs.items() if r is None],
                     "bad_rounds": {str(n): r["status"] for n, r in rs.items() if r is not None and r["status"] != "measured"}}
            entry["complete"] = not entry["missing_rounds"] and not entry["bad_rounds"]
            for q in ("p50", "p99", "p999"):
                vals = [ms(r["latency"][f"{q}_us_bounds"]) for r in good]
                entry[f"{q}_ms_per_round"] = vals
                entry[f"{q}_ms_median"] = statistics.median(vals) if entry["complete"] else None
            per_round = {k: [r[k] for r in good] for k in ("cpu_us_per_completed", "achieved_rps", "configured_window_rps")}
            for k, vals in per_round.items():
                entry[f"{k}_median"] = statistics.median(vals) if entry["complete"] else None
            entry["failed_errored_timeout"] = sum(
                r["counts"]["failed"] + r["counts"]["errored"] + r["counts"]["timeout"] for r in good)
            summary.append(entry)
    complete = all(e["complete"] for e in summary)
    prov = provenance()
    measured = sum(r["status"] == "measured" for r in cells.values())
    (out / "summary.json").write_text(json.dumps({
        "cells": len(cells), "measured": measured,
        "complete": complete, "unplanned_cells": sorted(map(list, set(cells) - planned)),
        "statuses": {"/".join(map(str, k)): r["status"] for k, r in sorted(cells.items())},
        "analysis": prov,
        "run_git_sha": manifest.get("git_sha"),
        "run_measured_cells": manifest.get("measured_cells"),
        "status_changed_since_run": changed,
        "groups": summary}, indent=2) + "\n")
    f = lambda v, spec: "-" if v is None else format(v, spec)
    lines = ["| RPS | mode | rounds | p50 ms | p99 ms | p99.9 ms | CPU us/req | achieved rps | fail+err+timeout | status |",
             "|---:|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for e in summary:
        state = "complete" if e["complete"] else "incomplete: " + ", ".join(
            [f"r{n} missing" for n in e["missing_rounds"]] + [f"r{n} {st}" for n, st in e["bad_rounds"].items()])
        lines.append(f"| {e['rate']} | {e['mode']} | {len(e['rounds'])}/{e['rounds_planned']} "
                     f"| {f(e['p50_ms_median'], '.3f')} | {f(e['p99_ms_median'], '.3f')} | {f(e['p999_ms_median'], '.3f')} "
                     f"| {f(e['cpu_us_per_completed_median'], '.2f')} | {f(e['achieved_rps_median'], '.1f')} "
                     f"| {e['failed_errored_timeout']} | {state} |")
    lines += ["", "Lab A/B on two Azure VMs (h2load on site a, proxy and echo backend on site b), not a production "
              f"measurement: n = {params['rounds']} rounds x {params.get('duration_s')} s per (rate, mode) group, "
              f"{len(cells)} cells. Median over rounds of each quantile (histogram lower bound); CPU us/req and achieved rps "
              "(completed requests / h2load-reported elapsed time) are medians of the per-round values. Latency "
              "includes the cross-region RTT. A group gets values only if every planned round is 'measured' "
              "(summary.json statuses, re-derived from the raw files by this analysis).", ""]
    lines.append(f"Analysis: git {prov['git_sha'] or 'unknown'}"
                 f"{' (uncommitted changes under bench/ or lab/)' if prov['git_dirty_bench_lab'] else ''}, "
                 f"bench/analyze.py sha256 {prov['sha256']['bench/analyze.py']}; "
                 f"run: git {manifest.get('git_sha')}, {manifest.get('measured_cells')} cells measured at run time "
                 f"(manifest.json).")
    if changed:
        lines += ["", "Status re-derived from the raw files differs from the run-time status in result.json "
                  "(result.json and manifest.json keep the run-time values):"]
        lines += [f"- {name}: run {st['run']}, analysis {st['analysis']}" for name, st in sorted(changed.items())]
    lines += ["", NSG_NOTE]
    (out / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return complete


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--outputs", required=True)
    r.add_argument("--key", required=True)
    r.add_argument("--known-hosts", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--rates", default="1000,5000")
    r.add_argument("--rounds", type=int, default=5)
    r.add_argument("--duration", type=int, default=120)
    r.add_argument("--warmup", type=int, default=15)
    s = sub.add_parser("analyze")
    s.add_argument("dir")
    a = p.parse_args()
    if a.cmd == "run":
        if a.rounds < 5:
            raise SystemExit("the A/B needs at least 5 rounds per mode")
        ok = run(a)
    else:
        ok = summarize(a.dir)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
