#!/usr/bin/env bash
set -euo pipefail
umask 077

source_extension=$(cd "$(dirname "$0")/.." && pwd)
source_root=$(cd "$source_extension/../../../.." && pwd)
extension=Extensions/Orchestrators/Networking/WireGuardOrchestrator
base_package=$(realpath "${1:?Pass a Linux Shipping package with KeyForge and TerminalAgent}")
ftxui_headers=$(realpath "${2:?Pass the FTXUI include directory used for the package}")
work=$(mktemp -d /tmp/wireguard-orchestrator-test.XXXXXX)
package="$work/package"
image=${WIREGUARD_TEST_IMAGE:-infrastructureboot/wireguard:local}
fixture_network="celestia-wireguard-smoke-$$-$(date +%s)"
network_id=
peer_a=
peer_b=
docker_local() { docker --context default "$@"; }
cleanup() {
    if [[ -n "$peer_a" ]]; then docker_local rm -fv "$peer_a" >> "$work/cleanup.log" 2>&1; fi
    if [[ -n "$peer_b" ]]; then docker_local rm -fv "$peer_b" >> "$work/cleanup.log" 2>&1; fi
    if [[ -n "$network_id" ]]; then docker_local network rm "$network_id" >> "$work/cleanup.log" 2>&1; fi
    rm -f "$work/credentials/keyforge_wireguard-smoke-a" "$work/credentials/keyforge_wireguard-smoke-b" \
        "$work/runtime/wireguard/smoke-a/wg0.conf" "$work/runtime/wireguard/smoke-b/wg0.conf"
}
trap cleanup EXIT
printf 'WireGuard smoke logs at %s\n' "$work"

cp -a "$base_package" "$package"
mkdir -p "$package/$extension" "$work/runtime" "$work/credentials"
cp -a "$source_extension/Content" "$source_extension/WireGuardOrchestrator.json" "$package/$extension/"
g++ -std=c++17 -Wall -Wextra -Werror -fPIC -shared -DWireGuardOrchestrator_EXPORTS \
    -I"$source_root/Source/Public" -I"$source_root/Source/ThirdParty" -I"$ftxui_headers" \
    -I"$source_root/Extensions/Core/KeyForge/Source" \
    -I"$source_root/Extensions/Core/Agents/TerminalAgent/Source" \
    "$source_extension/Source/WireGuardOrchestrator.cpp" \
    -L"$package/Binaries" -l:libNovaCore-Production.so -Wl,-rpath,'$ORIGIN' \
    -o "$package/Binaries/libWireGuardOrchestrator-Production.so"

export CELESTIA_RUNTIME_ROOT="$work/runtime"
export CELESTIA_LOG_DIRECTORY="$work/runtime/logs"
export CREDENTIALS_DIRECTORY="$work/credentials"
export WIREGUARD_LISTEN_PORT=51820 WIREGUARD_KEEPALIVE_SECONDS=1
key_a="$CREDENTIALS_DIRECTORY/keyforge_wireguard-smoke-a"
key_b="$CREDENTIALS_DIRECTORY/keyforge_wireguard-smoke-b"
wg_key() { docker_local run --rm -i --pull never --network none --entrypoint wg "$image" "$1"; }
wg_key genkey > "$key_a"
wg_key genkey > "$key_b"
public_a=$(wg_key pubkey < "$key_a")
public_b=$(wg_key pubkey < "$key_b")

cd "$package"
./bin/CelestiaNova --describe-parameters wireguardorchestrator --json > "$work/parameters.json"
grep -Fq '"key":"WIREGUARD_PRIVATE_KEY"' "$work/parameters.json"
cli() {
    timeout 20 ./bin/CelestiaNova --load-extension wireguardorchestrator --run-once \
        --status-file "$work/status.json" "$@" >> "$work/cli.log" 2>&1
}

