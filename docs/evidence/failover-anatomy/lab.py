#!/usr/bin/env python3
"""Four-node local failover lab. No published ports, host routing or cloud access."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

PREFIX = "oppw-anatomy-"
LABELS = ("project=oppw", "lab=failover-anatomy")
IMAGES = {"8.4.4": "oppw-router:8", "10.7.1": "oppw-router:10"}
ENDPOINT_IMAGE = "oppw-frr:8.4.4"
BRIDGES = {"primary": "10.212.0", "backup": "10.212.1",
           "home": "10.212.2", "cloud": "10.212.3"}
ROUTERS = ("r-home", "r-cloud")
HOSTS = ("client", "server")
PROFILES = {"baseline": "60 180", "tuned": "3 9", "bfd": "60 180"}
SERVER = BRIDGES["cloud"] + ".3"


def docker(*args, stdin=None):
    p = subprocess.run(["docker", *args], text=True, input=stdin, capture_output=True)
    if p.returncode:
        raise RuntimeError(f"docker {' '.join(args)}: {p.stderr.strip()} {p.stdout.strip()}")
    return p.stdout.strip()


def resources(kind):
    """Only exact lab names with both labels qualify. Operate on immutable IDs."""
    names = (*ROUTERS, *HOSTS) if kind == "container" else BRIDGES
    flags = ["--all"] if kind == "container" else []
    for label in LABELS:
        flags += ["--filter", "label=" + label]
    fmt = "{{.ID}} {{.Names}}" if kind == "container" else "{{.ID}} {{.Name}}"
    rows = docker(kind, "ls", "--no-trunc", *flags, "--format", fmt)
    allowed = {PREFIX + n: n for n in names}
    return {allowed[name]: uid for uid, name in (line.split() for line in rows.splitlines())
            if name in allowed}


def down():
    for kind in ("container", "network"):
        ids = resources(kind)
        if ids:
            force = ["--force"] if kind == "container" else []
            docker(kind, "rm", *force, *ids.values())


def lan(side):
    return BRIDGES[("home", "cloud")[side]] + ".0/29"


def tunnel(side, i):
    return f"10.212.4.{4 * i + 1 + side}"


def config(side, profile, helper):
    """Mirror the hybrid lab's import/export policies on connected lab LANs."""
    asns = (64512, 65010)
    other = 1 - side
    lines = ["frr defaults traditional", "log file /var/log/frr/lab.log informational",
             "log timestamp precision 6"]
    if profile == "bfd":
        lines.extend(["bfd", " profile PATHWATCH", "  transmit-interval 300",
                      "  receive-interval 300", "  detect-multiplier 3", " exit", "exit"])
    lines.extend([f"ip prefix-list OWN seq 5 permit {lan(side)}",
                  f"ip prefix-list REMOTE seq 5 permit {lan(other)}",
                  "route-map EXPORT permit 10", " match ip address prefix-list OWN", "exit"])
    for i, pref in enumerate((200, 100)):
        lines.extend([f"route-map IMPORT{i} permit 10", " match ip address prefix-list REMOTE",
                      f" set local-preference {pref}", "exit"])
    lines.extend([f"router bgp {asns[side]}", f" bgp router-id {tunnel(side, 0)}",
                  " bgp log-neighbor-changes", " bgp network import-check"])
    if helper == "off":
        lines.append(" bgp graceful-restart-disable")
    for i in range(2):
        peer = " neighbor " + tunnel(other, i)
        lines.extend([f"{peer} remote-as {asns[other]}", f"{peer} update-source {tunnel(side, i)}",
                      f"{peer} timers {PROFILES[profile]}"])
        if profile == "bfd":
            lines.append(f"{peer} bfd profile PATHWATCH")
    lines.extend([" address-family ipv4 unicast", f"  network {lan(side)}"])
    for i in range(2):
        peer = "  neighbor " + tunnel(other, i)
        lines.extend([f"{peer} activate", f"{peer} route-map IMPORT{i} in",
                      f"{peer} route-map EXPORT out", f"{peer} maximum-prefix 1"])
    return "\n".join(lines + [" exit-address-family", "exit", ""])


