#!/usr/bin/env python3
"""Turn drill_agent.py raw output into per-cut times and a p50/p95/max table.

  analyze_drill.py <run-dir> [<run-dir> ...] --out <dir> [--manifest FILE]
      writes summary.json + summary.md; the manifest defaults to <first run's parent>/manifest.json

t0 = t_cut_applied (the iptables/ip call has returned, so the cut is certainly in place;
t_cut_start is up to `apply_ms` earlier and is reported per cut). Milliseconds after t0:
  bfd_detect_ms     first FRR "state-change ... peer:<primary> ... -> down" log line
                    (FRR's microsecond stamp; receipt stamp if unparsable or > 2 s off)
  bfd_poll_ms       cross-check: first 50 ms vtysh poll with the primary peer not "up"
  bgp_down_ms       bgpd ADJCHANGE "Down" for the primary neighbour
  route_switch_ms   first `ip monitor route` event after t0 with <dst> via the backup tunnel;
                    falls back to the 20 ms `ip route get` poll if the monitor had none
Difference and durations (not anchored at t0):
  bgp_after_bfd_ms  route_switch_ms - bfd_detect_ms (BGP/zebra share of the convergence)
  outage_gap_ms     receive gap around the longest run of lost probes (last reply before the
                    loss -> first reply after it): what an application sees
  outage_loss_ms    lost probes x probe interval
Percentiles are nearest-rank (p = value at rank ceil(p*n)); with n < 20, p95 equals max.
summary.md also carries the lab/sample-size statement, the path-diversity limitation, one row
per cut, and the BFD profile check of bfd-peers-{a,b}[-before].json where pw-drill.sh saved them.
"""

import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_bfd  # noqa: E402

PRIMARY_PEER, BACKUP_IF = "10.255.0.2", "pw-wg1"
FRR_TS = re.compile(r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)")
IP_TS = re.compile(r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)\]\s*")
METRICS = [
    "bfd_detect_ms",
    "bfd_poll_ms",
    "bgp_down_ms",
    "route_switch_ms",
    "bgp_after_bfd_ms",
    "outage_gap_ms",
    "outage_loss_ms",
]
FROM_T0 = ["bfd_detect_ms", "bfd_poll_ms", "bgp_down_ms", "route_switch_ms"]
CUT_COLUMNS = ["i", "apply_ms", "bfd_detect_ms", "bfd_stamp", "bfd_poll_ms", "bgp_down_ms", "route_switch_ms",
               "route_source", "bgp_after_bfd_ms", "lost", "outage_gap_ms", "outage_loss_ms", "recovered",
               "steady_primary_s"]
BFD_FILES = {"bfd-peers-a-before.json": "a", "bfd-peers-b-before.json": "b", "bfd-peers-a.json": "a",
             "bfd-peers-b.json": "b"}  # saved by pw-drill.sh: before the first cut and after the run


def read_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def stamp(text, fmt, recv, tolerance=2.0):
    """Source timestamp (UTC on the VMs) if parseable and plausible, else receipt time."""
    try:
        t = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return recv, "receipt"
    return (t, "source") if abs(t - recv) <= tolerance else (recv, "receipt")


def frr_events(rows, peer):
    out = []
    for r in rows:
        line = r["line"]
        m = FRR_TS.match(line)
        t, src = stamp(m[1] if m else None, "%Y/%m/%d %H:%M:%S.%f", r["recv"])
        kind = None
        if "state-change" in line and f"peer:{peer}" in line and re.search(r"->\s*down", line):
            kind = "bfd_down"
        elif "ADJCHANGE" in line and re.search(rf"neighbor {re.escape(peer)}\b", line) and "Down" in line:
            kind = "bgp_down"
        if kind:
            out.append({"t": t, "kind": kind, "stamp": src})
    return out


def route_events(rows, dst):
    out = []
    for r in rows:
        line = r["line"]
        m = IP_TS.match(line)
        t, src = stamp(m[1] if m else None, "%Y-%m-%dT%H:%M:%S.%f", r["recv"])
        body = line[m.end():] if m else line
        if body.startswith(dst + " ") and f"dev {BACKUP_IF}" in body:
            out.append({"t": t, "stamp": src})
    return out


def first_after(events, t0, until, kind=None):
    for e in sorted(events, key=lambda e: e["t"]):
        if t0 <= e["t"] <= until and (kind is None or e.get("kind") == kind):
            return e
    return None