export WIREGUARD_ADDRESS=10.207.43.1/30 WIREGUARD_PEER_ADDRESS=10.207.43.2
export WIREGUARD_PEER_ENDPOINT=192.168.219.3:51820 WIREGUARD_PEER_PUBLIC_KEY="$public_b"
export WIREGUARD_PRIVATE_KEY=keyforge://wireguard/smoke-a
cli --wireguard-validate smoke-a
cli --wireguard-preview smoke-a
test ! -e "$CELESTIA_RUNTIME_ROOT/wireguard"
grep -Fq 'Table = off' "$work/cli.log"
grep -Fq 'AllowedIPs = 10.207.43.2/32' "$work/cli.log"
if grep -Fqs -f "$key_a" "$work/cli.log"; then exit 1; fi
if WIREGUARD_ADDRESS=0.0.0.0/0 cli --wireguard-validate smoke-a; then exit 1; fi
if WIREGUARD_ADDRESS=10.207.043.1/30 cli --wireguard-validate smoke-a; then exit 1; fi
if WIREGUARD_PEER_ADDRESS=10.207.43.3 cli --wireguard-validate smoke-a; then exit 1; fi
if WIREGUARD_PEER_ENDPOINT= cli --wireguard-validate smoke-a; then exit 1; fi
if WIREGUARD_PEER_PUBLIC_KEY=bad cli --wireguard-validate smoke-a; then exit 1; fi
if WIREGUARD_PRIVATE_KEY=literal cli --wireguard-validate smoke-a; then exit 1; fi
if cli --wireguard-probe all; then exit 1; fi
if cli --wireguard-probe wg-missing-42; then exit 1; fi
grep -Fq 'Local WireGuard status is unavailable' "$work/status.json"

cli --wireguard-prepare smoke-a
cli --wireguard-prepare smoke-a
if WIREGUARD_LISTEN_PORT=52820 cli --wireguard-prepare smoke-a; then exit 1; fi
export WIREGUARD_ADDRESS=10.207.43.2/30 WIREGUARD_PEER_ADDRESS=10.207.43.1
export WIREGUARD_PEER_ENDPOINT=192.168.219.2:51820 WIREGUARD_PEER_PUBLIC_KEY="$public_a"
export WIREGUARD_PRIVATE_KEY=keyforge://wireguard/smoke-b
cli --wireguard-prepare smoke-b
test "$(stat -c %a "$CELESTIA_RUNTIME_ROOT/wireguard/smoke-a/wg0.conf")" = 600
test -z "$(find "$CELESTIA_RUNTIME_ROOT/wireguard" -type f -name '.env' -print)"
if grep -Fqs -f "$key_b" "$work/cli.log"; then exit 1; fi

network_id=$(docker_local network create --internal --subnet 192.168.219.0/28 "$fixture_network")
tunnel="$source_extension/Content/InfrastructureBoot/tunnel"
start_peer() {
    docker_local run -d --pull never --network "$network_id" --ip "$2" --init --read-only \
        --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges:true \
        --sysctl net.ipv4.ip_forward=0 --sysctl net.ipv6.conf.all.forwarding=0 \
        --tmpfs /run:noexec,nosuid,nodev,mode=0700 \
        --mount "type=bind,src=$CELESTIA_RUNTIME_ROOT/wireguard/$1,dst=/etc/wireguard,readonly" \
        --mount "type=bind,src=$tunnel,dst=/usr/local/bin/tunnel,readonly" \
        --entrypoint /bin/sh "$image" /usr/local/bin/tunnel
}
peer_a=$(start_peer smoke-a 192.168.219.2)
peer_b=$(start_peer smoke-b 192.168.219.3)
ready=
for attempt in {1..20}; do
    if [[ "$(docker_local inspect -f '{{.State.Running}}' "$peer_a")" != true ||
          "$(docker_local inspect -f '{{.State.Running}}' "$peer_b")" != true ]]; then
        break
    fi
    if docker_local exec "$peer_a" /bin/sh /usr/local/bin/tunnel health &&
       docker_local exec "$peer_b" /bin/sh /usr/local/bin/tunnel health; then
        ready=yes
        break
    fi
    sleep 1
done
if [[ -z "$ready" ]]; then
    docker_local logs "$peer_a" > "$work/peer-a.log" 2>&1 || true
    docker_local logs "$peer_b" > "$work/peer-b.log" 2>&1 || true
    printf 'The isolated kernel peers did not complete a handshake. See the peer logs.\n' >&2
    exit 1
fi
test "$(docker_local exec "$peer_a" /bin/sh /usr/local/bin/tunnel status wg0)" = healthy
test "$(docker_local exec "$peer_b" /bin/sh /usr/local/bin/tunnel status wg0)" = healthy
printf 'Typed validation, redacted preview, protected KeyForge setup and both isolated WireGuard handshakes passed.\n'
