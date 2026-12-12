"""Offline checks for matched trials, missed observations and censoring."""
import unittest
from collections import Counter

from faults import FAULTS, check_rules, commands
from lab import ROUTERS
from matrix import schedule
from replay import SECOND
from results import RATES, applications, control_stable, joint_backup, notifications, ping, tcp

MS = 1_000_000


def load_rows():
    rows = []
    for kind, rate in RATES.items():
        period = SECOND // rate
        for seq, due in enumerate(range(0, 3 * SECOND, period)):
            rows.append(dict(seq=seq, due_ns=due, start_ns=due, end_ns=due + MS,
                             kind=kind, code="200" if kind == "get" else "OK"))
    return rows + [dict(next_ns=3 * SECOND, stopped_ns=6 * SECOND)]


def reduce_calls(rows):
    return applications(rows, SECOND, SECOND + MS, 2 * SECOND - 1, SECOND + 210 * MS)


class MatrixTest(unittest.TestCase):
    def test_full_schedule_and_crossover(self):
        rows = list(schedule())
        cells = Counter((r["version"], r["profile"], r["fault"], r["helper"]) for r in rows)
        self.assertEqual((len(cells), set(cells.values())), (54, {5}))
        self.assertEqual(len({r["unit"] for r in rows}), 27)
        last = {}
        for a, b in zip(rows[::2], rows[1::2]):
            self.assertEqual(a, dict(b, helper=a["helper"]))
            self.assertNotEqual(a["helper"], b["helper"])
            key = a["version"], a["profile"], a["fault"]
            self.assertNotEqual(a["helper"], last.get(key))
            last[key] = a["helper"]
            if a["profile"] == "baseline":
                self.assertEqual(a["version"], "8.4.4")
                self.assertIn(a["fault"], FAULTS[:3])

    def test_direction_and_rule_hits(self):
        self.assertEqual([c[4] for c in commands("F1a")], ["OUTPUT"])
        self.assertEqual([c[4] for c in commands("F1b")], ["INPUT"])
        self.assertTrue(all(c[4] == "FORWARD" for c in commands("F4")))
        out = "[3:12] -A OUTPUT -p udp --comment oppw-F2 -j DROP\n"
        incoming = "[4:15] -A INPUT -p udp --comment oppw-F2 -j DROP\n"
        check_rules("F2", out + incoming)
        with self.assertRaises(ValueError):
            check_rules("F2", out)
        with self.assertRaises(ValueError):
            check_rules("F2", out + incoming.replace("4:", "0:"))

    def test_both_must_use_backup_at_once(self):
        changes = [(10, 0, "backup"), (15, 0, "withdrawn"), (20, 1, "backup")]
        self.assertIsNone(joint_backup(changes))
        self.assertEqual(joint_backup([*changes, (25, 0, "backup")]), 25)

    def test_initial_collision_and_received_are_excluded(self):
        sent = " %NOTIFICATION: sent to neighbor 10.212.4.2 6/10"
        stamp = "2026/12/12 00:00:00."
        lines = [stamp + "000000" + sent, stamp + "000001" + sent.replace("sent", "received"),
                 stamp + "000002" + sent.replace(".2 ", ".6 "),
                 stamp + "000003" + sent.replace("ION:", "ION(Hard Reset):"),
                 stamp + "000004" + sent, stamp + "000005" + sent]
        wall = 1797033600 * SECOND
        self.assertEqual(list(notifications(lines, "10.212.4.2", wall + 1000, 3000)),
                         [wall + 3000, wall + 4000])

    def test_no_control_plane_claim_after_flap(self):
        state = {"neighbors": {"peer": dict(bgpState="Established", connectionsDropped=0,
                                             connectionsEstablished=1)}, "bfd": []}
        before = dict.fromkeys(ROUTERS, state)
        routes = dict.fromkeys(ROUTERS, {"outcome": "primary"})
        self.assertTrue(control_stable(before, before, routes))
        after = {**before, "r-home": dict(state, neighbors={"peer": dict(state["neighbors"]["peer"],
                                                                         connectionsDropped=1)})}
        self.assertFalse(control_stable(before, after, routes))

    def test_late_completion_does_not_move_failure_or_hide_next_success(self):
        rows = load_rows()
        rows[21].update(code="transport_error", end_ns=4 * SECOND)
        # The following GET returns before the timeout. Attribute by arrival.
        rows[22].update(end_ns=SECOND + 400 * MS)
        rows[21], rows[22] = rows[22], rows[21]
        app = reduce_calls(rows)
        self.assertEqual((app["get"]["total"], app["get"]["failed"]), (20, 1))
        self.assertEqual(app["get"]["first_failed_ms"], 50)
        self.assertEqual(app["get"]["recovery_ms"], 151)
        self.assertEqual(app["get"]["after_backup_ms"], 41)
        self.assertIsNone(app["report"]["recovery_ms"])

    def test_rpc_stall_without_error(self):
        rows = load_rows()
        for row in rows[:-1]:
            if row["kind"] == "report" and 10 <= row["seq"] <= 19:
                row.update(end_ns=2 * SECOND + MS)
        report = reduce_calls(rows)["report"]
        self.assertEqual(report["failed"], 0)
        self.assertTrue(report["gap_censored"])
        self.assertGreater(report["gap_ms"], 1000)

    def test_batched_netlink_changes_stay_in_stream_order(self):
        changes = [(10, 0, "withdrawn"), (10, 0, "backup"), (12, 1, "backup")]
        self.assertEqual(joint_backup(changes), 12)

    def test_missing_or_duplicate_slot_rejected(self):
        rows = load_rows()
        with self.assertRaises(ValueError):
            reduce_calls(rows[:23] + rows[24:])
        rows[23] = rows[22]
        with self.assertRaises(ValueError):
            reduce_calls(rows)

    def test_last_report_expires_outside_window(self):
        rows = load_rows()
        for row in rows[:-1]:
            if row["kind"] == "report" and row["seq"] == 19:
                row.update(code="DeadlineExceeded", end_ns=4 * SECOND)
        report = reduce_calls(rows)["report"]
        self.assertEqual(report["failed"], 1)
        self.assertFalse(report["recovered"])
        self.assertIsNone(report["after_backup_ms"])

    def test_fping_tail_is_lower_bound(self):
        rows = [dict(ns=i * 100 * MS, line=f"x : [{i}], " +
                     ("64 bytes, 0.1 ms (0% loss)" if i < 10 else "timed out (loss)"))
                for i in range(21)]
        data = ping(rows, SECOND, 2 * SECOND)
        self.assertEqual(data["lost"], 11)
        self.assertTrue(data["gap_censored"])
        self.assertEqual(data["gap_ms"], 1100)

    def test_buffered_old_echo_is_not_survival(self):
        rows = [r for i in range(10) for r in (dict(ns=i * MS, sent=i), dict(ns=i * MS, received=i))]
        rows.extend([dict(ns=15 * MS, sent=10), dict(ns=25 * MS, received=10)])
        def read():
            return tcp(rows + [dict(stopped_ns=50 * MS)], 11 * MS, 12 * MS, 40 * MS, 20 * MS)
        self.assertEqual(read()["state"], "unconfirmed")
        rows.extend([dict(ns=30 * MS, sent=11), dict(ns=34 * MS, received=11)])
        self.assertEqual(read()["after_backup_ms"], 14)
        rows.append(dict(ns=35 * MS, closed="EOF"))
        self.assertEqual(read()["state"], "closed")


if __name__ == "__main__":
    unittest.main()
