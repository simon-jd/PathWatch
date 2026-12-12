#!/usr/bin/env python3
"""Replay the one-way 8.4.4 baseline on disposable local routers."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

from lab import BRIDGES, Lab, PROFILES, ROUTERS, SERVER, down, lan, resources, tunnel

SECOND = 1_000_000_000
WINDOW = 230
SENTINEL = "192.0.2.1"
DROP = ["iptables", "-w", "5", "-I", "OUTPUT", "1", "-d", BRIDGES["primary"] + ".3",
        "-p", "udp", "--sport", "27201", "--dport", "27201",
        "-m", "comment", "--comment", "oppw-F1a", "-j", "DROP"]


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def read_rows(path):
    with path.open() as file:
        for line in file:
            yield json.loads(line)


@contextmanager
def watch(lab, out, node, kind, target):
    source = Path(__file__).with_name("watch.py").read_text()
    name = f"{node}-{kind}"
    with (out / (name + ".jsonl")).open("x") as log, (out / "watch.err").open("a") as errors:
        command = ["docker", "exec", "-i", lab.ids[node], "python3", "-u", "-c",
                   source, kind, target]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=errors) as proc:
            try:
                yield proc
            finally:
                proc.stdin.close()
                try:
                    if proc.wait(timeout=12):
                        raise RuntimeError(f"{name} failed, see watch.err")
                except subprocess.TimeoutExpired:
                    proc.kill()
                    raise RuntimeError(f"{name} did not stop") from None


@contextmanager
def observers(lab, out, *, traffic=False):
    """Only begin warmup once both netlink streams have witnessed a deletion."""
    with ExitStack() as stack:
        kinds = ("load", "tcp", "fping") if traffic else ("fping",)
        jobs = [stack.enter_context(watch(lab, out, "client", kind, SERVER)) for kind in kinds]
        for side, node in enumerate(ROUTERS):
            for kind in ("route", "bgp"):
                jobs.append(stack.enter_context(watch(lab, out, node, kind, lan(1 - side))))
        end = time.monotonic() + 10
        for node in ROUTERS:
            while "Deleted unreachable " + SENTINEL not in (out / f"{node}-route.jsonl").read_text():
                if any(p.poll() is not None for p in jobs) or time.monotonic() > end:
                    raise RuntimeError("observer startup failed")
                lab.execute(node, "sh", "-ec", f"ip route add unreachable {SENTINEL}; "
                            f"ip route del unreachable {SENTINEL}")
                time.sleep(0.1)
        yield jobs


def snapshot(lab, stopped=None):
    result = {}
    for side, node in enumerate(ROUTERS):
        prefix = lan(1 - side)
        absent = {"error": "bgpd intentionally stopped"} if node == stopped else None
        result[node] = {
            "start_ns": time.monotonic_ns(),
            "kernel": json.loads(lab.execute(node, "ip", "-j", "route", "show", prefix)),
            "route": absent or lab.show(node, "show bgp ipv4 unicast " + prefix),
            "neighbors": absent or lab.show(node, "show bgp neighbors"),
            "bfd": lab.show(node, "show bfd peers"),
            "end_ns": time.monotonic_ns(),
        }
    return result


def verify_before(before, profile, helper):
    keep, hold = (int(t) * 1000 for t in PROFILES[profile].split())
    mode = "Helper" if helper == "on" else "Disable"
    for side, node in enumerate(ROUTERS):
        state = before[node]
        expected = {tunnel(1 - side, i): pref for i, pref in enumerate((200, 100))}
        actual = {p["peer"]["peerId"]: p.get("locPrf")
                  for p in state["route"].get("paths", []) if p.get("valid") and not p.get("stale")}
        if actual != expected or state["neighbors"].keys() != expected.keys():
            raise ValueError(f"{node} expected two healthy paths")
        routes = state["kernel"]
        if (len(routes) != 1 or routes[0].get("dev") != "pw-wg0"
                or routes[0].get("gateway") != tunnel(1 - side, 0)):
            raise ValueError(f"{node} primary route missing")
        for addr, peer in state["neighbors"].items():
            gr = peer["gracefulRestartInfo"]
            if (peer["bgpState"] != "Established" or gr["localGrMode"] not in (mode, mode + "*")
                    or peer["bgpTimerHoldTimeMsecs"] != hold
                    or peer["bgpTimerKeepAliveIntervalMsecs"] != keep):
                raise ValueError(f"{node} {addr} unexpected session, GR mode or timers")
        up = {p["peer"] for p in state["bfd"] if p["status"] == "up"}
        if up != (set(expected) if profile == "bfd" else set()):
            raise ValueError(f"{node} unexpected BFD peers")
        for bfd in state["bfd"]:
            for prefix in ("", "remote-"):
                if [bfd[prefix + k] for k in ("receive-interval", "transmit-interval",
                                              "detect-multiplier")] != [300, 300, 3]:
                    raise ValueError(f"{node} unexpected BFD intervals")


def inject(lab, commands):
    """Bracket the operation inside the router. All nodes share CLOCK_MONOTONIC."""
    body = """
import json, subprocess, sys, time
commands = json.load(sys.stdin)
wall = time.time_ns()
t0 = time.monotonic_ns()
for command in commands:
    subprocess.run(command, check=True, stdout=sys.stderr)
