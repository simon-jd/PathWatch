"""Synthetic UNIT fixtures only; never evidence of an actual benchmark."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tworegion_nodelay as tn  # noqa: E402


def cell(root, rate, mode, rnd, run_status):
    d = root / f"h2-r{rnd}-{rate}-{mode}"
    d.mkdir()
    (d / "result.json").write_text(json.dumps({
        "rate": rate, "mode": mode, "round": rnd, "status": run_status,
        "latency": {"p50_us_bounds": [100000, 100127], "p99_us_bounds": [110000, 110127],
                    "p999_us_bounds": [120000, 120127]},
        "counts": {"failed": 0, "errored": 0, "timeout": 0},
        "cpu_us_per_completed": 50.0, "achieved_rps": 999.0, "configured_window_rps": 1000.0}))


class SummaryProvenanceTests(unittest.TestCase):
    def fixture(self, root):
        (root / "manifest.json").write_text(json.dumps({
            "git_sha": "runsha", "measured_cells": 1,
            "parameters": {"rates": [1000], "rounds": 1, "duration_s": 120}}))
        cell(root, 1000, "nodelay", 0, "measured")
        cell(root, 1000, "nagle", 0, "duration_invalid")

    def test_reanalysis_names_its_code_and_the_cells_whose_status_changed(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.fixture(root)
            with mock.patch.object(tn, "evaluate", return_value={"status": "measured"}), \
                    mock.patch("builtins.print"):
                self.assertTrue(tn.summarize(root))
            s = json.loads((root / "summary.json").read_text())
            self.assertEqual(s["measured"], 2)
            self.assertEqual(s["run_measured_cells"], 1)
            self.assertEqual(s["run_git_sha"], "runsha")
            self.assertEqual(s["status_changed_since_run"],
                             {"h2-r0-1000-nagle": {"run": "duration_invalid", "analysis": "measured"}})
            want = hashlib.sha256((tn.ROOT / "bench/analyze.py").read_bytes()).hexdigest()
            self.assertEqual(s["analysis"]["sha256"]["bench/analyze.py"], want)
            self.assertIn("tworegion_nodelay.py", " ".join(s["analysis"]["sha256"]))
            md = (root / "summary.md").read_text()
            self.assertIn("n = 1 rounds x 120 s per (rate, mode) group, 2 cells", md)
            self.assertIn(f"bench/analyze.py sha256 {want}", md)
            self.assertIn("run: git runsha, 1 cells measured at run time", md)
            self.assertIn("- h2-r0-1000-nagle: run duration_invalid, analysis measured", md)
            # the run-time files are never rewritten
            r = json.loads((root / "h2-r0-1000-nagle" / "result.json").read_text())
            self.assertEqual(r["status"], "duration_invalid")

    def test_no_status_section_when_the_analysis_agrees_with_the_run(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.fixture(root)
            with mock.patch.object(tn, "evaluate", side_effect=lambda d, r: {"status": r["status"]}), \
                    mock.patch("builtins.print"):
                self.assertFalse(tn.summarize(root))
            s = json.loads((root / "summary.json").read_text())
            self.assertEqual(s["status_changed_since_run"], {})
            self.assertNotIn("differs from the run-time status", (root / "summary.md").read_text())

    def test_provenance_without_git_still_hashes_the_files(self):
        with mock.patch.object(tn.subprocess, "check_output", side_effect=OSError("no git")):
            p = tn.provenance()
        self.assertIsNone(p["git_sha"])
        self.assertIsNone(p["git_dirty_bench_lab"])
        self.assertEqual(set(p["sha256"]), set(tn.ANALYSIS_FILES))


if __name__ == "__main__":
    unittest.main()
