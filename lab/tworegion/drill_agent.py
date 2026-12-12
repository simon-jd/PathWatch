#!/usr/bin/env python3
"""Primary-path cut drill for the two-region lab. Runs on site a as root, one clock for all events.

Per cut: wait for steady state, apply the cut, hold it, restore, repeat. Steady state means all of:
the route to the peer service has been on pw-wg0 for at least --settle s without a change seen by
the route poll, the prober has run for at least --settle s, every probe sent in the last --settle s
(up to 0.5 s ago, one RTT allowance) was answered and there was at least one, both BGP sessions
are Established (and up for --settle s where FRR reports peerUptimeMsec), both BFD sessions up.
The checks, with the probe window bounds, are stored per cut as steady_before.

Recorded (each line stamped with time.time() on receipt; analyze_drill.py turns them into times):
  frr-log.jsonl        tail of /var/log/frr/pathwatch.log (FRR's own microsecond stamps too)
  route-monitor.jsonl  `ip -tshort monitor route` lines ([..] = ip's stamp when the netlink event arrived)
  route-poll.jsonl     `ip -j route get <peer service>` every --route-poll-ms, on change only
  bfd-poll.jsonl       `vtysh show bfd peers json` every --bfd-poll-ms, on change only
  probe.csv            UDP probe every --probe-ms from the service /32 to the echo on b:
                       seq,t_send,t_recv (t_recv empty = lost)
  meta.json            parameters, per-cut timestamps, steady-state checks

Cut modes (path 1 only; path 2 uses UDP 51821 and is untouched):
  iptables  DROP udp dport 51820 in INPUT and OUTPUT (chain PW-CUT): silent loss, BFD must detect
  linkdown  ip link set pw-wg0 down: the kernel tells FRR at once; not a BFD detection test
"""

import argparse
import json
import os
import signal
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

PRIMARY_IF, BACKUP_IF = "pw-wg0", "pw-wg1"
RTT_ALLOWANCE_S = 0.5  # probes sent in the last 0.5 s may still be in flight
STOP = threading.Event()
CHILDREN = []  # long-running helper processes; finish() stops them (daemon threads never reach their finally)


def run(cmd, check=True):
    return subprocess.run(cmd, capture_output=True, text=True, check=check).stdout


class JsonLines:
    def __init__(self, path):
        self.f = open(path, "a", buffering=1)
        self.lock = threading.Lock()

    def write(self, obj):
        with self.lock:
            self.f.write(json.dumps(obj, separators=(",", ":")) + "\n")


def tail_frr_log(path, out):
    while not os.path.exists(path) and not STOP.is_set():
        time.sleep(0.1)
    with open(path, errors="replace") as f:
        f.seek(0, os.SEEK_END)
        buf = ""
        while not STOP.is_set():
            chunk = f.read()
            if not chunk:
                time.sleep(0.005)
                continue
            now = time.time()
            buf += chunk
            *lines, buf = buf.split("\n")
            for line in lines:
                out.write({"recv": now, "line": line})


