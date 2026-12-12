"""Offline reduction for a single matrix trial. Keep all deadlines in integer ns."""
from datetime import datetime, timezone
import json
import re

from faults import check_rules, commands
from lab import ROUTERS, tunnel
from replay import (SECOND, fping_samples, read_rows, route_events, route_result,
                    verify_before)

RATES = {"get": 20, "report": 10, "probe": 2}


def load(path):
    return json.loads(path.read_text())


def ms(ns):
    return None if ns is None else round(ns / 1_000_000, 3)


def relative(ns, anchor):
    return None if ns is None or anchor is None else ms(ns - anchor)


def gap(replies, cutoff):
    """Replies include the last good warmup observation."""
    tail = cutoff - replies[-1]
    longest = max((b - a for a, b in zip(replies, replies[1:])), default=0)
    return dict(gap_ms=ms(max(longest, tail)), gap_censored=tail > longest)


def ping(rows, start, cutoff):
    samples = fping_samples(rows)
    warm = [t for t, ok in samples if t < start and ok]
    if len(warm) < 10 or len(warm) != sum(t < start for t, _ in samples) or samples[-1][0] < cutoff:
        raise ValueError("missing warmup or incomplete fping coverage")
    window = [(t, ok) for t, ok in samples if start <= t <= cutoff]
    if not window:
        raise ValueError("no fping observations")
    replies = [warm[-1]] + [t for t, ok in window if ok]
    return dict(samples=len(window), lost=sum(not ok for _, ok in window), **gap(replies, cutoff))


def joint_backup(changes):
    current = ["primary", "primary"]
    for ns, side, dev in sorted(changes, key=lambda event: event[0]):
        current[side] = dev
        if current == ["backup", "backup"]:
            return ns
    return None


def notifications(lines, peer, wall, duration):
    pattern = re.compile(r"%NOTIFICATION(?:\([^)]*\))?: sent to neighbor " + re.escape(peer) + r"\b")
    for line in lines:
        if pattern.search(line):
            stamp = datetime.strptime(line[:26], "%Y/%m/%d %H:%M:%S.%f").replace(tzinfo=timezone.utc)
            epoch = int(stamp.timestamp()) * SECOND + stamp.microsecond * 1000
            if wall <= epoch <= wall + duration:
                yield epoch


def control_stable(before, after, routes):
    """F4 needs evidence of continuing control-plane reachability on both links."""
    for node in ROUTERS:
        if routes[node]["outcome"] != "primary":
            return False
        for peer, old in before[node]["neighbors"].items():
            new = after[node]["neighbors"].get(peer, {})
            if (new.get("bgpState") != "Established" or
                    any(new.get(k) != old[k] for k in ("connectionsDropped", "connectionsEstablished"))):
                return False
        expected = {p["peer"] for p in before[node]["bfd"]}
        if expected != {p["peer"] for p in after[node]["bfd"] if p["status"] == "up"}:
            return False
    return True


def traces(out, fault, before, after):
    start, cutoff = fault["start_ns"], fault["cutoff_ns"]
    routes, changes, sent = {}, [], []
    for side, node in enumerate(ROUTERS):
        peer = tunnel(1 - side, 0)
        rows = list(read_rows(out / f"{node}-route.jsonl"))
        outcome = route_result(rows, side, start, cutoff, after[node])
        events = route_events(rows, side, start, cutoff)
        changes.extend((e["ns"], side, e["state"]) for e in events)
        backup = next((e["ns"] for e in events if e["state"] == "backup"), None)
        gr = before[node]["neighbors"][peer]["gracefulRestartInfo"]
        timer = gr.get("ipv4Unicast", {}).get("timers", {}).get("stalePathTimer")
        bgp = list(read_rows(out / f"{node}-bgp.jsonl"))
        if bgp[-1]["stopped_ns"] < cutoff:
            raise ValueError("short BGP trace")
        samples = [r for r in bgp[:-1] if start <= r["start_ns"] and r["ns"] <= cutoff]
        if not samples:
            raise ValueError("missing BGP samples")
        stale = sum(any(p.get("stale") and p["peer"]["peerId"] == peer
                        for p in r["route"].get("paths", [])) for r in samples)
        gaps = sum("error" in r["route"] or peer not in r["neighbors"] for r in samples)
        deleted = next((e["ns"] for e in events if e["state"] == "withdrawn"), None)
        restored = next((e["ns"] for e in events if e["state"] == "primary" and deleted is not None
                         and e["ns"] >= deleted), None)
        routes[node] = dict(outcome=outcome, backup_ms=relative(backup, start),
                            primary_restored_ms=relative(restored, start),
                            final=events[-1]["state"] if events else "primary",
                            withdrawals=sum(e["state"] == "withdrawn" for e in events),
                            stale_timer_s=timer, stale_samples=stale, samples=len(samples), gaps=gaps)
        messages = (out / f"{node}-frr.txt").read_text().splitlines()
        sent.extend((t, node) for t in notifications(messages, peer, fault["realtime_ns"], cutoff - start))
    first = min((t for t, _ in sent), default=None)
    routes["first_notification"] = sorted({node for t, node in sent if t == first})
    both = joint_backup(changes)
    routes["both_backup_ms"] = relative(both, start)
    return routes, both