def probe_outage(probes, t0, until, interval):
    """Longest run of consecutive lost probes sent in [t0 - 2 s, until]."""
    window = [p for p in probes if t0 - 2.0 <= p["t_send"] <= until]
    best, run = None, []
    for p in window + [None]:
        if p is not None and p["t_recv"] is None:
            run.append(p)
            continue
        if run and (best is None or len(run) > len(best["run"])):
            best = {"run": run, "next": p}
        run = []
    if best is None:
        return {"lost": 0, "outage_gap_ms": 0.0, "outage_loss_ms": 0.0, "recovered": True}
    first_seq = best["run"][0]["seq"]
    before = [p for p in probes if p["seq"] < first_seq and p["t_recv"] is not None]
    after = best["next"]
    gap = None
    if before and after is not None:
        gap = (after["t_recv"] - max(b["t_recv"] for b in before[-50:])) * 1000
    return {
        "lost": len(best["run"]),
        "outage_gap_ms": gap,
        "outage_loss_ms": len(best["run"]) * interval * 1000,
        "recovered": after is not None,
    }


def load_probes(path):
    probes = []
    with open(path) as f:
        for row in csv.DictReader(f):
            probes.append(
                {
                    "seq": int(row["seq"]),
                    "t_send": float(row["t_send"]),
                    "t_recv": float(row["t_recv"]) if row["t_recv"] else None,
                }
            )
    return probes


def analyze_run(d):
    d = Path(d)
    meta = json.loads((d / "meta.json").read_text())
    params = meta["params"]
    peer = params.get("peers", PRIMARY_PEER).split(",")[0]
    frr = frr_events(read_jsonl(d / "frr-log.jsonl"), peer)
    routes = route_events(read_jsonl(d / "route-monitor.jsonl"), params["dst"])
    polls = [{"t": r["t"]} for r in read_jsonl(d / "route-poll.jsonl") if r.get("dev") == BACKUP_IF]
    bfd_poll = [
        {"t": r["t"]} for r in read_jsonl(d / "bfd-poll.jsonl") if r["peers"].get(peer, "up") != "up"
    ]
    probes = load_probes(d / "probe.csv")
    cuts = []
    for c in meta["cuts"]:
        t0, until = c["t_cut_applied"], c["t_restore_start"]
        ms = lambda e: None if e is None else round((e["t"] - t0) * 1000, 3)
        bfd = first_after(frr, t0, until, "bfd_down")
        route = first_after(routes, t0, until)
        route_src = "monitor"
        if route is None:
            route, route_src = first_after(polls, t0, until), "poll"
        row = {
            "i": c["i"],
            "apply_ms": round((c["t_cut_applied"] - c["t_cut_start"]) * 1000, 3),
            "bfd_detect_ms": ms(bfd),
            "bfd_stamp": bfd and bfd["stamp"],
            "bfd_poll_ms": ms(first_after(bfd_poll, t0, until)),
            "bgp_down_ms": ms(first_after(frr, t0, until, "bgp_down")),
            "route_switch_ms": ms(route),
            "route_source": route_src if route else None,
            "route_dev_end_of_hold": c.get("route_dev_end_of_hold"),
            # seconds on the primary route when the gate passed (absent in runs before the gate fix)
            "steady_primary_s": (c.get("steady_before") or {}).get("primary_since_s"),
        }
        row["bgp_after_bfd_ms"] = (
            round(row["route_switch_ms"] - row["bfd_detect_ms"], 3)
            if row["route_switch_ms"] is not None and row["bfd_detect_ms"] is not None
            else None
        )
        row.update(probe_outage(probes, t0, until, params["probe_ms"] / 1000))
        cuts.append(row)
    return {"dir": d.name, "profile": params["profile"], "mode": params["mode"], "params": params, "cuts": cuts,
            "bfd_profile_check": bfd_profile_check(d, params["profile"]),
            # pw-drill.sh writes PARTIAL when it failed during this run
            "partial": (d / "PARTIAL").exists(), "restore_error": meta.get("restore_error")}


def bfd_profile_check(d, profile):
    """{file: [problems]} for each saved BFD JSON (empty list = matches the profile)."""
    out = {}
    for name, site in BFD_FILES.items():
        path = d / name
        if not path.exists():
            continue
        try:
            peers = json.loads(path.read_text())
        except ValueError as e:
            out[name] = [f"unreadable: {e}"]
            continue
        if profile not in check_bfd.BFD_PROFILES:
            out[name] = [f"unknown profile {profile}"]
            continue
        out[name] = check_bfd.problems(peers if isinstance(peers, list) else [], profile, site)
    return out


def nearest_rank(values, p):
    s = sorted(values)
    return s[max(0, math.ceil(p * len(s)) - 1)]


def stats(values):
    v = [x for x in values if x is not None]
    if not v:
        return {"n": 0}
    return {
        "n": len(v),
        "min": round(min(v), 3),
        "p50": round(nearest_rank(v, 0.50), 3),
        "p95": round(nearest_rank(v, 0.95), 3),
        "max": round(max(v), 3),
        "mean": round(sum(v) / len(v), 3),
    }