def route_monitor(out):
    # stdin/stderr not inherited: a leftover child holding the caller's ssh channel open would
    # keep `ssh vm drill_agent.py` from returning after the agent exits.
    p = subprocess.Popen(
        ["ip", "-tshort", "monitor", "route"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1
    )
    CHILDREN.append(p)
    try:
        for line in p.stdout:
            out.write({"recv": time.time(), "line": line.rstrip("\n")})
            if STOP.is_set():
                break
    finally:
        p.terminate()


def route_dev(dst):
    try:
        info = json.loads(run(["ip", "-j", "route", "get", dst]))
        return info[0].get("dev")
    except (subprocess.CalledProcessError, ValueError, IndexError):
        return None


def track_primary(state, dev, now):
    """Record since when the route has been on the primary tunnel (None while it is not)."""
    if dev != PRIMARY_IF:
        state["primary_since"] = None
    elif state.get("route_dev") != PRIMARY_IF or state.get("primary_since") is None:
        state["primary_since"] = now
    state["route_dev"] = dev


def poll_route(dst, interval, out, state):
    last = object()
    while not STOP.is_set():
        dev = route_dev(dst)
        now = time.time()
        track_primary(state, dev, now)
        if dev != last:
            out.write({"t": now, "dev": dev})
            last = dev
        time.sleep(interval)


def bfd_peers():
    try:
        return {p["peer"]: p["status"] for p in json.loads(run(["vtysh", "-c", "show bfd peers json"]))}
    except (subprocess.CalledProcessError, ValueError, KeyError):
        return None


def poll_bfd(interval, out, state):
    last = None
    while not STOP.is_set():
        peers = bfd_peers()
        now = time.time()
        if peers is not None:
            state["bfd"] = peers
            if peers != last:
                out.write({"t": now, "peers": peers})
                last = peers
        time.sleep(interval)


def bgp_summary():
    """({peer: state}, {peer: uptime ms or None}) from FRR's summary JSON; ({}, {}) on error."""
    try:
        peers = json.loads(run(["vtysh", "-c", "show bgp ipv4 unicast summary json"]))["peers"]
        return {k: v["state"] for k, v in peers.items()}, {k: v.get("peerUptimeMsec") for k, v in peers.items()}
    except (subprocess.CalledProcessError, ValueError, KeyError):
        return {}, {}


class Prober:
    """Sequence-numbered UDP probes; replies matched by seq. 16-byte payload: seq, t_send."""

    def __init__(self, src, dst, port, interval, path):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((src, 0))
        self.sock.settimeout(0.2)
        self.dst = (dst, port)
        self.interval = interval
        self.sent = {}
        self.recv = {}
        self.lock = threading.Lock()
        self.path = path
        self.seq = 0
        self.t_start = None  # wall time of the first probe sent

    def sender(self):
        next_t = time.monotonic()
        while not STOP.is_set():
            t = time.time()
            with self.lock:
                if self.t_start is None:
                    self.t_start = t
                self.sent[self.seq] = t
            try:
                self.sock.sendto(struct.pack("!Qd", self.seq, t), self.dst)
            except OSError:
                pass  # no route during a switch counts as a lost probe
            self.seq += 1
            next_t += self.interval
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.monotonic()

    def receiver(self):
        while not STOP.is_set():
            try:
                data, _ = self.sock.recvfrom(64)
            except (socket.timeout, OSError):
                continue
            now = time.time()
            if len(data) >= 16:
                seq, _ = struct.unpack("!Qd", data[:16])
                with self.lock:
                    self.recv.setdefault(seq, now)

    def window(self, start, end):
        """(number of probes sent in [start, end], True if there was one and all came back)."""
        with self.lock:
            sent = [s for s, t in self.sent.items() if start <= t <= end]
            return len(sent), bool(sent) and all(s in self.recv for s in sent)

    def dump(self):
        with self.lock, open(self.path, "w") as f:
            f.write("seq,t_send,t_recv\n")
            for s in sorted(self.sent):
                r = self.recv.get(s)
                f.write(f"{s},{self.sent[s]:.6f},{'' if r is None else f'{r:.6f}'}\n")


def cut(mode, port):
    if mode == "iptables":
        # PW-CUT is jumped to from INPUT and OUTPUT; both tunnel ends listen on `port`, so one
        # rule drops path-1 packets in both directions.
        run(["iptables", "-A", "PW-CUT", "-p", "udp", "--dport", str(port), "-j", "DROP"])
    else:
        run(["ip", "link", "set", PRIMARY_IF, "down"])


def restore(mode):
    if mode == "iptables":
        run(["iptables", "-F", "PW-CUT"])
    else:
        run(["ip", "link", "set", PRIMARY_IF, "up"])


def steady(state, prober, peers, settle, now=None, bgp=None):
    """(ok, checks): the steady-state gate described in the module docstring.

    `now` and `bgp` (the bgp_summary() result) are parameters for the offline tests."""
    now = time.time() if now is None else now
    states, uptimes = bgp_summary() if bgp is None else bgp
    since = state.get("primary_since") if state.get("route_dev") == PRIMARY_IF else None
    start = now - settle if since is None else max(now - settle, since)
    end = now - RTT_ALLOWANCE_S
    n, loss_free = prober.window(start, end)
    checks = {
        "route_dev": state.get("route_dev"),
        "primary_since_s": None if since is None else round(now - since, 3),
        "prober_running_s": None if prober.t_start is None else round(now - prober.t_start, 3),
        "bgp": states,
        "bgp_uptime_ms": uptimes,
        "bfd": state.get("bfd"),
        "probe_window": [start, end],
        "probe_window_n": n,
        "probe_loss_free": loss_free,
    }
    ok = (
        since is not None
        and now - since >= settle
        and prober.t_start is not None
        and now - prober.t_start >= settle
        and n > 0
        and loss_free
        and all(states.get(p) == "Established" for p in peers)
        # gated only where FRR reports peerUptimeMsec (None otherwise; the route age still gates)
        and all(uptimes.get(p) is None or uptimes[p] >= settle * 1000 for p in peers)
        and all((checks["bfd"] or {}).get(p) == "up" for p in peers)
    )
    return ok, checks


def wait_steady(state, prober, peers, settle, timeout):
    start = time.time()
    while time.time() - start < timeout:
        ok, checks = steady(state, prober, peers, settle)
        if ok:
            return time.time() - start, checks
        time.sleep(0.5)
    raise RuntimeError(f"no steady state within {timeout}s: {checks}")


def _signal_exit(signum, _frame):
    # One signal is enough (sudo relays a second copy): ignore the rest so they cannot interrupt
    # finish(), then unwind through main()'s finally, which the default action would skip.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    raise SystemExit(128 + signum)


def stop_children(timeout=2.0):
    for p in CHILDREN:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


def finish(meta, out, prober, mode, restore_fn=restore):
    """Remove the cut, stop the threads, write probe.csv and meta.json, whatever fails on the way.

    A failed restore is recorded as meta["restore_error"] instead of skipping the dumps; further
    SIGTERM/SIGHUP are ignored here so a second signal cannot cut the dumps short."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    try:
        restore_fn(mode)
    except Exception as e:  # noqa: BLE001 - keep the raw data whatever the restore error is
        meta["restore_error"] = repr(e)
    try:
        time.sleep(1.0)
    finally:
        STOP.set()
        meta["end"] = time.time()
        try:
            stop_children()
            prober.dump()
        finally:
            (Path(out) / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", required=True)
    p.add_argument("--cuts", type=int, default=12)
    p.add_argument("--mode", choices=["iptables", "linkdown"], default="iptables")
    p.add_argument("--hold", type=float, default=8.0, help="seconds the cut stays applied")
    p.add_argument("--settle", type=float, default=10.0,
                   help="seconds on the primary route, with every probe answered, before a cut")
    p.add_argument("--steady-timeout", type=float, default=180.0)
    p.add_argument("--probe-ms", type=float, default=10.0)
    p.add_argument("--route-poll-ms", type=float, default=20.0)
    p.add_argument("--bfd-poll-ms", type=float, default=50.0)
    p.add_argument("--profile", required=True, help="BFD profile active on both VMs (recorded)")
    p.add_argument("--src", default="10.10.255.1")
    p.add_argument("--dst", default="10.20.255.1")
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--wg-port", type=int, default=51820)
    p.add_argument("--peers", default="10.255.0.2,10.255.0.6")
    p.add_argument("--frr-log", default="/var/log/frr/pathwatch.log")
    a = p.parse_args()
    if a.probe_ms > 100:
        raise SystemExit("probe interval must be <= 100 ms")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=False)
    peers = a.peers.split(",")
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _signal_exit)
    restore(a.mode)  # a previous aborted run must not leave a cut in place
    meta = {
        "params": vars(a),
        "primary_if": PRIMARY_IF,
        "backup_if": BACKUP_IF,
        "hostname": socket.gethostname(),
        "clock": run(["timedatectl", "show", "-p", "NTPSynchronized", "-p", "Timezone"], check=False),
        "start": time.time(),
        "cuts": [],
    }
    state = {}
    prober = Prober(a.src, a.dst, a.port, a.probe_ms / 1000, out / "probe.csv")
    threads = [
        threading.Thread(target=tail_frr_log, args=(a.frr_log, JsonLines(out / "frr-log.jsonl"))),
        threading.Thread(target=route_monitor, args=(JsonLines(out / "route-monitor.jsonl"),)),
        threading.Thread(target=poll_route, args=(a.dst, a.route_poll_ms / 1000, JsonLines(out / "route-poll.jsonl"), state)),
        threading.Thread(target=poll_bfd, args=(a.bfd_poll_ms / 1000, JsonLines(out / "bfd-poll.jsonl"), state)),
        threading.Thread(target=prober.sender),
        threading.Thread(target=prober.receiver),
    ]
    for t in threads:
        t.daemon = True
        t.start()
    try:
        for i in range(a.cuts):
            waited, before = wait_steady(state, prober, peers, a.settle, a.steady_timeout)
            entry = {"i": i, "steady_wait_s": waited, "steady_before": before}
            entry["t_cut_start"] = time.time()
            cut(a.mode, a.wg_port)
            entry["t_cut_applied"] = time.time()
            time.sleep(a.hold)
            entry["route_dev_end_of_hold"] = state.get("route_dev")
            entry["t_restore_start"] = time.time()
            restore(a.mode)
            entry["t_restore_applied"] = time.time()
            meta["cuts"].append(entry)
            print(json.dumps({"cut": i, "dev_end_of_hold": entry["route_dev_end_of_hold"]}), flush=True)
        waited, after = wait_steady(state, prober, peers, a.settle, a.steady_timeout)
        meta["steady_after_last"] = {"wait_s": waited, "checks": after}
    finally:
        finish(meta, out, prober, a.mode)
    if "restore_error" in meta:
        raise SystemExit(f"cut may still be in place: restore failed: {meta['restore_error']}")


if __name__ == "__main__":
    main()
