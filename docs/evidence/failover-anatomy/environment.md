# Local failover lab environment

## Router images (2026-12-12 UTC)

The image checks ran on Linux 7.0.0-48-generic, linux/amd64, Docker Engine
29.10.1. The build and disposable containers used CPUs 24–31 (efficiency
cores), with CPU shares set to 128. No failover timing was collected.

| Image | Base OS | FRR package or source | Versions reported by bgpd, zebra and bfdd |
| --- | --- | --- | --- |
| `oppw-frr:8.4.4` | Ubuntu 24.04.5 LTS | Ubuntu `frr` package `8.4.4-1.1ubuntu6.8` | `8.4.4` |
| `quay.io/frrouting/frr:10.7.1` | Alpine 3.22.5 | Prebuilt FRRouting image | `10.7.1_git` |

Image references used for these checks:

- Ubuntu base: `ubuntu@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b`
- Local build ID: `sha256:d86159e7f42c9abfce86e03dc018c09ddd0e951c67a90d691a5f3369750d5c18`
- FRRouting: `quay.io/frrouting/frr@sha256:e995beaa50fdc9edb35eadcfefa29b7f062cc06f2b812613789b68fa541554d2`

The Ubuntu build accepts distribution revisions of FRR 8.4.4. Check the exact
revision after rebuilding. The upstream 10.7.1 image had neither `wg` nor
`iptables` on PATH. The version check does not establish daemon startup or
BGP reachability.

## Reproduce the image checks

Run from this directory with both base images available locally. Set
`LAB_CPUS` to the CPUs reserved for the build and checks on your host.

```bash
set -eu
limits=(--cpuset-cpus "${LAB_CPUS:?set LAB_CPUS}" --cpu-shares 128)
DOCKER_BUILDKIT=0 docker build "${limits[@]}" -t oppw-frr:8.4.4 - < Dockerfile.ubuntu

check=(--rm --label project=oppw --network none "${limits[@]}" --entrypoint sh)
for image in oppw-frr:8.4.4 quay.io/frrouting/frr:10.7.1; do
    docker run "${check[@]}" --name oppw-versions "$image" -ec '
        head -1 /etc/os-release
        for svc in bgpd zebra bfdd; do
            /usr/lib/frr/"$svc" --version | head -1
        done
    '
done

docker run "${check[@]}" --name oppw-wg-check --cap-add NET_ADMIN oppw-frr:8.4.4 -ec '
    dpkg-query -W frr wireguard-tools iproute2 iptables iputils-ping fping python3 procps
    ip link add oppw-test type wireguard
    ip -details link show dev oppw-test
    wg show interfaces
    ip link del oppw-test
'
```

The disposable Ubuntu container created a kernel WireGuard interface with
only `NET_ADMIN` added. `wg show interfaces` returned `oppw-test`, and deletion
succeeded. The installed `wireguard-tools` version was `1.0.20210914-1ubuntu4`.

## Four-container smoke (2026-12-12 UTC)

Both stock builds requested `CAP_SYS_ADMIN` at startup in zebra, bgpd and
bfdd. With only `NET_ADMIN` added, `cap_set_proc` returned "Operation not
permitted". The lab uses one network namespace per router and has no
namespace-switching requirement. [build-daemons.sh](build-daemons.sh)
removes the extra request from those daemons and from mgmtd on 10.7.1.
FRR still changes to its service user and manages its other capabilities.
The rebuilt daemons use the original images' runtime libraries and CLI.
The binaries differ from the stock packages. This limits comparisons with
previous deployments. No deployment files changed.

| Local image | Daemon source | Image ID |
| --- | --- | --- |
| `oppw-router:8` | Ubuntu source package `8.4.4-1.1ubuntu6.8` with distribution patches | `sha256:9973a8e7bb34991395952790bac267737acb6e406f26076c5892c8db955d30f2` |
| `oppw-router:10` | FRRouting tag `frr-10.7.1` with archive checksum in Dockerfile.router10 | `sha256:7e6d3410da513ba1673da2acb9b70cc767781cf83eff730e48f70c3367703fe9` |

[Build and run instructions](README.md) use Go 1.27.3 for the endpoints
in this run. All four containers used CPUs 24–31 (efficiency cores),
128 CPU shares and only `NET_ADMIN` added, on Linux 7.0.0-48-generic.
The Alpine router also includes `wireguard-tools-wg` 1.0.20250521-r0
and `iptables` 1.8.11-r1.

