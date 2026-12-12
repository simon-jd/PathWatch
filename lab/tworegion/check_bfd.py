#!/usr/bin/env python3
"""Check `vtysh -c 'show bfd peers json'` output against a BFD profile (runs on the operator host).

  check_bfd.py --site a|b --profile pw-300x3 <bfd-peers.json>   exit 0 iff no problem; else prints them

Both tunnel peers of the site must be present and up, with transmit-interval, receive-interval and
detect-multiplier equal to the profile in tworegion_config.BFD_PROFILES, and the remote-* values
equal too where FRR reports them (it does once the session is up).
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tworegion_config import BFD_PROFILES, SITES, other  # noqa: E402

FIELDS = ("transmit-interval", "receive-interval", "detect-multiplier")


def problems(peers, profile, site):
    p = BFD_PROFILES[profile]
    want = {"transmit-interval": p["interval_ms"], "receive-interval": p["interval_ms"],
            "detect-multiplier": p["multiplier"]}
    found = {x.get("peer"): x for x in peers if isinstance(x, dict)}
    out = []
    for peer in SITES[other(site)]["tunnel"]:
        x = found.get(peer)
        if x is None:
            out.append(f"{peer}: missing")
            continue
        if x.get("status") != "up":
            out.append(f"{peer}: status {x.get('status')}")
        for field in FIELDS:
            if x.get(field) != want[field]:
                out.append(f"{peer}: {field} {x.get(field)} != {want[field]}")
            remote = x.get("remote-" + field)
            if remote is not None and remote != want[field]:
                out.append(f"{peer}: remote-{field} {remote} != {want[field]}")
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("--site", required=True, choices=sorted(SITES))
    a.add_argument("--profile", required=True, choices=sorted(BFD_PROFILES))
    a.add_argument("file")
    args = a.parse_args()
    try:
        peers = json.loads(Path(args.file).read_text())
    except (OSError, ValueError) as e:
        raise SystemExit(f"site {args.site}: unreadable BFD JSON: {e}")
    found = problems(peers if isinstance(peers, list) else [], args.profile, args.site)
    for line in found:
        print(f"site {args.site} {args.profile}: {line}")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
