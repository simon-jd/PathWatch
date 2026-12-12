"""Compare GR CLI acceptance with the resulting live neighbor modes."""
import argparse
import subprocess
from pathlib import Path

from lab import IMAGES, Lab, ROUTERS, down, resources, tunnel
from replay import write

SPACE = "bgp graceful-restart disable"
HYPHEN = "bgp graceful-restart-disable"


def check(lab, line):
    node = ROUTERS[0]
    args = ["vtysh", "-c", "configure terminal", "-c", "router bgp 64512", "-c", line]
    proc = subprocess.run(["docker", "exec", lab.ids[node], *args], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    # Allow both sessions to renegotiate the GR capability on every check.
    lab.execute(node, "vtysh", "-c", "clear bgp *")
    lab.check("tuned")
    config = lab.execute(node, "vtysh", "-c", "show running-config")
    neighbors = lab.show(node, "show bgp neighbors")
    modes = {tunnel(1, i): neighbors[tunnel(1, i)]["gracefulRestartInfo"]["localGrMode"]
             for i in range(2)}
    return dict(command=line, exit=proc.returncode, output=proc.stdout.strip(),
                running=[s.strip() for s in config.splitlines() if "graceful-restart" in s],
                modes=modes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if resources("container") or resources("network"):
        raise RuntimeError("lab already exists")
    args.out.mkdir(parents=True)
    for version in IMAGES:
        lab = Lab()
        try:
            lab.create(version)
            lab.wireguard()
            lab.start_routing("tuned", "on")
            lab.check("tuned")
            rows = [check(lab, line) for line in (SPACE, HYPHEN)]
            write(args.out / (version + ".json"), rows)
            print(version, rows)
            control = rows[1]
            if (control["exit"] or HYPHEN not in control["running"] or
                    any(m.rstrip("*") != "Disable" for m in control["modes"].values())):
                raise ValueError("hyphenated control failed")
        finally:
            down()


if __name__ == "__main__":
    main()
