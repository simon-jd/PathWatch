"""Offline self-test of the two-region lab tooling: drill analysis on synthetic raw output,
the drill agent's steady-state gate and shutdown, config rendering (no private key, distinct
ports/endpoints), evidence scrubbing and the TCP_NODELAY A/B summary."""

import importlib.util
import json
import os
import signal
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timezone
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, "..", "tworegion", name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


analyze = load("analyze_drill")
config = load("tworegion_config")
scrub = load("scrub")
check_bfd = load("check_bfd")

# Documentation addresses only (RFC 5737); never real lab addresses.
OUTPUTS = {
    "site_a": {"value": {"public_ips": ["192.0.2.10", "192.0.2.11"], "private_ips": ["10.10.1.4", "10.10.1.5"],
                         "gateway": "10.10.1.1", "prefix_length": 27}},
    "site_b": {"value": {"public_ips": ["198.51.100.20", "198.51.100.21"], "private_ips": ["10.20.1.4", "10.20.1.5"],
                         "gateway": "10.20.1.1", "prefix_length": 27}},
}
PUBKEYS = {s: {"pw-wg0": f"PUB{s}0" + "A" * 39 + "=", "pw-wg1": f"PUB{s}1" + "A" * 39 + "="} for s in "ab"}

BASE = 1_800_000_000.0  # fixed epoch for the synthetic run
INTERVAL = 0.01
# Per cut i: BFD log at 850+10i ms, ADJCHANGE 2 ms later, route switch at 900+10i ms,
# probes lost from t0 until 950+10i ms.
CUTS = 10


def frr_stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y/%m/%d %H:%M:%S.%f")


def ip_stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("[%Y-%m-%dT%H:%M:%S.%f]")


