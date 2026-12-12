#!/usr/bin/env python3
"""Collect fresh, paired local failover trials. Times come from CLOCK_MONOTONIC."""
import argparse
import os
from pathlib import Path
import signal
import time
import traceback

from faults import FAULTS, commands
from lab import IMAGES, Lab, ROUTERS, down, resources
from replay import SECOND, WINDOW, inject, observers, snapshot, verify_before, write
from results import analyze

WINDOWS = {"tuned": 30, "bfd": 30, "baseline": WINDOW}


def schedule():
    """Group each version and helper crossover into the same reserved window."""
    for profile in WINDOWS:
        versions = list(IMAGES)
        faults = FAULTS
        if profile == "baseline":
            versions, faults = versions[:1], FAULTS[:3]
        for index, fault in enumerate(faults):
            for rep in range(1, 6):
                unit = profile + "-" + fault
                if profile != "baseline":
                    unit += "-a" if rep <= 3 else "-b"
                for version in (versions if (rep + index) % 2 else versions[::-1]):
                    order = ("on", "off") if (rep + versions.index(version) + index) % 2 else ("off", "on")
                    for helper in order:
                        yield dict(unit=unit, fault=fault, rep=rep, version=version,
                                   profile=profile, helper=helper)


def record(lab, out, spec, duration):
    fault, profile = spec["fault"], spec["profile"]
    with observers(lab, out, traffic=True) as jobs:
        time.sleep(3)
        before = snapshot(lab)
        write(out / "before.json", before)
        verify_before(before, profile, spec["helper"])
        if any(p.poll() is not None for p in jobs):
            raise RuntimeError("observer failed before fault")
        event = inject(lab, commands(fault))
        cutoff = event["start_ns"] + duration * SECOND
        write(out / "fault.json", dict(event, cutoff_ns=cutoff))
        time.sleep(max(0, (cutoff - time.monotonic_ns()) / SECOND))
        stopped = "r-home" if fault == "F3a" else None
        after = snapshot(lab, stopped=stopped)
        write(out / "after.json", after)
        rules = lab.execute("r-home", "iptables-save", "-c", "-t", "filter")
        (out / "iptables.txt").write_text(rules + "\n")
        for node in ROUTERS:
            log = lab.execute(node, "cat", "/var/log/frr/lab.log")
            (out / f"{node}-frr.txt").write_text(log + "\n")


def trial(out, spec, smoke=False):
    if not smoke and not os.getenv("OP_MEASURE_CPUS"):
        raise ValueError("a reserved measurement window is required")
    if resources("container") or resources("network"):
        raise RuntimeError("lab already exists")
    out.mkdir(parents=True, exist_ok=False)
    duration = (12 if spec["fault"] == "F3b" else 6) if smoke else WINDOWS[spec["profile"]]
    info = dict(spec, smoke=smoke, window_s=duration, kernel=os.uname().release,
                cpus=os.getenv("OP_MEASURE_CPUS") or os.getenv("OP_DEV_CPUS_NOW") or os.getenv("LAB_CPUS"),
                status="incomplete")
    write(out / "run.json", info)
    lab = Lab()
    try:
        try:
            lab.create(spec["version"], load=True)
            lab.wireguard()
            lab.start_routing(spec["profile"], spec["helper"])
            lab.check(spec["profile"])
            record(lab, out, spec, duration)
        finally:
            down()
        result = analyze(out)
    except BaseException as exc:
        write(out / "run.json", dict(info, status="failed", error=type(exc).__name__))
        raise
    write(out / "run.json", dict(info, status="complete", result=result))
    print(out.name, "capture complete", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    smoke = sub.add_parser("smoke")
    smoke.add_argument("fault", choices=FAULTS)
    smoke.add_argument("--version", choices=IMAGES, default="10.7.1")
    smoke.add_argument("--profile", choices=WINDOWS, default="bfd")
    smoke.add_argument("--helper", choices=("on", "off"), default="off")
    smoke.add_argument("--out", type=Path, required=True)
    run = sub.add_parser("unit")
    run.add_argument("unit", choices=sorted({s["unit"] for s in schedule()}))
    run.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    def interrupt(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, interrupt)
    if args.action == "list":
        for s in schedule():
            print(s["unit"], s["rep"], s["version"], s["helper"])
        return
    if args.action == "smoke":
        trial(args.out, dict(fault=args.fault, version=args.version, profile=args.profile,
                             helper=args.helper, rep=0, unit="smoke"), True)
        return
    if not os.getenv("OP_MEASURE_CPUS"):
        parser.error("a reserved measurement window is required")
    args.out.mkdir(parents=True, exist_ok=False)
    trials = [s for s in schedule() if s["unit"] == args.unit]
    write(args.out / "order.json", trials)
    failed = 0
    for i, spec in enumerate(trials):
        directory = args.out / f"{i+1:02d}"
        try:
            trial(directory, spec)
        except Exception:
            # Preserve a capture failure in its assigned slot. Do not retry until
            # successful or skip the rest of a pair. Interrupts abort the unit.
            if not (directory / "run.json").exists() or resources("container") or resources("network"):
                raise
            traceback.print_exc()
            failed += 1
    if failed:
        raise SystemExit(f"{failed} failed captures, see the individual run records")


if __name__ == "__main__":
    main()