print(json.dumps(dict(start_ns=t0, realtime_ns=wall, applied_ns=time.monotonic_ns(), commands=commands)))
"""
    return json.loads(lab.execute("r-home", "python3", "-c", body, stdin=json.dumps(commands)))


def route_events(rows, side, start, cutoff):
    """Return changes to the remote LAN only, keeping withdrawals distinct."""
    events = []
    other = 1 - side
    for row in rows:
        if "line" not in row or not start <= row["ns"] <= cutoff:
            continue
        if "overrun" in row["line"].lower() or "No buffer space" in row["line"]:
            raise ValueError("incomplete netlink stream")
        words = row["line"].split()
        deleted = words[:1] == ["Deleted"]
        if deleted:
            words = words[1:]
        if not words or words[0] != lan(other):
            continue
        state = "withdrawn" if deleted else "unknown"
        if not deleted:
            for i, name in enumerate(("primary", "backup")):
                if f"via {tunnel(other, i)} dev pw-wg{i}" in row["line"]:
                    state = name
        events.append({"ns": row["ns"], "state": state})
    return events


def fping_samples(rows):
    samples = []
    for row in rows:
        if "line" not in row:
            continue
        match = re.search(r":\s*\[(\d+)\], (.+)", row["line"])
        if not match:
            continue
        ok = "bytes," in match[2] and " ms " in match[2]
        if int(match[1]) != len(samples) or not (ok or "timed out" in match[2]):
            raise ValueError("unexpected or missing fping sequence")
        samples.append((row["ns"], ok))
    return samples


def route_result(rows, side, start, cutoff, final):
    if rows[-1]["stopped_ns"] < cutoff:
        raise ValueError("short route trace")
    events = route_events(rows, side, start, cutoff)
    if any(e["state"] == "unknown" for e in events):
        raise ValueError("unrecognized route change")
    # The snapshot may already include a later change. Never move the deadline.
    if not route_events(rows, side, cutoff + 1, final["end_ns"]):
        state = events[-1]["state"] if events else "primary"
        expected = {"primary": ["pw-wg0"], "backup": ["pw-wg1"], "withdrawn": []}
        if [r.get("dev") for r in final["kernel"]] != expected[state]:
            raise ValueError("route trace disagrees with final kernel snapshot")
    if any(e["state"] == "backup" for e in events):
        return "switched"
    if any(e["state"] == "withdrawn" for e in events):
        return "no_backup_with_route_loss"
    return "primary"


def outcome(out, start, cutoff, after):
    samples = fping_samples(read_rows(out / "client-fping.jsonl"))
    warm = [ok for ns, ok in samples if ns < start]
    window = [ok for ns, ok in samples if start <= ns <= cutoff]
    if (len(warm) < 10 or not all(warm) or samples[-1][0] < cutoff
            or not window or all(window)):
        raise ValueError("missing healthy warmup, loss or complete fping coverage")
    result = {"lost": window.count(False), "samples": len(window)}
    for side, node in enumerate(ROUTERS):
        rows = list(read_rows(out / f"{node}-route.jsonl"))
        result[node] = route_result(rows, side, start, cutoff, after[node])
    result["home_timeout"] = result["r-home"] != "switched"
    return result


def record(lab, out, profile, duration):
    with observers(lab, out) as jobs:
        time.sleep(2)
        before = snapshot(lab)
        write(out / "before.json", before)
        verify_before(before, profile, "on")
        if any(p.poll() is not None for p in jobs):
            raise RuntimeError("observer failed before fault")
        fault = inject(lab, [DROP])
        cutoff = fault["start_ns"] + duration * SECOND
        write(out / "fault.json", dict(fault, cutoff_ns=cutoff))
        time.sleep(max(0, (cutoff - time.monotonic_ns()) / SECOND))
        # Still impaired. No post-teardown traffic can count as recovery.
        after = snapshot(lab)
        write(out / "after.json", after)
        rules = lab.execute("r-home", "iptables-save", "-c", "-t", "filter")
        (out / "iptables.txt").write_text(rules + "\n")
        for node in ROUTERS:
            log = lab.execute(node, "cat", "/var/log/frr/lab.log")
            (out / f"{node}-frr.txt").write_text(log + "\n")
    if not re.search(r"^\[[1-9]\d*:\d+\] -A OUTPUT .*oppw-F1a.*-j DROP", rules, re.M):
        raise ValueError("no packets hit the primary OUTPUT drop")
    return outcome(out, fault["start_ns"], cutoff, after)


def run(out, smoke, profile):
    if not smoke and (profile != "baseline" or not os.getenv("OP_MEASURE_CPUS")):
        raise ValueError("replay requires baseline and a reserved measurement window")
    if resources("container") or resources("network"):
        raise RuntimeError("lab already exists")
    out.mkdir(parents=True, exist_ok=False)
    duration = (4 if profile == "baseline" else 24) if smoke else WINDOW
    info = dict(smoke=smoke, version="8.4.4", profile=profile, helper="on", fault="F1a",
                window_s=duration, kernel=os.uname().release,
                cpus=os.getenv("OP_MEASURE_CPUS") or os.getenv("OP_DEV_CPUS_NOW") or os.getenv("LAB_CPUS"),
                status="incomplete")
    write(out / "run.json", info)
    lab = Lab()
    try:
        try:
            lab.create(info["version"])
            lab.wireguard()
            lab.start_routing(profile, info["helper"])
            lab.check(profile)
            result = record(lab, out, profile, duration)
            if smoke:
                expected = "primary" if profile == "baseline" else "switched"
                if any(result[node] != expected for node in ROUTERS):
                    raise ValueError(f"smoke expected {expected}, see traces")
        finally:
            down()
    except BaseException as exc:
        write(out / "run.json", dict(info, status="failed", error=type(exc).__name__))
        raise
    write(out / "run.json", dict(info, status="complete", result=result))
    print("Smoke only" if smoke else "Replay", "home:", result["r-home"], "cloud:", result["r-cloud"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("smoke", "replay"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--profile", choices=("baseline", "tuned"), default="baseline")
    args = parser.parse_args()

    def interrupt(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, interrupt)
    run(args.out, args.action == "smoke", args.profile)


if __name__ == "__main__":
    main()