def synthetic_run(d):
    d.mkdir()
    cuts, frr, routes, polls, bfd = [], [], [], [], []
    for i in range(CUTS):
        t0 = BASE + 60 * i
        cuts.append({"i": i, "t_cut_start": t0 - 0.004, "t_cut_applied": t0, "t_restore_start": t0 + 8,
                     "t_restore_applied": t0 + 8.003, "route_dev_end_of_hold": "pw-wg1"})
        tb = t0 + (850 + 10 * i) / 1000
        frr.append({"recv": tb + 0.001, "line": f"{frr_stamp(tb)} BFD: [ABCDE-FGHIJ] state-change: [mhop:no "
                    f"peer:10.255.0.2 local:10.255.0.1 vrf:default ifname:pw-wg0] up -> down reason:control-expired"})
        frr.append({"recv": tb + 0.003, "line": f"{frr_stamp(tb + 0.002)} BGP: [M7Q4P-46WDR] %ADJCHANGE: neighbor "
                    f"10.255.0.2(Unknown) in vrf default Down BFD down received"})
        # Unrelated noise: the backup peer and an older route event must be ignored.
        frr.append({"recv": tb, "line": f"{frr_stamp(tb)} BFD: state-change: [mhop:no peer:10.255.0.6] init -> up"})
        tr = t0 + (900 + 10 * i) / 1000
        routes.append({"recv": t0 - 5, "line": f"{ip_stamp(t0 - 5)} 10.20.255.1 nhid 20 via 10.255.0.2 dev pw-wg0 proto bgp metric 20"})
        routes.append({"recv": tr + 0.0005, "line": f"{ip_stamp(tr)} 10.20.255.1 nhid 21 via 10.255.0.6 dev pw-wg1 proto bgp metric 20"})
        polls.append({"t": tr + 0.015, "dev": "pw-wg1"})
        bfd.append({"t": tb + 0.03, "peers": {"10.255.0.2": "down", "10.255.0.6": "up"}})
    meta = {"params": {"profile": "pw-300x3", "mode": "iptables", "probe_ms": 10.0, "dst": "10.20.255.1",
                       "peers": "10.255.0.2,10.255.0.6"}, "cuts": cuts}
    (d / "meta.json").write_text(json.dumps(meta))
    for name, rows in [("frr-log", frr), ("route-monitor", routes), ("route-poll", polls), ("bfd-poll", bfd)]:
        (d / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    lines = ["seq,t_send,t_recv"]
    seq = 0
    t = BASE - 3
    while t < BASE + 60 * CUTS:
        i = int((t - BASE) // 60) if t >= BASE else -1
        t0 = BASE + 60 * i
        lost = i >= 0 and t0 <= t < t0 + (950 + 10 * i) / 1000
        lines.append(f"{seq},{t:.6f}," + ("" if lost else f"{t + 0.15:.6f}"))
        seq += 1
        t += INTERVAL
    (d / "probe.csv").write_text("\n".join(lines) + "\n")


class DrillAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        run = Path(cls.tmp.name) / "run"
        synthetic_run(run)
        cls.result = analyze.analyze_run(run)
        cls.summary = analyze.summarize([cls.result])["pw-300x3/iptables"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_cut_has_every_metric(self):
        self.assertEqual(self.summary["cuts"], CUTS)
        self.assertEqual(self.summary["not_recovered"], 0)
        self.assertTrue(all(v == 0 for v in self.summary["missing"].values()), self.summary["missing"])

    def test_bfd_detect_uses_frr_microsecond_stamp(self):
        for c in self.result["cuts"]:
            self.assertAlmostEqual(c["bfd_detect_ms"], 850 + 10 * c["i"], places=2)
            self.assertEqual(c["bfd_stamp"], "source")
            self.assertAlmostEqual(c["bgp_down_ms"], 852 + 10 * c["i"], places=2)

    def test_route_switch_ignores_pre_cut_and_primary_events(self):
        for c in self.result["cuts"]:
            self.assertAlmostEqual(c["route_switch_ms"], 900 + 10 * c["i"], places=2)
            self.assertEqual(c["route_source"], "monitor")
            self.assertAlmostEqual(c["bgp_after_bfd_ms"], 50, places=2)

    def test_probe_outage(self):
        for c in self.result["cuts"]:
            expected = 950 + 10 * c["i"]
            self.assertAlmostEqual(c["outage_loss_ms"], expected, delta=10.01)
            self.assertAlmostEqual(c["outage_gap_ms"], expected + 10, delta=10.01)

    def test_nearest_rank_percentiles(self):
        st = self.summary["metrics"]["bfd_detect_ms"]
        self.assertEqual(st["n"], 10)
        self.assertAlmostEqual(st["p50"], 890, places=2)  # rank ceil(0.5*10)=5 -> 850+40
        self.assertAlmostEqual(st["p95"], 940, places=2)  # rank 10 = max
        self.assertEqual(st["p95"], st["max"])
        self.assertEqual(analyze.nearest_rank([5, 1, 3, 2, 4], 0.5), 3)
        self.assertEqual(analyze.nearest_rank(list(range(1, 101)), 0.95), 95)

    def test_poll_fallback_and_missing_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            synthetic_run(run)
            (run / "route-monitor.jsonl").write_text("")
            (run / "frr-log.jsonl").write_text("")
            r = analyze.analyze_run(run)
            c = r["cuts"][0]
            self.assertEqual(c["route_source"], "poll")
            self.assertAlmostEqual(c["route_switch_ms"], 915, places=2)
            self.assertIsNone(c["bfd_detect_ms"])
            self.assertIsNone(c["bgp_after_bfd_ms"])
            s = analyze.summarize([r])["pw-300x3/iptables"]
            self.assertEqual(s["missing"]["bfd_detect_ms"], CUTS)
            self.assertIn("| bfd_detect_ms | 0 |", analyze.markdown({"k": s}))

    def test_markdown_has_statement_per_cut_rows_and_profile_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "pw-300x3-iptables"
            synthetic_run(run)
            up = lambda peers, ms: [{"peer": p, "status": "up", "transmit-interval": ms, "receive-interval": ms,
                                     "detect-multiplier": 3, "remote-transmit-interval": ms} for p in peers]
            (run / "bfd-peers-a-before.json").write_text(json.dumps(up(["10.255.0.2", "10.255.0.6"], 300)))
            (run / "bfd-peers-b-before.json").write_text(json.dumps(up(["10.255.0.1", "10.255.0.5"], 100)))
            r = analyze.analyze_run(run)
            self.assertEqual(r["bfd_profile_check"]["bfd-peers-a-before.json"], [])
            self.assertTrue(any("transmit-interval 100 != 300" in x for x in r["bfd_profile_check"]["bfd-peers-b-before.json"]))
            manifest = {"sites": {"a": {"vm_size": "Standard_D2pls_v5", "location": "westus"},
                                  "b": {"vm_size": "Standard_D2als_v7", "location": "francecentral"}}}
            text = analyze.markdown(analyze.summarize([r]), [r], manifest)
        self.assertIn("Lab drill on two Azure VMs, not a production measurement.", text)
        self.assertIn("site a: Standard_D2pls_v5 in westus", text)
        self.assertIn("pw-300x3/iptables: 10 cuts", text)
        self.assertIn("not physically diverse", text)
        self.assertIn("| metric (ms) |", text)
        self.assertIn("Missing values (cuts without the event): none.", text)
        self.assertIn("| i | apply_ms | bfd_detect_ms |", text)
        self.assertEqual(sum(line.startswith("| 9 | 4.000 |") for line in text.splitlines()), 1)
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("| ") and "| iptables" not in l]), 1 + 7 + 1 + 10)
        self.assertIn("bfd-peers-a-before.json: matches", text)
        self.assertIn("durations, not times after t0", text)
        self.assertNotIn("PARTIAL", text)
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "pw-100x3-iptables"
            synthetic_run(run)
            (run / "PARTIAL").write_text("partial\n")
            r = analyze.analyze_run(run)
            self.assertIn("pw-100x3-iptables PARTIAL", analyze.markdown(analyze.summarize([r]), [r]))

    def test_bfd_check_flags_missing_down_and_remote_mismatch(self):
        peers = [{"peer": "10.255.0.2", "status": "down", "transmit-interval": 300, "receive-interval": 300,
                  "detect-multiplier": 3, "remote-receive-interval": 1000}]
        found = check_bfd.problems(peers, "pw-300x3", "a")
        self.assertIn("10.255.0.6: missing", found)
        self.assertIn("10.255.0.2: status down", found)
        self.assertIn("10.255.0.2: remote-receive-interval 1000 != 300", found)

    def test_implausible_source_stamp_falls_back_to_receipt(self):
        t, src = analyze.stamp("2001/01/01 00:00:00.000000", "%Y/%m/%d %H:%M:%S.%f", BASE)
        self.assertEqual((t, src), (BASE, "receipt"))


class ConfigRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.render(OUTPUTS, PUBKEYS, self.tmp.name)
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_paths_have_distinct_ports_endpoints_and_marks(self):
        a0 = (self.out / "a/pw-wg0.conf").read_text()
        a1 = (self.out / "a/pw-wg1.conf").read_text()
        self.assertIn("ListenPort = 51820", a0)
        self.assertIn("Endpoint = 198.51.100.20:51820", a0)
        self.assertIn("ListenPort = 51821", a1)
        self.assertIn("Endpoint = 198.51.100.21:51821", a1)
        self.assertIn("FwMark = 51821", a1)
        self.assertNotIn("FwMark", a0)
        for text in (a0, a1):
            self.assertIn("Table = off", text)
            self.assertIn("10.20.255.1/32", text)
        self.assertIn("Endpoint = 192.0.2.11:51821", (self.out / "b/pw-wg1.conf").read_text())

    def test_no_private_key_material_rendered(self):
        for path in self.out.rglob("*"):
            if path.is_file():
                text = path.read_text()
                self.assertNotIn("PrivateKey", text, path)
        self.assertIn("private-key /etc/wireguard/%i.key", (self.out / "a/pw-wg0.conf").read_text())

    def test_frr_bfd_profiles_and_preference(self):
        frr = (self.out / "b/frr.conf").read_text()
        for needle in ["profile pw-300x3", "receive-interval 300", "profile pw-100x3", "receive-interval 100",
                       "detect-multiplier 3", "neighbor 10.255.0.1 bfd profile pw-300x3",
                       "neighbor 10.255.0.5 bfd profile pw-300x3", "router bgp 65020",
                       "neighbor 10.255.0.1 remote-as 65010", "network 10.20.255.1/32",
                       "log timestamp precision 6", "timers bgp 60 180", "neighbor 10.255.0.1 timers connect 5"]:
            self.assertIn(needle, frr)
        self.assertRegex(frr, r"route-map PATH1-IN permit 10\n set local-preference 200")
        self.assertRegex(frr, r"route-map PATH2-IN permit 10\n set local-preference 100")
        self.assertIn("bfd profile pw-100x3", config.frr_config("a", "pw-100x3"))

    def test_site_env(self):
        env = (self.out / "a/site.env").read_text()
        self.assertIn("PW_IP2=10.10.1.5\n", env)
        self.assertIn("PW_GATEWAY=10.10.1.1\n", env)
        self.assertIn("PW_FWMARK2=51821\n", env)