def applications(rows, start, applied, cutoff, both):
    end = rows[-1]["next_ns"]
    base = min(r["due_ns"] for r in rows[:-1])
    if end <= cutoff or any(r["kind"] not in RATES for r in rows[:-1]):
        raise ValueError("short or unknown load stream")
    result = {}
    for kind, rate in RATES.items():
        period = SECOND // rate
        calls = sorted((r for r in rows[:-1] if r["kind"] == kind), key=lambda r: r["seq"])
        if len(calls) != len(range(base, end, period)):
            raise ValueError("missing request slots")
        for i, r in enumerate(calls):
            if (i != r["seq"] or r["due_ns"] != base + i * period or
                    not r["due_ns"] <= r["start_ns"] <= r["end_ns"] <= rows[-1]["stopped_ns"]):
                raise ValueError("inconsistent request trace")
        ok = "200" if kind == "get" else "OK"
        warm = [r for r in calls if r["end_ns"] < start]
        if len(warm) < rate or any(r["code"] != ok for r in warm):
            raise ValueError(f"{kind} warmup failed")
        window = [r for r in calls if start <= r["due_ns"] <= cutoff]
        failed = [r for r in window if r["code"] != ok]
        first = failed[0]["due_ns"] if failed else None
        last = failed[-1]["due_ns"] if failed else None
        # Count by scheduled time, including deadlines that mature after cutoff.
        # Recovery must be witnessed within the window on a fresh attempt.
        good = [r for r in window if r["code"] == ok and r["end_ns"] <= cutoff
                and r["start_ns"] >= applied and (last is None or r["due_ns"] > last)]
        recovery = min((r["end_ns"] for r in good), default=None)
        post = min((r["end_ns"] for r in good if both is not None and r["start_ns"] >= both),
                   default=None)
        data = dict(total=len(window), failed=len(failed),
                    late=sum(r["start_ns"] - r["due_ns"] >= period for r in window),
                    first_failed_ms=relative(first, start), last_failed_ms=relative(last, start),
                    recovery_ms=relative(recovery, start) if failed else None,
                    recovered=bool(good) if failed else None,
                    after_backup_ms=relative(post, both))
        # A channel can stall without reaching an RPC deadline.
        replies = [max(r["end_ns"] for r in warm)]
        replies.extend(sorted(r["end_ns"] for r in calls
                              if start <= r["end_ns"] <= cutoff and r["code"] == ok))
        data.update(gap(replies, cutoff))
        if kind == "probe":
            alarms = [r["end_ns"] for r in window if r.get("alarm") and r["end_ns"] <= cutoff]
            data["alarm_ms"] = relative(min(alarms, default=None), start)
        result[kind] = data
    return result


def tcp(rows, start, applied, cutoff, both):
    if rows[-1]["stopped_ns"] < cutoff:
        raise ValueError("short TCP stream")
    sent, echoes, closed = [], [], None
    for row in rows[:-1]:
        ns = row["ns"]
        if ns > cutoff:
            break
        if "sent" in row and row["sent"] == len(sent):
            sent.append(ns)
        elif "received" in row and row["received"] == len(echoes) < len(sent):
            echoes.append(ns)
        elif "closed" in row:
            closed = ns
        else:
            raise ValueError("invalid TCP stream")
    if len([t for t in echoes if t < start]) < 10 or (closed and closed < start):
        raise ValueError("no healthy TCP warmup")
    anchor = both if both is not None else applied
    ack = next((t for s, t in zip(sent, echoes) if s >= anchor), None)
    return dict(state="closed" if closed else ("echo" if ack else "unconfirmed"),
                closed_ms=relative(closed, start), echo_ms=relative(ack, start),
                after_backup_ms=relative(ack, both))


def analyze(out):
    spec, fault = (load(out / name) for name in ("run.json", "fault.json"))
    start, applied, cutoff = (fault[k] for k in ("start_ns", "applied_ns", "cutoff_ns"))
    if (fault["commands"] != commands(spec["fault"]) or not start <= applied <= cutoff
            or cutoff != start + spec["window_s"] * SECOND):
        raise ValueError("fault or window mismatch")
    before, after = (load(out / name) for name in ("before.json", "after.json"))
    verify_before(before, spec["profile"], spec["helper"])
    check_rules(spec["fault"], (out / "iptables.txt").read_text())
    routes, both = traces(out, fault, before, after)
    result = dict(routes=routes, injection_ms=ms(applied - start))
    if spec["fault"] == "F4":
        result["control_stable"] = control_stable(before, after, routes)
    result["fping"] = ping(read_rows(out / "client-fping.jsonl"), start, cutoff)
    result["tcp"] = tcp(list(read_rows(out / "client-tcp.jsonl")), start, applied, cutoff, both)
    result.update(applications(list(read_rows(out / "client-load.jsonl")), start, applied, cutoff, both))
    return result
