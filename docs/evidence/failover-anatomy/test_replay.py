"""Offline replay checks. Run in this directory with python3 -m unittest test_replay."""
import unittest
from pathlib import Path

from replay import fping_samples, read_rows, route_result

BACKUP = "10.212.3.0/29 nhid 15 via 10.212.4.6 dev pw-wg1 proto bgp metric 20"
PRIMARY = "10.212.3.0/29 nhid 12 via 10.212.4.2 dev pw-wg0 proto bgp metric 20"


def classify(events, dev):
    rows = [{"ns": ns, "line": line} for ns, line in events] + [{"stopped_ns": 300}]
    final = {"kernel": [{"dev": dev}] if dev else [], "end_ns": 270}
    return route_result(rows, 0, 10, 240, final)


class ReplayTest(unittest.TestCase):
    def test_inclusive_deadline_and_late_snapshot(self):
        self.assertEqual(classify([(240, BACKUP)], "pw-wg1"), "switched")
        self.assertEqual(classify([(241, BACKUP)], "pw-wg1"), "primary")

    def test_transient_switch_counts(self):
        self.assertEqual(classify([(20, BACKUP), (25, PRIMARY)], "pw-wg0"), "switched")

    def test_deleted_route_is_not_an_install(self):
        self.assertEqual(classify([(15, "Deleted " + PRIMARY)], None),
                         "no_backup_with_route_loss")

    def test_other_prefix_and_pre_injection_data_ignored(self):
        self.assertEqual(classify([(3, BACKUP), (17, BACKUP.replace(".3.0/29", ".2.0/29"))],
                                  "pw-wg0"), "primary")

    def test_missing_event_is_not_a_timeout(self):
        with self.assertRaises(ValueError):
            classify([], "pw-wg1")
        with self.assertRaises(ValueError):
            classify([(30, "netlink error: No buffer space available")], "pw-wg0")

    def test_wrong_gateway_is_not_a_switch(self):
        with self.assertRaises(ValueError):
            classify([(15, BACKUP.replace(".4.6 ", ".4.2 "))], "pw-wg1")

    def test_archived_fping(self):
        path = (Path(__file__).parent / "../raw/task-03-azure/cloud-failover"
                / "run-ppi84rri/baseline-1/fping.jsonl")
        rows = [{"ns": r["monotonic_ns"], "line": r["line"]} for r in read_rows(path)]
        samples = fping_samples(rows)
        self.assertEqual(len(samples), 2324)
        self.assertEqual(sum(not ok for _, ok in samples), 2303)
        with self.assertRaises(ValueError):
            fping_samples(rows[:10] + rows[11:])
        with self.assertRaises(ValueError):
            fping_samples(rows[:10] + rows[9:])


if __name__ == "__main__":
    unittest.main()
