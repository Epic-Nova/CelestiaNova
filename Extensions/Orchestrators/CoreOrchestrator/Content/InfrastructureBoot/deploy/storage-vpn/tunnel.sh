#!/bin/sh
set -eu
# Inspect only the generated server format. Never print the keys or run hooks.
config=/etc/wireguard/wg0.conf
test -f "$config" && test ! -L "$config" && test "$(stat -c '%u:%a:%h' "$config")" = 0:600:1 || exit 1
awk '
  NR==1 && $0=="[Interface]" {next}
  NR==2 && $0=="Address = 10.77.242.1/24" {next}
  NR==3 && $0=="ListenPort = 51822" {next}
  NR==4 && $0 ~ /^PrivateKey = [A-Za-z0-9+\/]+=$/ {next}
  NR==5 && $0=="" {next}
  NR==6 && $0=="[Peer]" {next}
  NR==7 && $0 ~ /^PublicKey = [A-Za-z0-9+\/]+=$/ {next}
  NR==8 && $0=="AllowedIPs = 10.77.242.2/32" {next}
  {exit 1}
  END {if (NR!=8) exit 1}
' "$config"
# IP forwarding stays disabled. On a multihomed container the input rule also
# prevents packets addressed to the tunnel IP arriving on another interface.
nft -f - <<'RULES'
table inet storage {
    chain input {
        type filter hook input priority filter; policy drop;
        iifname "lo" accept
        iifname "wg0" ip saddr 10.77.242.2 ip daddr 10.77.242.1 tcp dport { 8075, 8091, 8443 } accept
        iifname "wg0" drop
        ip daddr 10.77.242.1 drop
        ct state established,related accept
        udp dport 51822 accept
    }
    chain forward {
        type filter hook forward priority filter; policy drop;
    }
}
RULES
exec /usr/local/bin/tunnel