class Lab:
    def __init__(self, containers=None):
        self.ids = containers or {}

    def execute(self, node, *cmd, stdin=None):
        flags = ["-i"] if stdin is not None else []
        return docker("exec", *flags, self.ids[node], *cmd, stdin=stdin)

    def create(self, version, *, load=False):
        cpus = os.getenv("OP_MEASURE_CPUS") or os.getenv("OP_DEV_CPUS_NOW") or os.getenv("LAB_CPUS")
        if not cpus:
            raise ValueError("set LAB_CPUS to a reserved CPU set")
        binaries = Path(os.environ["LAB_BIN"]).resolve(strict=True)
        labels = [arg for tag in LABELS for arg in ("--label", tag)]
        nets = {}
        for name, subnet in BRIDGES.items():
            nets[name] = docker("network", "create", "--driver", "bridge", "--internal",
                                "--subnet", subnet + ".0/29", *labels, PREFIX + name)
        for side, local in enumerate(("home", "cloud")):
            router, host = ROUTERS[side], HOSTS[side]
            run = ["run", "-d", "--init", "--pull=never", *labels, "--cap-add", "NET_ADMIN",
                   "--cpuset-cpus", cpus, "--cpu-shares", "128", "--network", nets[local]]
            self.ids[router] = docker(
                *run, "--name", PREFIX + router, "--hostname", router, "--ip", BRIDGES[local] + ".2",
                "--sysctl", "net.ipv4.ip_forward=1", "--sysctl", "net.ipv4.conf.all.rp_filter=0",
                "--sysctl", "net.ipv4.conf.default.rp_filter=0", "--entrypoint", "tail",
                IMAGES[version], "-f", "/dev/null")
            for link in ("primary", "backup"):
                docker("network", "connect", "--ip", f"{BRIDGES[link]}.{2 + side}",
                       nets[link], self.ids[router])
            binary = ("querygen", "echo")[side]
            mount = f"type=bind,src={binaries / binary},dst=/opt/{binary},readonly"
            if load and host == "client":
                run.extend(["--mount", f"type=bind,src={binaries / 'load'},dst=/opt/load,readonly"])
            cmd = ["tail", ENDPOINT_IMAGE, "-f", "/dev/null"] if side == 0 else ["/opt/echo", ENDPOINT_IMAGE]
            self.ids[host] = docker(*run, "--name", PREFIX + host, "--hostname", host,
                                    "--ip", BRIDGES[local] + ".3", "--mount", mount, "--entrypoint", *cmd)
            self.execute(host, "ip", "route", "add", lan(1 - side), "via", BRIDGES[local] + ".2")
        cert = self.execute("server", "cat", "/run/oppw.crt")
        self.execute("client", "sh", "-ec", "cat > /run/oppw.crt", stdin=cert + "\n")

    def wireguard(self):
        for i, link in enumerate(("primary", "backup")):
            iface, port = f"pw-wg{i}", 27201 + i
            public = []
            for side, router in enumerate(ROUTERS):
                # Private key goes straight from wg genkey to the device.
                public.append(self.execute(router, "sh", "-ec", f"""
                    ip link add {iface} type wireguard
                    wg genkey | wg set {iface} listen-port {port} private-key /dev/stdin
                    ip addr add {tunnel(side, i)}/30 dev {iface}
                    ip link set {iface} mtu 1420 up
                    wg show {iface} public-key
                """))
            for side, router in enumerate(ROUTERS):
                other = 1 - side
                self.execute(router, "wg", "set", iface, "peer", public[other],
                             "allowed-ips", f"{tunnel(other, i)}/32,{lan(other)}",
                             "endpoint", f"{BRIDGES[link]}.{2 + other}:{port}",
                             "persistent-keepalive", "25")

    def start_routing(self, profile, helper):
        for side, router in enumerate(ROUTERS):
            self.execute(router, "sh", "-ec", """
                mkdir -p /var/log/frr
                chown frr:frr /var/log/frr
                echo 'service integrated-vtysh-config' > /etc/frr/vtysh.conf
                cat > /etc/frr/frr.conf
                chown frr:frr /etc/frr/frr.conf
                for daemon in mgmtd zebra bfdd bgpd; do
                    if test -x /usr/lib/frr/$daemon; then
                        /usr/lib/frr/$daemon -d -P 0
                    fi
                done
                vtysh -b
            """, stdin=config(side, profile, helper))

    def show(self, node, command):
        return json.loads(self.execute(node, "vtysh", "-c", command + " json"))

    def ready(self, side, profile):
        node, other = ROUTERS[side], 1 - side
        expected = {tunnel(other, 0): 200, tunnel(other, 1): 100}
        peers = self.show(node, "show bgp ipv4 unicast summary").get("peers", {})
        for addr in expected:
            session = peers.get(addr, {})
            if session.get("state") != "Established" or session.get("pfxRcd") != 1:
                return f"{node} {addr} BGP {session.get('state')} prefixes {session.get('pfxRcd')}"
        paths = self.show(node, f"show bgp ipv4 unicast {lan(other)}").get("paths", [])
        prefs = {p["peer"]["peerId"]: p.get("locPrf") for p in paths if p.get("valid")}
        if prefs != expected:
            return f"{node} path preferences {prefs}"
        route = json.loads(self.execute(node, "ip", "-j", "route", "show", lan(other)))
        if not route or route[0].get("dev") != "pw-wg0" or route[0].get("gateway") != tunnel(other, 0):
            return f"{node} kernel route {route}"
        if profile == "bfd":
            sessions = self.show(node, "show bfd peers")
            if {s.get("peer") for s in sessions if s.get("status") == "up"} != set(expected):
                return f"{node} BFD peers not up"
        return None

    def check(self, profile):
        end = time.monotonic() + 60
        while True:
            waiting = self.ready(0, profile) or self.ready(1, profile)
            if not waiting:
                break
            if time.monotonic() >= end:
                raise RuntimeError(f"routing did not converge: {waiting}")
            time.sleep(1)
        for i in range(2):
            self.execute("r-home", "ping", "-I", f"pw-wg{i}", "-c", "1", "-W", "2", tunnel(1, i))
        self.execute("client", "fping", "-c", "1", SERVER)
        self.execute("client", "python3", "-c", f"""
import socket
with socket.create_connection(('{SERVER}', 27211), timeout=3) as s:
    s.sendall(b'echo')
    if s.recv(4, socket.MSG_WAITALL) != b'echo':
        raise RuntimeError('bad TCP echo')
""")
        # Use the original load generator for a functional check only.
        lines = self.execute("client", "timeout", "--preserve-status", "3", "/opt/querygen",
                             "-target", f"https://{SERVER}:27210", "-server-name", "lab.pathwatch.test",
                             "-ca", "/run/oppw.crt", "-rps", "4", "-report-rps", "2")
        rows = [json.loads(line) for line in lines.splitlines()]
        if not rows or any(set(r["status"]) != {"200"} or set(r.get("report", {})) != {"OK"}
                           for r in rows):
            raise RuntimeError(f"GET or Report failed: {rows}")
        print("PASS: both WireGuard links, both BGP sessions, local-pref 200/100, primary route, "
              "client ping, TCP echo, HTTPS GET and gRPC Report" + (", BFD up" if profile == "bfd" else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("up", "check", "down", "smoke"))
    parser.add_argument("--version", choices=IMAGES, default="8.4.4")
    parser.add_argument("--profile", choices=PROFILES, default="tuned")
    parser.add_argument("--helper", choices=("on", "off"), default="on")
    args = parser.parse_args()
    if args.action == "down":
        down()
        return
    if args.action == "check":
        Lab(resources("container")).check(args.profile)
        return
    if resources("container") or resources("network"):
        raise RuntimeError("lab already exists; run check or down first")
    lab = Lab()
    keep = False
    try:
        lab.create(args.version)
        lab.wireguard()
        lab.start_routing(args.profile, args.helper)
        lab.check(args.profile)
        keep = args.action == "up"
    finally:
        if not keep:
            down()


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, KeyError) as exc:
        sys.exit(f"lab: {exc}")
