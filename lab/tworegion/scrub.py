#!/usr/bin/env python3
"""Copy a raw lab directory into an evidence directory with public addresses replaced.

  scrub.py --src <raw dir> --dst <evidence dir> --outputs <terraform outputs json> [--home-ip X] [--replace]

Known addresses become placeholders (<vm-a>, <vm-a-path2>, <vm-b>, <vm-b-path2>, <home-ip>);
any other IPv4 outside private/loopback/link-local/multicast ranges becomes <public-ip>.
Lab-internal addresses (10.x, 127.x, 169.254.x) stay: they are the documented address plan.
Text files only; binary files (e.g. *.hist) are copied unchanged.

The copy is written to <dst>.tmp-scrub first and checked there: a known address anywhere (text
or binary) or a public IPv4 left in a text file fails the run, the temporary copy is removed and
<dst> is not created. Only a clean copy is renamed to <dst>. An existing non-empty <dst> is
refused unless --replace is given, so two runs never mix in one evidence directory.
"""

import argparse
import ipaddress
import json
import re
import shutil
from pathlib import Path

# A dotted quad not inside a longer dotted number: no digit or dot before it, no digit after it
# and no ".<digit>" after it (so "1.2.3.4.5" is left alone but a sentence-ending "1.2.3.4." is not).
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?!\d)(?!\.\d)")
# Looser pattern for the final check only: any dotted quad not glued to other digits.
ANY_IPV4 = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d{1,3}){3})(?!\d)")


def placeholders(outputs, home_ip=None):
    names = {}
    for site in ("a", "b"):
        value = outputs[f"site_{site}"]
        value = value.get("value", value)
        ips = value["public_ips"]
        names[ips[0]] = f"<vm-{site}>"
        names[ips[1]] = f"<vm-{site}-path2>"
    if home_ip:
        names[home_ip] = "<home-ip>"
    return names


def is_public(ip):
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False  # not an address (e.g. a version string like 1.2.3.400)
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
                or addr.is_unspecified)


def scrub_text(text, names):
    def repl(m):
        ip = m[1]
        if ip in names:
            return names[ip]
        return "<public-ip>" if is_public(ip) else ip

    return IPV4.sub(repl, text)


def leaks_in(root, names):
    """Files under root that still hold a known address (any file) or a public IPv4 (text files)."""
    leaks = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        known = [ip for ip in names if ip.encode() in data]
        try:
            public = [m[1] for m in ANY_IPV4.finditer(data.decode()) if is_public(m[1])]
        except UnicodeDecodeError:
            public = []
        if known or public:
            leaks.append(f"{path.relative_to(root)}: {len(known)} known, {len(public)} other public")
    return leaks


def scrub_tree(src, dst, names, replace=False):
    """Scrub src into dst; returns the leak list (empty = dst written). See the module docstring."""
    src, dst = Path(src), Path(dst)
    if dst.exists() and any(dst.iterdir()) and not replace:
        raise FileExistsError(f"{dst} exists and is not empty; pass --replace to overwrite it")
    tmp = dst.with_name(dst.name + ".tmp-scrub")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    try:
        for path in sorted(src.rglob("*")):
            target = tmp / path.relative_to(src)
            if path.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                shutil.copy2(path, target)
                continue
            target.write_text(scrub_text(text, names))
        leaks = leaks_in(tmp, names)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if leaks:
        shutil.rmtree(tmp)
        return leaks
    if dst.exists():
        shutil.rmtree(dst)
    tmp.rename(dst)
    return []


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--src", required=True)
    p.add_argument("--dst", required=True)
    p.add_argument("--outputs", required=True)
    p.add_argument("--home-ip")
    p.add_argument("--replace", action="store_true", help="overwrite a non-empty --dst")
    a = p.parse_args()
    names = placeholders(json.loads(Path(a.outputs).read_text()), a.home_ip)
    try:
        leaks = scrub_tree(a.src, a.dst, names, a.replace)
    except FileExistsError as e:
        raise SystemExit(str(e))
    if leaks:
        raise SystemExit(f"address survived in {len(leaks)} file(s); nothing written to {a.dst}:\n  "
                         + "\n  ".join(leaks))
    print(f"scrubbed into {a.dst}")


if __name__ == "__main__":
    main()