class ScrubTests(unittest.TestCase):
    def test_known_and_unknown_public_addresses_replaced(self):
        names = scrub.placeholders(OUTPUTS, home_ip="192.0.2.99")
        text = ("ping 198.51.100.20 from 192.0.2.11 by 192.0.2.99; other 20.0.0.1; "
                "lab 10.20.255.1 127.0.0.1 169.254.169.254; version 6.8.0.1001")
        out = scrub.scrub_text(text, names)
        self.assertEqual(
            out,
            "ping <vm-b> from <vm-a-path2> by <home-ip>; other <public-ip>; "
            "lab 10.20.255.1 127.0.0.1 169.254.169.254; version 6.8.0.1001",
        )

    def test_tree_scrub_reports_no_leaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            (src / "sub").mkdir(parents=True)
            (src / "sub/a.log").write_text("endpoint 192.0.2.10:51820\n")
            (src / "b.bin").write_bytes(b"\xff\xfe\x00")
            self.assertEqual(scrub.scrub_tree(src, dst, scrub.placeholders(OUTPUTS)), [])
            self.assertEqual((dst / "sub/a.log").read_text(), "endpoint <vm-a>:51820\n")
            self.assertEqual((dst / "b.bin").read_bytes(), b"\xff\xfe\x00")

    def test_address_before_a_period(self):
        names = scrub.placeholders(OUTPUTS)
        self.assertEqual(scrub.scrub_text("peer 20.1.2.3.", names), "peer <public-ip>.")
        self.assertEqual(scrub.scrub_text("known 192.0.2.10.", names), "known <vm-a>.")
        self.assertEqual(scrub.scrub_text("x 20.1.2.3:51820", names), "x <public-ip>:51820")
        self.assertEqual(scrub.scrub_text("kernel 1.2.3.4.5 6.8.0.1001", names), "kernel 1.2.3.4.5 6.8.0.1001")

    def test_leak_leaves_no_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            src.mkdir()
            (src / "ok.log").write_text("endpoint 192.0.2.10:51820\n")
            (src / "leak.log").write_text("host.192.0.2.10 was not matched by the scrub pattern\n")
            leaks = scrub.scrub_tree(src, dst, scrub.placeholders(OUTPUTS))
            self.assertEqual(len(leaks), 1)
            self.assertIn("leak.log", leaks[0])
            self.assertFalse(dst.exists())
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["src"])

    def test_non_empty_destination_refused_unless_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            src.mkdir()
            dst.mkdir()
            (src / "new.log").write_text("ok\n")
            (dst / "stale.log").write_text("from an earlier run\n")
            with self.assertRaises(FileExistsError):
                scrub.scrub_tree(src, dst, scrub.placeholders(OUTPUTS))
            self.assertTrue((dst / "stale.log").exists())
            self.assertEqual(scrub.scrub_tree(src, dst, scrub.placeholders(OUTPUTS), replace=True), [])
            self.assertEqual(sorted(p.name for p in dst.iterdir()), ["new.log"])


agent = load("drill_agent")
PEERS = ["10.255.0.2", "10.255.0.6"]
BGP_UP = ({p: "Established" for p in PEERS}, {p: None for p in PEERS})


def fake_prober(t_start, now, lost=()):
    """A Prober without a socket: one probe every 10 ms from t_start to now, replies 150 ms later
    except for the sequence numbers in `lost`."""
    p = agent.Prober.__new__(agent.Prober)
    p.lock = threading.Lock()
    p.t_start, p.sent, p.recv = t_start, {}, {}
    seq, t = 0, t_start
    while t <= now:
        p.sent[seq] = t
        if seq not in lost:
            p.recv[seq] = t + 0.15
        seq, t = seq + 1, t + 0.01
    return p


