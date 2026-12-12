"""Offline table fixtures only. No containers or clocks."""
import unittest
from copy import deepcopy

from matrix import schedule, WINDOWS
from summarize import tables


def fixture():
    side = dict(outcome="primary", backup_ms=None, stale_samples=0)
    routes = {"r-home": side, "r-cloud": side, "both_backup_ms": None, "first_notification": []}
    outage = dict(gap_ms=100, gap_censored=True, failed=2, total=2, recovered=False,
                  recovery_ms=None, after_backup_ms=None)
    result = dict(routes=routes, fping=outage, get=outage, report=outage,
                  tcp=dict(state="unconfirmed", after_backup_ms=None))
    for spec in schedule():
        run = dict(spec, status="complete", smoke=False, window_s=WINDOWS[spec["profile"]])
        if spec["unit"] == "baseline-F1a" and spec["helper"] == "on" and spec["rep"] == 1:
            yield dict(run, status="failed", error="ValueError")
            continue
        data = deepcopy(result)
        if spec["fault"] == "F4":
            data.update(control_stable=spec["rep"] != 1,
                        probe=dict(alarm_ms=None if spec["rep"] == 2 else 10))
        yield dict(run, result=data)


class SummaryTest(unittest.TestCase):
    def test_pairs_and_timeouts(self):
        routing, traffic, matched = tables(fixture())
        self.assertEqual(len(routing.splitlines()), 56)
        self.assertEqual(len(traffic.splitlines()), 56)
        self.assertIn("| baseline | F1a | 8.4.4 | on | 4 | 1 | 4 | 0/4/0 | — |", routing)
        self.assertIn("| F1a | on | F2, same GR | 4 | 4 | 4 |", matched)
        self.assertIn("| F1a | on | GR off, same fault | 4 | 4 | 4 |", matched)
        self.assertIn("| — / ≥100.000 (4) | 8/8 | 0/0/4 | — | — |", traffic)
        self.assertEqual(traffic.count("| 4 | 10.000 (3) | 1 |"), 8)

    def test_incomplete_duplicate_and_smoke_rejected(self):
        runs = list(fixture())
        for invalid in (runs[:-1], [runs[0], *runs], [dict(runs[0], smoke=True), *runs[1:]]):
            with self.assertRaises(ValueError):
                tables(invalid)