| Version | Command after `python3 lab.py` | Result |
| --- | --- | --- |
| 10.7.1 | `smoke --version 10.7.1 --profile bfd --helper off` | PASS, including both BFD peers up on each router |
| 8.4.4 | `up --version 8.4.4 --profile tuned --helper on` then `down` | PASS, both routers showed `Helper*` on both peers and 3/9 s negotiated timers |

Both checks reached both tunnel peers. Each router learned a valid path
per peer with local preferences 200/100 and installed the primary route
through `pw-wg0`. Client ping, TCP echo, querygen HTTPS GET and gRPC Report
succeeded. No lab containers or networks remained after cleanup. No fault
was injected and these checks supply no failover measurements.

## CLI and matrix functional checks (2026-12-12 UTC)

These checks ran on the same Linux 7.0.0-48-generic host and rebuilt
routers. All four containers used development CPUs 24–31 (efficiency
cores) and 128 CPU shares. No timings from these runs enter the matrix.

[spelling.py](spelling.py) starts fresh routers for each version, applies
the space form on home, resets the sessions and reads the running config
and both live neighbor modes. It then repeats the check with the hyphenated
control on the same router. Both forms returned success on both versions.

| Version and CLI record | Running GR line after space form | Both home peers | After hyphenated control |
| --- | --- | --- | --- |
| [8.4.4](spelling/8.4.4.json) | none | `Helper*` | `Disable*` |
| [10.7.1](spelling/10.7.1.json) | `bgp graceful-restart disable-eor` | `Helper*` | `Disable*` |

The hyphenated command appeared in both running configurations. On
10.7.1 the earlier `disable-eor` line also remained. The matrix starts
from fresh configurations without the space command.

Short injections exercised every fault using the matrix observers and
reducer. All six traces had successful warmup and fping loss. Both
versions also passed a separate BFD configuration check after the F3b
restart with helper disabled.

| Fault | Version | Profile | Helper | Functional check |
| --- | --- | --- | --- | --- |
| F1a | 8.4.4 | bfd | on | Both routes switched, Hard Reset send logged on cloud |
| F1b | 10.7.1 | bfd | off | Both routes switched, notification send logged on home |
| F2 | 8.4.4 | bfd | off | Both UDP rules counted drops and both routes switched |
| F3a | 8.4.4 | tuned | on | Withdrawals observed, unavailable home bgpd recorded |
| F3b | 10.7.1 | tuned | off | Withdrawals followed by primary restoration and TCP echo |
| F4 | 10.7.1 | bfd | on | Primary retained, BGP counts unchanged, BFD up, GET and Report failures, probe alarm |

Use `python3 matrix.py smoke FAULT --version VERSION --profile PROFILE
--helper MODE --out DIRECTORY` with the table values and a fresh directory
for each check. The CLI records and these functional checks carry no
weight in the five repetitions per cell.

## Timed replay (2026-12-12 UTC)

The [single replay](replay-01/run.json) ran on Linux 7.0.0-48-generic
using the FRR 8.4.4 router and Ubuntu endpoint images above. The host
collector and all four containers shared logical CPUs 0–7 (four performance
cores with SMT) and 16–23 (eight efficiency cores). Containers had 128
CPU shares each. The reserved window ran from 20:28:23 to 20:32:31 UTC,
exited successfully and had no recorded overlap or preemption.
The fault window was 230 s inside that reservation. No application load
ran during the fault. Historical results use a different deployment and
CPU allocation.

## Timed matrix (2026-12-12 to 2026-12-13 UTC)

The collector and all four containers shared logical CPUs 0–7 (four
performance cores with SMT) and 16–23 (eight efficiency cores) on Linux
7.0.0-48-generic. Each container had 128 CPU shares. Both router versions
used the rebuilt daemons above. The [27 reservations](windows.csv) all
exited with status 0 and no recorded overlap or preemption. Each trial's
fault interval fell inside its unit's reservation.

All 270 captures completed across 54 cells, with five matched helper
pairs per profile, fault and version. The 3/9 s and BFD profiles each
account for 120 trials. The 60/180 s profile without BFD accounts for 30.
Capture completion includes outages and application timeouts.

The [trial records](trials.jsonl) contain the inputs and reduced observations
in schedule order. The unit and the record's position within it identify
the numbered raw directory. Recomputing every result from the original
traces with [collect](README.md#rebuild-the-tables) reproduced the saved
records. The full streams stay outside the repository.