class DrillAgentSteadyTests(unittest.TestCase):
    NOW = BASE + 100

    def state(self, on_primary_s):
        return {"route_dev": "pw-wg0", "primary_since": self.NOW - on_primary_s, "bfd": {p: "up" for p in PEERS}}

    def steady(self, state, prober, bgp=BGP_UP):
        return agent.steady(state, prober, PEERS, 10.0, now=self.NOW, bgp=bgp)

    def test_route_back_on_primary_one_second_ago_is_not_steady(self):
        ok, checks = self.steady(self.state(1.0), fake_prober(self.NOW - 30, self.NOW))
        self.assertFalse(ok)
        self.assertAlmostEqual(checks["primary_since_s"], 1.0, places=3)
        self.assertTrue(checks["probe_loss_free"])  # loss-free alone no longer passes the gate

    def test_eleven_seconds_loss_free_on_primary_is_steady(self):
        ok, checks = self.steady(self.state(11.0), fake_prober(self.NOW - 30, self.NOW))
        self.assertTrue(ok, checks)
        start, end = checks["probe_window"]
        self.assertAlmostEqual(start, self.NOW - 10.0)
        self.assertAlmostEqual(end, self.NOW - 0.5)
        self.assertGreater(checks["probe_window_n"], 900)

    def test_prober_started_half_a_second_ago_is_not_steady(self):
        ok, checks = self.steady(self.state(30.0), fake_prober(self.NOW - 0.5, self.NOW))
        self.assertFalse(ok)
        self.assertAlmostEqual(checks["prober_running_s"], 0.5, places=3)

    def test_lost_probe_inside_window_blocks_and_old_loss_does_not(self):
        prober = fake_prober(self.NOW - 30, self.NOW, lost={2500})  # sent at NOW - 5 s
        self.assertFalse(self.steady(self.state(30.0), prober)[0])
        prober = fake_prober(self.NOW - 30, self.NOW, lost={500})  # sent at NOW - 25 s
        self.assertTrue(self.steady(self.state(30.0), prober)[0])

    def test_route_off_primary_bgp_bfd_and_uptime(self):
        prober = fake_prober(self.NOW - 30, self.NOW)
        off = dict(self.state(30.0), route_dev="pw-wg1")
        self.assertFalse(self.steady(off, prober)[0])
        idle = ({PEERS[0]: "Established", PEERS[1]: "Idle"}, {})
        self.assertFalse(self.steady(self.state(30.0), prober, idle)[0])
        young = ({p: "Established" for p in PEERS}, {PEERS[0]: 4000, PEERS[1]: 900000})
        self.assertFalse(self.steady(self.state(30.0), prober, young)[0])
        old = ({p: "Established" for p in PEERS}, {PEERS[0]: 12000, PEERS[1]: 900000})
        self.assertTrue(self.steady(self.state(30.0), prober, old)[0])
        bfd_down = dict(self.state(30.0), bfd={PEERS[0]: "down", PEERS[1]: "up"})
        self.assertFalse(self.steady(bfd_down, prober)[0])

    def test_track_primary_resets_on_every_switch(self):
        st = {}
        agent.track_primary(st, "pw-wg0", 1.0)
        agent.track_primary(st, "pw-wg0", 2.0)
        self.assertEqual(st["primary_since"], 1.0)
        agent.track_primary(st, "pw-wg1", 3.0)
        self.assertIsNone(st["primary_since"])
        agent.track_primary(st, "pw-wg0", 4.0)
        self.assertEqual((st["route_dev"], st["primary_since"]), ("pw-wg0", 4.0))


