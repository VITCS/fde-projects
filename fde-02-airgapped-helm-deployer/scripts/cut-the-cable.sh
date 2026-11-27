#!/usr/bin/env bash
# LOCAL SIMULATION of "a VPC with no internet gateway and no NAT gateway".
# Inside every kind node we add a firewall chain that only allows private
# addresses and REJECTS everything else, for the node itself (OUTPUT) and for
# every pod on it (FORWARD). We do it for IPv4 AND IPv6: forgetting IPv6 is the
# classic air-gap leak (a dual-stack host happily reaches the internet over v6).
#   ./scripts/cut-the-cable.sh          cut
#   ./scripts/cut-the-cable.sh --undo   reconnect
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"
need docker kind
CLUSTER="${CLUSTER:-airgap}"

# Private ranges per IP family. Everything outside them counts as "the internet".
V4_PRIVATE="10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 127.0.0.0/8"
V6_PRIVATE="fc00::/7 fe80::/10 ::1/128" # unique-local, link-local, loopback

for node in $(kind get nodes --name "$CLUSTER"); do
  for fam in iptables:"$V4_PRIVATE" ip6tables:"$V6_PRIVATE"; do
    ipt="${fam%%:*}" nets="${fam#*:}"
    if [[ "${1:-}" == "--undo" ]]; then
      docker exec "$node" sh -c "$ipt -D OUTPUT -j AIRGAP 2>/dev/null; $ipt -D FORWARD -j AIRGAP 2>/dev/null; $ipt -F AIRGAP 2>/dev/null; $ipt -X AIRGAP 2>/dev/null; true"
      continue
    fi
    docker exec "$node" sh -euc "
      $ipt -N AIRGAP 2>/dev/null || $ipt -F AIRGAP
      $ipt -A AIRGAP -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN  # replies to allowed traffic
      for net in $nets; do $ipt -A AIRGAP -d \$net -j RETURN; done         # private = inside the 'VPC'
      $ipt -A AIRGAP -j REJECT                                              # everything else: the internet
      $ipt -C OUTPUT -j AIRGAP 2>/dev/null || $ipt -I OUTPUT 1 -j AIRGAP
      $ipt -C FORWARD -j AIRGAP 2>/dev/null || $ipt -I FORWARD 1 -j AIRGAP
    "
  done
  if [[ "${1:-}" == "--undo" ]]; then warn "$node reconnected to the internet"; else ok "$node: public egress cut ✂ (IPv4 + IPv6)"; fi
done
