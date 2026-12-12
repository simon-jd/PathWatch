#!/usr/bin/env python3
"""Render WireGuard + FRR config for the two-region lab (infra/envs/dev/azure-two-region).

Inputs:
  --outputs  `terraform output -json` of the root (public/private IPs, gateway)
  --pubkeys  JSON {"a": {"pw-wg0": <pub>, "pw-wg1": <pub>}, "b": {...}} collected from the VMs
             (`vm_setup.sh keys` prints only public keys; private keys never leave the VMs)
Output: <out>/a/ and <out>/b/ with pw-wg0.conf, pw-wg1.conf, frr.conf, site.env.

The rendered files contain public IPs, so --out must be git-ignored (build/). They contain no
private key: wg-quick loads it from /etc/wireguard/<if>.key in PostUp.

Paths (one WireGuard tunnel each, distinct public IP, private IP and UDP port on both ends):
  path 1 = pw-wg0, 10.255.0.0/30, UDP 51820, primary IP-config (<site>.1.4)   local-pref 200
  path 2 = pw-wg1, 10.255.0.4/30, UDP 51821, secondary IP-config (<site>.1.5) local-pref 100
Path 2 leaves through the secondary address by fwmark policy routing (FwMark + ip rule), so
Azure SNATs it to the second public IP.
"""

import argparse
import json
from pathlib import Path

SITES = {
    "a": {"asn": 65010, "service": "10.10.255.1", "tunnel": ["10.255.0.1", "10.255.0.5"]},
    "b": {"asn": 65020, "service": "10.20.255.1", "tunnel": ["10.255.0.2", "10.255.0.6"]},
}
TUNNELS = [
    {"ifname": "pw-wg0", "port": 51820, "net": "10.255.0.0/30", "local_pref": 200, "fwmark": None},
    {"ifname": "pw-wg1", "port": 51821, "net": "10.255.0.4/30", "local_pref": 100, "fwmark": 51821},
]
# Detection = interval x multiplier, negotiated as the slower of the two ends, so a profile
# switch is applied on both VMs (vm_setup.sh profile <name>).
BFD_PROFILES = {
    "pw-300x3": {"interval_ms": 300, "multiplier": 3},  # 900 ms detection, the brief's profile
    "pw-100x3": {"interval_ms": 100, "multiplier": 3},  # 300 ms detection, the cheap second one
}
DEFAULT_PROFILE = "pw-300x3"
PROBE_PORT = 9000


def other(site):
    return "b" if site == "a" else "a"


def site_outputs(outputs, site):
    value = outputs[f"site_{site}"]
    return value["value"] if isinstance(value, dict) and "value" in value else value


def wg_config(site, index, outputs, pubkeys):
    peer = other(site)
    t = TUNNELS[index]
    peer_out = site_outputs(outputs, peer)
    lines = [
        f"# path {index + 1} of the two-region lab, site {site} -> site {peer} (rendered)",
        "[Interface]",
        f"Address = {SITES[site]['tunnel'][index]}/30",
        f"ListenPort = {t['port']}",
        "Table = off",  # FRR owns the routes; wg-quick installs none
    ]
    if t["fwmark"]:
        lines.append(f"FwMark = {t['fwmark']}")
    lines += [
        f"PostUp = wg set %i private-key /etc/wireguard/%i.key",
        "",
        "[Peer]",
        f"PublicKey = {pubkeys[peer][t['ifname']]}",
        f"Endpoint = {peer_out['public_ips'][index]}:{t['port']}",
        f"AllowedIPs = {t['net']}, {SITES[peer]['service']}/32",
        "PersistentKeepalive = 15",
        "",
    ]
    return "\n".join(lines)


def frr_config(site, profile=DEFAULT_PROFILE):
    me, peer = SITES[site], SITES[other(site)]
    out = [
        "frr defaults traditional",
        f"hostname pw-2r-{site}",
        "log file /var/log/frr/pathwatch.log debugging",
        "log timestamp precision 6",
        "service integrated-vtysh-config",
        "!",
        "debug bfd peer",
        "debug bfd zebra",
        "!",
        "bfd",
    ]
    for name, p in BFD_PROFILES.items():
        out += [
            f" profile {name}",
            f"  detect-multiplier {p['multiplier']}",
            f"  receive-interval {p['interval_ms']}",
            f"  transmit-interval {p['interval_ms']}",
            " exit",
        ]
    out += [
        "exit",
        "!",
        f"router bgp {me['asn']}",
        f" bgp router-id {me['service']}",
        " bgp log-neighbor-changes",
        " no bgp ebgp-requires-policy",
        " no bgp network import-check",
        # Hold 180 s: loss detection comes from BFD only (the repo's "bfd" timer profile).
        " timers bgp 60 180",
    ]
    for i, t in enumerate(TUNNELS):
        n = peer["tunnel"][i]
        out += [
            f" neighbor {n} remote-as {peer['asn']}",
            f" neighbor {n} description path{i + 1}-{t['ifname']}",
            f" neighbor {n} timers connect 5",
            f" neighbor {n} bfd",
            f" neighbor {n} bfd profile {profile}",
        ]
    out += [" !", " address-family ipv4 unicast", f"  network {me['service']}/32"]
    for i, t in enumerate(TUNNELS):
        out.append(f"  neighbor {peer['tunnel'][i]} route-map PATH{i + 1}-IN in")
    out += [" exit-address-family", "exit", "!"]
    for i, t in enumerate(TUNNELS):
        out += [
            f"route-map PATH{i + 1}-IN permit 10",
            f" set local-preference {t['local_pref']}",
            "exit",
            "!",
        ]
    return "\n".join(out) + "\n"


def site_env(site, outputs):
    o = site_outputs(outputs, site)
    me, peer = SITES[site], SITES[other(site)]
    values = {
        "PW_SITE": site,
        "PW_IP1": o["private_ips"][0],
        "PW_IP2": o["private_ips"][1],
        "PW_PREFIX_LEN": o["prefix_length"],
        "PW_GATEWAY": o["gateway"],
        "PW_SERVICE": me["service"],
        "PW_PEER_SERVICE": peer["service"],
        "PW_PEER_TUNNEL1": peer["tunnel"][0],
        "PW_PEER_TUNNEL2": peer["tunnel"][1],
        "PW_ASN": me["asn"],
        "PW_FWMARK2": TUNNELS[1]["fwmark"],
        "PW_PROBE_PORT": PROBE_PORT,
    }
    return "".join(f"{k}={v}\n" for k, v in values.items())


def render(outputs, pubkeys, out, profile=DEFAULT_PROFILE):
    for site in SITES:
        d = Path(out) / site
        d.mkdir(parents=True, exist_ok=True)
        for i, t in enumerate(TUNNELS):
            (d / f"{t['ifname']}.conf").write_text(wg_config(site, i, outputs, pubkeys))
        (d / "frr.conf").write_text(frr_config(site, profile))
        (d / "site.env").write_text(site_env(site, outputs))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--outputs", required=True)
    p.add_argument("--pubkeys", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--profile", default=DEFAULT_PROFILE, choices=sorted(BFD_PROFILES))
    a = p.parse_args()
    render(
        json.loads(Path(a.outputs).read_text()),
        json.loads(Path(a.pubkeys).read_text()),
        a.out,
        a.profile,
    )
    print(f"rendered sites a,b (bfd profile {a.profile})")


if __name__ == "__main__":
    main()