class DrillAgentFinishTests(unittest.TestCase):
    def setUp(self):
        self.handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}

    def tearDown(self):
        for s, h in self.handlers.items():
            signal.signal(s, h)
        agent.STOP.clear()

    def test_signal_handler_ignores_repeats_and_exits(self):
        with self.assertRaises(SystemExit) as cm:
            agent._signal_exit(signal.SIGTERM, None)
        self.assertEqual(cm.exception.code, 128 + signal.SIGTERM)
        self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)
        self.assertIs(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_failed_restore_still_writes_meta_and_probes(self):
        def broken_restore(mode):
            raise RuntimeError("iptables: lock held")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agent.time, "sleep"):
            out = Path(tmp)
            prober = fake_prober(BASE, BASE + 1, lost={3})
            prober.path = out / "probe.csv"
            meta = {"params": {}, "cuts": [{"i": 0}]}
            agent.finish(meta, out, prober, "iptables", restore_fn=broken_restore)
            written = json.loads((out / "meta.json").read_text())
            self.assertIn("lock held", written["restore_error"])
            self.assertIn("end", written)
            rows = (out / "probe.csv").read_text().splitlines()
            self.assertEqual(rows[0], "seq,t_send,t_recv")
            self.assertEqual(len(rows), 1 + len(prober.sent))
            self.assertTrue(rows[4].endswith(","))  # seq 3 lost
            self.assertTrue(agent.STOP.is_set())

    def test_finish_stops_route_monitor_child(self):
        # 2026-11-26 drill: the daemon thread died at exit without its finally, the orphaned
        # `ip monitor` kept the caller's ssh channel open and pw-drill.sh hung after the last cut.
        import subprocess
        child = subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL)
        agent.CHILDREN.append(child)
        try:
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agent.time, "sleep"):
                prober = fake_prober(BASE, BASE + 0.1)
                prober.path = Path(tmp) / "probe.csv"
                agent.finish({"params": {}, "cuts": []}, Path(tmp), prober, "iptables", restore_fn=lambda m: None)
            self.assertIsNotNone(child.poll())
        finally:
            agent.CHILDREN.remove(child)
            if child.poll() is None:
                child.kill()
            child.wait()

    def test_route_monitor_does_not_inherit_stdin_or_stderr(self):
        seen = {}

        class FakePopen:
            def __init__(self, cmd, **kw):
                seen.update(kw)
                self.stdout = iter(())

            def poll(self):
                return 0

            def terminate(self):
                pass

        with mock.patch.object(agent.subprocess, "Popen", FakePopen):
            agent.route_monitor(agent.JsonLines(os.devnull))
        agent.CHILDREN[:] = [c for c in agent.CHILDREN if not isinstance(c, FakePopen)]
        self.assertIs(seen["stdin"], agent.subprocess.DEVNULL)
        self.assertIs(seen["stderr"], agent.subprocess.DEVNULL)


spec = importlib.util.spec_from_file_location("tworegion_nodelay", os.path.join(HERE, "..", "..", "bench", "tworegion_nodelay.py"))
nodelay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nodelay)


