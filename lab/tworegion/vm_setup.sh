#!/usr/bin/env bash
# On-VM helper for the two-region lab. Run as root (sudo) from /opt/pathwatch/lab:
#   vm_setup.sh install          apt packages, with retries; ready marker only if all succeeded
#   vm_setup.sh keys             create WireGuard keys if missing; prints PUBLIC keys only
#   vm_setup.sh apply <dir>      secondary IP, policy route, service /32, tunnels, FRR (+ echo on b)
#   vm_setup.sh verify           JSON {bgp:{peer:state}, bfd:{peer:status}}; exit 0 iff all up
#   vm_setup.sh profile <name>   switch both neighbours to BFD profile <name> (run on both VMs)
#   vm_setup.sh versions         JSON of software versions for the evidence manifest
set -euo pipefail
MARKER=/var/lib/pathwatch/installed.ok
PKGS=(frr frr-pythontools wireguard-tools nghttp2-client jq iptables iproute2 python3 sysstat openssl)

retry() {  # retry <tries> <command...>
  local n=$1 i; shift
  for ((i = 1; i <= n; i++)); do
    "$@" && return 0
    echo "attempt $i/$n failed: $*" >&2
    sleep $((i * 10))
  done
  return 1
}

dev() { ip -o -4 route show default | awk '{print $5; exit}'; }

case "${1:-}" in
install)
  rm -f "$MARKER"
  export DEBIAN_FRONTEND=noninteractive
  retry 5 apt-get -o DPkg::Lock::Timeout=300 update -q
  retry 5 apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends "${PKGS[@]}"
  for b in vtysh wg wg-quick h2load jq iptables pidstat; do command -v "$b" >/dev/null; done
  mkdir -p "$(dirname "$MARKER")"
  date -u +%FT%TZ > "$MARKER"   # reached only if every step above succeeded (set -e)
  echo "install ok" ;;

keys)
  umask 077
  mkdir -p /etc/wireguard
  for i in pw-wg0 pw-wg1; do
    [ -s "/etc/wireguard/$i.key" ] || wg genkey > "/etc/wireguard/$i.key"
    chmod 600 "/etc/wireguard/$i.key"
    printf '%s %s\n' "$i" "$(wg pubkey < "/etc/wireguard/$i.key")"
  done ;;

apply)
  [ -f "$MARKER" ] || { echo "install has not completed; refusing to configure" >&2; exit 1; }
  src=${2:?usage: apply <dir>}
  # shellcheck disable=SC1091
  . "$src/site.env"
  [ "$src/site.env" -ef /opt/pathwatch/lab/site.env ] || install -m 644 "$src/site.env" /opt/pathwatch/lab/site.env
  d=$(dev)
  # Second IP-config: Azure maps it to public IP 2; the OS must carry the address itself.
  ip addr replace "$PW_IP2/$PW_PREFIX_LEN" dev "$d"
  # Path-2 tunnel packets carry FwMark and leave from the secondary address.
  ip route replace default via "$PW_GATEWAY" dev "$d" src "$PW_IP2" table "$PW_FWMARK2"
  ip rule show | grep -q "fwmark 0x$(printf '%x' "$PW_FWMARK2") lookup $PW_FWMARK2" \
    || ip rule add fwmark "$PW_FWMARK2" lookup "$PW_FWMARK2" priority 1000
  # Service address (prober source on a, echo target on b) on a dummy link FRR announces.
  ip link show pw-svc >/dev/null 2>&1 || ip link add pw-svc type dummy
  ip link set pw-svc up
  ip addr replace "$PW_SERVICE/32" dev pw-svc
  # Loose reverse-path check: replies may return on the other tunnel during a switch.
  for k in all default "$d"; do sysctl -qw "net.ipv4.conf.$k.rp_filter=2"; done
  install -m 600 "$src/pw-wg0.conf" "$src/pw-wg1.conf" /etc/wireguard/
  for i in pw-wg0 pw-wg1; do
    ip link show "$i" >/dev/null 2>&1 && wg-quick down "$i"
    wg-quick up "$i"
    sysctl -qw "net.ipv4.conf.$i.rp_filter=2"
  done
  sed -i -e 's/^bgpd=no/bgpd=yes/' -e 's/^bfdd=no/bfdd=yes/' /etc/frr/daemons
  install -o frr -g frr -m 640 "$src/frr.conf" /etc/frr/frr.conf
  install -d -o frr -g frr -m 755 /var/log/frr
  systemctl restart frr
  # Drill cut chain (empty = no cut); jumps are first in INPUT/OUTPUT.
  iptables -N PW-CUT 2>/dev/null || iptables -F PW-CUT
  for c in INPUT OUTPUT; do iptables -C "$c" -j PW-CUT 2>/dev/null || iptables -I "$c" 1 -j PW-CUT; done
  if [ "$PW_SITE" = b ]; then
    systemctl stop pw-udp-echo 2>/dev/null || true
    systemctl reset-failed pw-udp-echo 2>/dev/null || true
    systemd-run --unit pw-udp-echo --property=Restart=always \
      /usr/bin/python3 /opt/pathwatch/lab/udp_echo.py --bind "$PW_SERVICE" --port "$PW_PROBE_PORT"
  fi
  echo "apply ok (site $PW_SITE)" ;;

verify)
  bgp=$(vtysh -c 'show bgp ipv4 unicast summary json')
  bfd=$(vtysh -c 'show bfd peers json')
  jq -cn --argjson bgp "$bgp" --argjson bfd "$bfd" '
    {bgp: ($bgp.peers // {} | with_entries(.value = .value.state)),
     bfd: ($bfd | map({key: .peer, value: .status}) | from_entries)}
    | . + {ok: ((.bgp | length) == 2 and (.bfd | length) == 2
                and all(.bgp[]; . == "Established") and all(.bfd[]; . == "up"))}' \
    | tee /dev/stderr | jq -e '.ok' >/dev/null ;;

profile)
  name=${2:?usage: profile <name>}
  . /opt/pathwatch/lab/site.env
  vtysh -c 'configure terminal' -c "router bgp $PW_ASN" \
    -c "neighbor $PW_PEER_TUNNEL1 bfd profile $name" \
    -c "neighbor $PW_PEER_TUNNEL2 bfd profile $name"
  vtysh -c 'show bfd peers json' | jq -c 'map({peer, status, "transmit-interval", "receive-interval", "detect-multiplier"})' ;;

versions)
  jq -n --arg frr "$(vtysh -c 'show version' | head -1)" \
    --arg wg "$(wg --version)" --arg kernel "$(uname -r)" --arg arch "$(uname -m)" \
    --arg h2load "$(h2load --version 2>&1 | head -1)" --arg python "$(python3 --version)" \
    --arg iproute "$(ip -V)" --arg os "$(. /etc/os-release; echo "$PRETTY_NAME")" \
    '{frr:$frr, wireguard_tools:$wg, kernel:$kernel, arch:$arch, h2load:$h2load,
      python:$python, iproute2:$iproute, os:$os}' ;;

*) sed -n '2,8p' "$0"; exit 2 ;;
esac