def summarize(runs):
    groups = {}
    for r in runs:
        groups.setdefault(f"{r['profile']}/{r['mode']}", []).extend(r["cuts"])
    summary = {}
    for key, cuts in groups.items():
        summary[key] = {
            "cuts": len(cuts),
            "missing": {m: sum(c[m] is None for c in cuts) for m in METRICS},
            "not_recovered": sum(not c["recovered"] for c in cuts),
            "metrics": {m: stats([c[m] for c in cuts]) for m in METRICS},
        }
    return summary


def header(summary, manifest):
    """Lab/sample-size statement and the path-diversity limitation (the evidence README rules)."""
    if manifest:
        sites = manifest.get("sites", {})
        where = "; ".join(f"site {s}: {v.get('vm_size')} in {v.get('location')}" for s, v in sorted(sites.items()))
    else:
        where = "sites: manifest.json not found next to the runs"
    sizes = ", ".join(f"{k}: {s['cuts']} cuts" for k, s in summary.items())
    return [
        "Lab drill on two Azure VMs, not a production measurement. " + where + ".",
        f"Sample size per BFD profile/cut mode: {sizes}. All events are timed on one clock (site a).",
        "Both WireGuard paths run between the same two VMs: they share the VM, NIC, host and Azure backbone "
        "and differ only in public IP, private IP and UDP port (separate 5-tuples), so they are not "
        "physically diverse paths.",
        "Network security groups: besides SSH from the operator's /32, each site accepts inbound traffic "
        "only from the peer site's two public IPs (UDP 51820/51821, ICMP; TCP 18443 on site b from site "
        "a's path-1 address); everything else is denied. The tunnels need these rules.",
        "",
    ]


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def markdown(summary, runs=(), manifest=None):
    lines = header(summary, manifest) if runs else []
    for key, s in summary.items():
        missing = ", ".join(f"{m} {n}" for m, n in s["missing"].items() if n) or "none"
        lines += [
            f"### {key}: {s['cuts']} cuts ({s['not_recovered']} without recovery before restore)",
            "",
            "| metric (ms) | n | p50 | p95 | max | min |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for m, st in s["metrics"].items():
            if st["n"]:
                lines.append(f"| {m} | {st['n']} | {st['p50']} | {st['p95']} | {st['max']} | {st['min']} |")
            else:
                lines.append(f"| {m} | 0 | - | - | - | - |")
        lines += ["", f"Missing values (cuts without the event): {missing}.", ""]
        for r in runs:
            if f"{r['profile']}/{r['mode']}" != key:
                continue
            checks = r.get("bfd_profile_check") or {}
            if checks:
                state = "; ".join(f"{f}: {'matches' if not p else ', '.join(p)}" for f, p in checks.items())
            else:
                state = "no bfd-peers JSON saved with this run"
            flags = "".join([" PARTIAL (pw-drill.sh failed during this run)" if r.get("partial") else "",
                             f" restore_error: {r['restore_error']}" if r.get("restore_error") else ""])
            lines += [f"Run {r['dir']}{flags}, BFD profile check ({r['profile']}): {state}.", "",
                      "| " + " | ".join(CUT_COLUMNS) + " |", "|" + "---:|" * len(CUT_COLUMNS)]
            for c in r["cuts"]:
                lines.append("| " + " | ".join(fmt(c.get(col)) for col in CUT_COLUMNS) + " |")
            lines.append("")
    lines += [
        "Nearest-rank percentiles; with n < 20 the p95 is the maximum.",
        f"Milliseconds after t0 (the cut is in place): {', '.join(FROM_T0)}. bgp_after_bfd_ms is "
        "route_switch_ms - bfd_detect_ms; outage_gap_ms (receive gap around the longest run of lost "
        "probes) and outage_loss_ms (lost probes x probe interval) are durations, not times after t0. "
        "apply_ms: cut command start to return; steady_primary_s: seconds on the primary route when "
        "the pre-cut gate passed (- in runs recorded before that was logged).",
    ]
    return "\n".join(lines) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("runs", nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--manifest", help="default: <first run's parent>/manifest.json if present")
    a = p.parse_args()
    dirs = [d for d in a.runs if (Path(d) / "meta.json").exists()]
    for d in sorted(set(a.runs) - set(dirs)):
        print(f"skipped {d}: no meta.json (the agent did not finish writing it)", file=sys.stderr)
    if not dirs:
        raise SystemExit("no run directory with meta.json")
    runs = [analyze_run(d) for d in dirs]
    summary = summarize(runs)
    mpath = Path(a.manifest) if a.manifest else Path(dirs[0]).resolve().parent / "manifest.json"
    manifest = json.loads(mpath.read_text()) if mpath.exists() else None
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    text = markdown(summary, runs, manifest)
    (out / "summary.json").write_text(json.dumps({"summary": summary, "runs": runs}, indent=2) + "\n")
    (out / "summary.md").write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