class NodelayABTests(unittest.TestCase):
    def test_plan_interleaves_modes_and_meets_round_minimum(self):
        cells = nodelay.plan([1000, 5000], 5)
        self.assertEqual(len(cells), 20)
        for mode in ("nodelay", "nagle"):
            for rate in (1000, 5000):
                self.assertEqual(sum(c[0] == mode and c[1] == rate for c in cells), 5)
        self.assertEqual([c[0] for c in cells[:2]], ["nodelay", "nagle"])
        self.assertEqual([c[0] for c in cells[4:6]], ["nagle", "nodelay"])

    @staticmethod
    def h2load_text(elapsed, done, succeeded=None):
        succeeded = done if succeeded is None else succeeded
        threads = "".join(f"Main benchmark duration is over for thread #{i}. Stopping all clients.\n" for i in range(4))
        return (f"{threads}finished in {elapsed:.2f}s, {done / elapsed:.2f} req/s, 1.20MB/s\n"
                f"requests: {done} total, {done} started, {done} done, {succeeded} succeeded, "
                f"{done - succeeded} failed, 0 errored, 0 timeout\n")

    def write_cell(self, out, rate, mode, r, p50_us, status="measured", elapsed=120.0, latency=True, rc=0):
        d = out / f"h2-r{r}-{rate}-{mode}"
        d.mkdir()
        done = rate * 120
        (d / "load.txt").write_text(self.h2load_text(elapsed, done))
        (d / "warmup.txt").write_text(self.h2load_text(15.0, rate * 15))
        result = {"status": status, "rate": rate, "mode": mode, "round": r, "duration_s": 120, "warmup_s": 15,
                  "returncode": rc, "proxy_pid_unchanged": True, "wall_elapsed_s": 121.3,
                  "warmup_returncode": 0, "warmup_wall_elapsed_s": 16.1,
                  "latency": {"p50_us_bounds": [p50_us, p50_us + 63], "p99_us_bounds": [p50_us * 2, p50_us * 2],
                              "p999_us_bounds": [p50_us * 3, p50_us * 3]} if latency else None,
                  "cpu_us_per_completed": 70.0 + r, "configured_window_rps": done / 120,
                  "counts": {"done": done, "succeeded": done if latency else 0, "failed": 0, "errored": 0, "timeout": 0}}
        if status == "measurement_failed":
            result = {k: result[k] for k in ("status", "rate", "mode", "round")}
            result["failure"] = "RuntimeError('ssh')"
        (d / "result.json").write_text(json.dumps(result))

    def matrix(self, out, rounds=5, skip=(), **special):
        (out / "manifest.json").write_text(json.dumps({"parameters": {"rates": [1000], "rounds": rounds}}))
        for r, p50 in enumerate([150_400, 150_100, 150_900, 150_200, 150_300][:rounds]):
            for mode, extra in (("nodelay", 0), ("nagle", 40_000)):
                if (mode, r) in skip:
                    continue
                self.write_cell(out, 1000, mode, r, p50 + extra, **special.get(f"{mode}{r}", {}))

    def summary(self, out):
        with mock.patch("builtins.print"):
            ok = nodelay.summarize(out)
        data = json.loads((out / "summary.json").read_text())
        return ok, {g["mode"]: g for g in data["groups"]}, data, (out / "summary.md").read_text()

    def test_summary_is_median_over_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.matrix(out)
            ok, groups, _, md = self.summary(out)
            self.assertTrue(ok)
            self.assertAlmostEqual(groups["nodelay"]["p50_ms_median"], 150.3)
            self.assertAlmostEqual(groups["nagle"]["p50_ms_median"], 190.3)
            self.assertEqual(groups["nagle"]["cpu_us_per_completed_median"], 72.0)
            self.assertEqual(len(groups["nodelay"]["rounds"]), 5)
            self.assertAlmostEqual(groups["nodelay"]["achieved_rps_median"], 1000.0)
            self.assertIn("| 1000 | nodelay | 5/5 | 150.300 |", md)
            self.assertIn("complete |", md)
            self.assertIn("each site accepts inbound traffic only from the peer site", md)

    def test_failed_cell_makes_group_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.matrix(out, nagle2={"status": "measurement_failed"})
            ok, groups, data, md = self.summary(out)
            self.assertFalse(ok)
            self.assertFalse(groups["nagle"]["complete"])
            self.assertEqual(groups["nagle"]["bad_rounds"], {"2": "measurement_failed"})
            self.assertIsNone(groups["nagle"]["p50_ms_median"])
            self.assertTrue(groups["nodelay"]["complete"])
            self.assertIn("| 1000 | nagle | 4/5 | - | - | - | - | - | 0 | incomplete: r2 measurement_failed |", md)

    def test_missing_round_makes_group_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.matrix(out, skip={("nodelay", 4)})
            ok, groups, _, md = self.summary(out)
            self.assertFalse(ok)
            self.assertEqual(groups["nodelay"]["missing_rounds"], [4])
            self.assertIn("incomplete: r4 missing", md)

    def test_no_successes_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.matrix(out, nodelay1={"latency": False})
            ok, groups, data, _ = self.summary(out)
            self.assertFalse(ok)
            self.assertEqual(data["statuses"]["1000/nodelay/1"], "no_successes")

    def test_duration_validation_and_reported_rps(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.matrix(out, nagle3={"elapsed": 60.0})
            ok, groups, data, _ = self.summary(out)
            self.assertFalse(ok)
            self.assertEqual(data["statuses"]["1000/nagle/3"], "duration_invalid")
            d = out / "h2-r0-1000-nodelay"
            r = json.loads((d / "result.json").read_text())
            (d / "load.txt").write_text(self.h2load_text(120.5, 120_000))
            self.assertAlmostEqual(nodelay.evaluate(d, r)["achieved_rps"], 120_000 / 120.5)
            (d / "warmup.txt").write_text("finished in 15.00s, 1.0 req/s, 1MB/s\n")  # no timer lines
            self.assertEqual(nodelay.evaluate(d, r)["status"], "duration_invalid")

    def test_remote_hash_mismatch_detected(self):
        local = {rel: "0" * 64 for files in nodelay.REMOTE_INPUTS.values() for rel in files}

        class FakeHosts:
            def ssh(self, site, command, check=True):
                lines = [f"{'0' * 64}  {path}" for rel, path in nodelay.REMOTE_INPUTS[site].items()
                         if not (site == "b" and rel.endswith(".toml"))]
                return "\n".join(lines) + "\n"

        with mock.patch.object(nodelay.hashlib, "sha256") as sha:
            sha.return_value.hexdigest.return_value = "0" * 64
            hashes = nodelay.input_hashes(FakeHosts())
        self.assertEqual(hashes["local"], local)
        self.assertEqual(nodelay.hash_mismatches(hashes), ["site b: bench/tworegion-proxy.toml"])


if __name__ == "__main__":
    unittest.main()
