#!/usr/bin/env python3
"""Reduce a replay or build the two matrix tables offline."""
import argparse
from collections import defaultdict
from itertools import groupby
import json
from pathlib import Path
from statistics import median

from faults import check_rules
from lab import ROUTERS, tunnel
from matrix import WINDOWS, schedule
from replay import DROP, SECOND, fping_samples, outcome, read_rows, route_events, verify_before
from results import analyze, load, notifications, ping, relative, traces


def replay_summary(path):
    run = load(path / "run.json")
    if run["status"] != "complete":
        return run
    before, after, fault = (load(path / name) for name in ("before.json", "after.json", "fault.json"))
    verify_before(before, run["profile"], "on")
    start, end, wall = (fault[k] for k in ("start_ns", "cutoff_ns", "realtime_ns"))
    rules = (path / "iptables.txt").read_text()
    check_rules("F1a", rules)
    if fault["commands"] != [DROP] or end - start != SECOND * run["window_s"]:
        raise ValueError("unexpected replay fault or window")
    if outcome(path, start, end, after) != run["result"]:
        raise ValueError("replay and raw observations disagree")
    routes, _ = traces(path, fault, before, after)
    lines = list(read_rows(path / "client-fping.jsonl"))
    samples = fping_samples(lines)
    first_loss = min(t for t, ok in samples if start <= t <= end and not ok)
    first_reply = next((t for t, ok in samples if first_loss < t <= end and ok), None)
    details = {}
    for side, node in enumerate(ROUTERS):
        peer = tunnel(1 - side, 0)
        old = before[node]["neighbors"][peer]
        new = after[node]["neighbors"].get(peer, {})
        logs = (path / f"{node}-frr.txt").read_text().splitlines()
        sent = [{"ms": relative(t, wall), "line": line.strip()} for line in logs
                for t in notifications([line], peer, wall, end - start)]
        changes = route_events(read_rows(path / f"{node}-route.jsonl"), side, start, end)
        details[node] = dict(
            peer=peer, gr=old["gracefulRestartInfo"], up_ms=old["bgpTimerUpMsec"],
            last_read_ms=old["bgpTimerLastRead"], established=old["connectionsEstablished"],
            dropped=old["connectionsDropped"], keepalive_ms=old["bgpTimerKeepAliveIntervalMsecs"],
            hold_ms=old["bgpTimerHoldTimeMsecs"], last_reset=new.get("lastResetDueTo"),
            sent=sent, events=[dict(ms=relative(e["ns"], start), state=e["state"]) for e in changes])
    return dict(run=run, fault=fault, injection_ms=relative(fault["applied_ns"], start),
                drops=[line for line in rules.splitlines() if "oppw-F1a" in line],
                routes=routes, primary_peers=details, fping=ping(lines, start, end),
                first_loss_ms=relative(first_loss, start), next_reply_ms=relative(first_reply, start))


def collect(root):
    """Read one accepted directory per unit. Never replace a failed capture."""
    for unit, specs in groupby(schedule(), key=lambda s: s["unit"]):
        expected = list(specs)
        path = root / unit
        if load(path / "order.json") != expected:
            raise ValueError(f"{unit}: wrong assignment order")
        for i, spec in enumerate(expected, 1):
            trial = path / f"{i:02d}"
            run = load(trial / "run.json")
            if not spec.items() <= run.items() or run["smoke"] or run["window_s"] != WINDOWS[spec["profile"]]:
                raise ValueError(f"{trial}: wrong trial")
            if run["status"] == "complete" and analyze(trial) != run["result"]:
                raise ValueError(f"{trial}: raw data and summary disagree")
            yield run


def observed(values):
    times = [t for t in values if t is not None]
    return f"{median(times):.3f} ({len(times)})" if times else "—"


def counts(items, categories):
    items = list(items)
    return "/".join(str(items.count(c)) for c in categories)


def route_row(results):
    routes = [r["routes"] for r in results]
    row = []
    for side in ROUTERS:
        records = [r[side] for r in routes]
        row += [counts((r["outcome"] for r in records),
                       ["switched", "primary", "no_backup_with_route_loss"]),
                observed(r["backup_ms"] for r in records),
                sum(r["stale_samples"] > 0 for r in records)]
    senders = counts((r["first_notification"] for r in routes),
                     [["r-home"], ["r-cloud"], ["r-cloud", "r-home"], []])
    return row + [observed(r["both_backup_ms"] for r in routes), senders]


def gap_summary(streams):
    exact = observed(r["gap_ms"] for r in streams if not r["gap_censored"])
    bounds = observed(r["gap_ms"] for r in streams if r["gap_censored"])
    return f"{exact} / ≥{bounds}" if bounds != "—" else exact


