"""Executed inside a lab container via docker exec -i python3 -u -c."""
import json
import os
import select
import socket
import struct
import subprocess
import sys
import time


def emit(**fields):
    print(json.dumps(fields, separators=(",", ":")))


def stream(command):
    """Timestamp in the originating netns, before the Docker stdout pipe."""
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        buf = b""
        try:
            while True:
                ready, _, _ = select.select([sys.stdin, proc.stdout], [], [])
                if proc.stdout in ready:
                    block = os.read(proc.stdout.fileno(), 65536)
                    now = time.monotonic_ns()
                    if not block:
                        raise RuntimeError(f"{command[0]} exited early")
                    *lines, buf = (buf + block).split(b"\n")
                    for line in lines:
                        emit(ns=now, line=line.decode().strip())
                if sys.stdin in ready:
                    if proc.poll() is not None:
                        raise RuntimeError(f"{command[0]} exited early")
                    break
        finally:
            proc.terminate()


def tcp(target):
    """Send serial numbers over one connection. Never redial or wait for the last echo."""
    with socket.create_connection((target, 27211), timeout=3) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        next_send = time.monotonic_ns()
        sent = received = 0
        buf = b""
        while True:
            delay = max(0, (next_send - time.monotonic_ns()) / 1e9)
            ready = select.select([sys.stdin, sock], [], [], delay)[0]
            if sys.stdin in ready:
                break
            try:
                if sock in ready:
                    block = sock.recv(65536)
                    now = time.monotonic_ns()
                    if not block:
                        emit(ns=now, closed="EOF")
                        break
                    buf += block
                    while len(buf) >= 8:
                        seq, = struct.unpack("!Q", buf[:8])
                        if seq != received or seq >= sent:
                            raise ValueError("bad TCP echo")
                        emit(ns=now, received=seq)
                        received += 1
                        buf = buf[8:]
                now = time.monotonic_ns()
                if now >= next_send:
                    sock.sendall(struct.pack("!Q", sent))
                    emit(ns=now, sent=sent)
                    sent += 1
                    next_send += 100_000_000
            except OSError as exc:
                emit(ns=time.monotonic_ns(), closed=str(exc))
                break
    # A terminal socket error is an observation. Stay alive for the full trial.
    select.select([sys.stdin], [], [])


def show(command):
    result = subprocess.run(["vtysh", "-c", command + " json"], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=4)
    try:
        if result.returncode == 0:
            return json.loads(result.stdout)
    except json.JSONDecodeError:
        pass
    # A bgpd restart can leave vtysh unavailable. Keep gaps explicit.
    return {"error": result.stdout.strip() or f"vtysh exit {result.returncode}"}


def bgp(prefix):
    while True:
        start = time.monotonic_ns()
        paths = show("show bgp ipv4 unicast " + prefix)
        path_ns = time.monotonic_ns()
        neighbors = show("show bgp neighbors")
        if "error" not in neighbors:
            neighbors = {
                peer: {k: v for k, v in state.items()
                       if k in ("bgpState", "bgpTimerLastRead", "bgpTimerLastWrite",
                                "gracefulRestartInfo", "lastResetDueTo", "messageStats")
                       or "notification" in k.lower()}
                for peer, state in neighbors.items()
            }
        emit(start_ns=start, path_ns=path_ns, ns=time.monotonic_ns(),
             route=paths, neighbors=neighbors)
        if select.select([sys.stdin], [], [], max(0, 1 - (time.monotonic_ns() - start) / 1e9))[0]:
            break


if __name__ == "__main__":
    kind, target = sys.argv[1:]
    if kind == "bgp":
        bgp(target)
    elif kind == "load":
        os.execv("/opt/load", ["load", "-target", f"https://{target}:27210",
                              "-server-name", "lab.pathwatch.test", "-ca", "/run/oppw.crt",
                              "-rps", "20", "-report-rps", "10"])
    elif kind == "tcp":
        tcp(target)
    elif kind == "route":
        stream(["ip", "-4", "-o", "monitor", "route"])
    elif kind == "fping":
        stream(["fping", "-D", "-l", "-p", "100", "-t", "90", target])
    else:
        raise ValueError(kind)
    emit(stopped_ns=time.monotonic_ns())
