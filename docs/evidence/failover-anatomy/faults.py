"""Impair only the disposable home router. Each trial starts in a new namespace."""
import re

from lab import BRIDGES, SERVER
from replay import DROP

FAULTS = ("F1a", "F1b", "F2", "F3a", "F3b", "F4")
STOP = """import os, sys, time
from pathlib import Path
pid = int(Path('/run/frr/bgpd.pid').read_text())
comm = Path('/proc') / str(pid) / 'comm'
if pid <= 1 or comm.read_text().strip() != 'bgpd':
    raise RuntimeError('unexpected daemon')
os.kill(pid, int(sys.argv[1]))
end = time.monotonic() + 5
while comm.exists():
    if time.monotonic() >= end:
        raise RuntimeError('daemon failed to exit')
    time.sleep(0.01)
"""


def commands(fault):
    home = BRIDGES["home"] + ".3"
    prefix = ["iptables", "-w", "5", "-I"]
    suffix = ["-m", "comment", "--comment", "oppw-" + fault, "-j", "DROP"]
    incoming = [*prefix, "INPUT", "1", "-s", BRIDGES["primary"] + ".3",
                "-p", "udp", "--sport", "27201", "--dport", "27201", *suffix]
    if fault == "F1a":
        return [DROP]
    if fault == "F1b":
        return [incoming]
    if fault == "F2":
        return [[*DROP[:-len(suffix)], *suffix], incoming]
    if fault == "F3a":
        return [["python3", "-c", STOP, "9"]]
    if fault == "F3b":
        return [["python3", "-c", STOP, "15"], ["/usr/lib/frr/bgpd", "-d", "-P", "0"],
                ["vtysh", "-b", "-d", "bgpd"]]
    if fault == "F4":
        return [[*prefix, "FORWARD", "1", "-o", "pw-wg0", "-s", home, "-d", SERVER, *suffix],
                [*prefix, "FORWARD", "1", "-i", "pw-wg0", "-s", SERVER, "-d", home, *suffix]]
    raise ValueError(fault)


def check_rules(fault, rules):
    """The reverse F4 rule may see no replies once all requests are dropped."""
    hits = re.findall(r'^\[(\d+):\d+\] -A (\w+) .*oppw-' + fault + r'"? -j DROP', rules, re.M)
    expected = [c[4] for c in commands(fault) if c[0] == "iptables"]
    if sorted(chain for _, chain in hits) != sorted(expected):
        raise ValueError("drop rules missing")
    if fault == "F4":
        if not any(int(n) for n, _ in hits):
            raise ValueError("no forwarded packets dropped")
    elif any(int(n) == 0 for n, _ in hits):
        raise ValueError("no packets hit a primary UDP rule")
