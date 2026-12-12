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