def traffic_row(results):
    row = [gap_summary([r["fping"] for r in results])]
    for name in ("get", "report"):
        calls = [r[name] for r in results]
        row += [f"{sum(r['failed'] for r in calls)}/{sum(r['total'] for r in calls)}",
                counts((r["recovered"] for r in calls), [None, True, False]),
                observed(r["recovery_ms"] for r in calls),
                observed(r["after_backup_ms"] for r in calls), gap_summary(calls)]
    tcp = [r["tcp"] for r in results]
    row += [counts((r["state"] for r in tcp), ["echo", "closed", "unconfirmed"]),
            observed(r["after_backup_ms"] for r in tcp)]
    if results and "control_stable" in results[0]:
        stable = [r for r in results if r["control_stable"]]
        row += [len(stable), observed(r["probe"]["alarm_ms"] for r in stable),
                sum(r["probe"]["alarm_ms"] is None for r in stable)]
    else:
        row += ["—"] * 3
    return row


def table(headers, rows):
    def line(fields):
        if len(fields) != len(headers):
            raise ValueError("table column mismatch")
        return "| " + " | ".join(map(str, fields)) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *map(line, rows)]) + "\n"


def tables(runs):
    cells = defaultdict(dict)
    for spec, run in zip(schedule(), runs, strict=True):
        if (not spec.items() <= run.items() or run["smoke"] or run["status"] not in ("complete", "failed")
                or run["window_s"] != WINDOWS[spec["profile"]]):
            raise ValueError(f"wrong or unfinished slot: {spec}")
        key = tuple(run[k] for k in ("profile", "fault", "version", "helper"))
        cell = cells[key]
        if run["status"] == "complete":
            cell[run["rep"]] = run["result"]

    keys = ["Profile", "Fault", "FRR", "GR", "OK", "Failed", "Pairs"]
    routing, traffic, controls = [], [], []
    for key, cell in cells.items():
        profile, fault, version, helper = key
        other = cells[profile, fault, version, "off" if helper == "on" else "on"]
        pairs = cell.keys() & other.keys()
        prefix = [*key, len(cell), 5 - len(cell), len(pairs)]
        routing.append(prefix + route_row(cell.values()))
        traffic.append(prefix + traffic_row(list(cell.values())))
        if profile == "baseline":
            comparisons = []
            if fault != "F2":
                comparisons.append(("F2, same GR", cells[profile, "F2", version, helper]))
            if helper == "on":
                comparisons.append(("GR off, same fault", other))
            for comparison, control in comparisons:
                matched = cell.keys() & control.keys()
                primary = [sum(group[i]["routes"]["r-home"]["outcome"] == "primary" for i in matched)
                           for group in (cell, control)]
                controls.append([fault, helper, comparison, len(matched), *primary])
    return (
        table(keys + ["Home S/P/L", "Home switch", "Home stale", "Cloud S/P/L", "Cloud switch",
                      "Cloud stale", "Both", "First H/C/T/–"], routing),
        table(keys + ["Ping gap", "GET failed/total", "GET N/R/U", "GET recovery", "GET Δ", "GET gap",
                      "Report failed/total", "Report N/R/U", "Report recovery", "Report Δ", "Report gap",
                      "TCP E/C/U", "TCP Δ", "Stable F4", "Alarm", "Alarm timeout"], traffic),
        table(["Fault", "GR", "Control", "Pairs", "Home primary", "Control primary"], controls))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["replay", "collect", "tables"])
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    if args.action == "replay":
        print(json.dumps(replay_summary(args.source), indent=2))
    elif args.action == "collect":
        runs = list(collect(args.source))
        for run in runs:
            print(json.dumps(run, separators=(",", ":")))
    else:
        routing, traffic, controls = tables(read_rows(args.source))
        print("""# Local failover results

[Findings](findings.md) · [Faults and timers](matrix.md) · [Column guide and reproduction](README.md#rebuild-the-tables) · [Trial records](trials.jsonl)

Times are **median milliseconds (observations)**. A dash means no observation
or no applicable event. OK and Failed count captures. Pairs counts matched
helper on/off repetitions. Each pair appears in both GR rows.

## Route changes

S/P/L counts switches, continuous primary routes and withdrawals without
a switch. Stale counts trials with a sampled stale primary path. Both is
the first time both routers used backup. H/C/T/– counts first NOTIFICATION
senders (home, cloud, tie, none observed).
""")
        print(routing)
        print("""### Matched baseline comparisons

Both primary counts refer to home retaining the primary for all 230 s.
Each row compares the indicated fault and GR mode with its matched control.
""")
        print(controls)
        print("""## Application impact and F4 detection

N/R/U counts trials with no failed calls, recovery or no recovery by cutoff.
Recovery is measured from injection. Δ measures a fresh success after both
routers switched, relative to that switch. Gaps marked ≥ are unfinished.
TCP E/C/U counts echo, closed or unconfirmed. Without a joint switch, E
only shows an echo after fault application. Alarm times and timeouts cover
stable F4 trials only.
""")
        print(traffic, end="")


if __name__ == "__main__":
    main()
