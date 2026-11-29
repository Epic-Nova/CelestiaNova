#!/usr/bin/env bash
set -euo pipefail
umask 077

source_extension=$(cd "$(dirname "$0")/.." && pwd)
source_root=$(cd "$source_extension/../../../.." && pwd)
extension=Extensions/Orchestrators/Database/RedisOrchestrator
base_package=$(realpath "${1:?Pass a Linux Shipping package containing KeyForge and TerminalAgent}")
ftxui_headers=$(realpath "${2:?Pass the FTXUI include directory used for the package}")
work=$(mktemp -d /tmp/redis-orchestrator-test.XXXXXX)
package="$work/package"
deployment="smoke-$(date +%s)-$$"
project="$work/runtime/redis/$deployment"
legacy_container=
compose() {
    docker --context default compose --env-file /dev/null --project-name "celestia-redis-$deployment" \
        -f "$project/compose.yaml" "$@"
}
cleanup() {
    if [[ -n "$legacy_container" ]]; then docker --context default rm -fv "$legacy_container" >> "$work/cleanup.log" 2>&1; fi
    if [[ -f "$project/compose.yaml" ]]; then
        compose down --volumes >> "$work/cleanup.log" 2>&1
    fi
}
trap cleanup EXIT
printf 'Redis smoke logs at %s\n' "$work"

cp -a "$base_package" "$package"
mkdir -p "$package/$extension" "$work/runtime" "$work/credentials"
cp -a "$source_extension/Content" "$source_extension/RedisOrchestrator.json" "$package/$extension/"
g++ -std=c++17 -Wall -Wextra -Werror -fPIC -shared -DRedisOrchestrator_EXPORTS \
    -I"$source_root/Source/Public" -I"$source_root/Source/ThirdParty" -I"$ftxui_headers" \
    -I"$source_root/Extensions/Core/KeyForge/Source" \
    -I"$source_root/Extensions/Core/Agents/TerminalAgent/Source" \
    "$source_extension/Source/RedisOrchestrator.cpp" \
    -L"$package/Binaries" -l:libNovaCore-Production.so -Wl,-rpath,'$ORIGIN' \
    -o "$package/Binaries/libRedisOrchestrator-Production.so"

export CELESTIA_RUNTIME_ROOT="$work/runtime"
export CELESTIA_LOG_DIRECTORY="$work/runtime/logs"
export CREDENTIALS_DIRECTORY="$work/credentials"
export REDIS_PASSWORD=keyforge://redis/smoke-fixture
export REDIS_APPEND_FSYNC=always
export REDIS_MAX_MEMORY_BYTES=67108864
fixture=' smoke $ # = " \ token '
printf '%s' "$fixture" > "$work/credentials/keyforge_redis-smoke-fixture"
cd "$package"
./bin/CelestiaNova --describe-parameters redisorchestrator --json > "$work/parameters.json"
grep -Fq '"choices":["everysec","always"]' "$work/parameters.json"
grep -Fq '"maximum":68719476736' "$work/parameters.json"
cli() {
    timeout 145 ./bin/CelestiaNova --load-extension redisorchestrator --run-once \
        --status-file "$work/status.json" "$@" >> "$work/cli.log" 2>&1
}
redis() {
    compose exec -T redis /bin/sh -ec '
        IFS= read -r record < "$REDIS_PASSWORD_FILE"
        REDISCLI_AUTH=${record#REDIS_PASSWORD=} redis-cli -e --raw "$@"
    ' redis-client "$@"
}

cli --redis-validate "$deployment"
test ! -e "$project"
if REDIS_PASSWORD=literal cli --redis-validate "$deployment"; then exit 1; fi
if REDIS_APPEND_FSYNC=no cli --redis-validate "$deployment"; then exit 1; fi
if REDIS_MAX_MEMORY_BYTES=68719476737 cli --redis-validate "$deployment"; then exit 1; fi
if cli --redis-validate '../outside'; then exit 1; fi

cli --redis-apply "$deployment"
cli --redis-probe "$deployment"
grep -Fq 'Authenticated PING and AOF readiness passed' "$work/status.json"
test "$(stat -c %a "$project/secrets/.env")" = 600
test -z "$(compose port redis 6379 2>/dev/null || true)"
test "$(docker network inspect -f '{{.Internal}}' "celestia-redis-${deployment}_private")" = true
if docker inspect "$(compose ps -q redis)" | grep -Fq 'REDIS_PASSWORD='; then exit 1; fi
compose exec -T redis redis-cli --raw ping | grep -q '^NOAUTH '
redis INFO memory | tr -d '\r' | grep -Fx 'maxmemory:67108864'
test "$(redis SET smoke:key retained)" = OK

if REDIS_MAX_MEMORY_BYTES=0 cli --redis-apply "$deployment"; then exit 1; fi
cli --redis-stop "$deployment"
if cli --redis-probe "$deployment"; then exit 1; fi
compose rm --force redis
cli --redis-apply "$deployment"
test "$(redis GET smoke:key)" = retained
if grep -Fqs -- "$fixture" "$work/cli.log" "$project/compose.yaml"; then exit 1; fi

image=$(docker inspect -f '{{.Image}}' "$(compose ps -q redis)")
legacy_container=$(REDIS_PASSWORD="$fixture" docker --context default run -d --network none --env REDIS_PASSWORD \
    --tmpfs /data --entrypoint /bin/sh --mount "type=bind,src=$project/redis-start.sh,dst=/opt/redis-start.sh,readonly" \
    "$image" /opt/redis-start.sh)
timeout 15 bash -c '
    until docker --context default exec "$1" /bin/sh -ec '\''test "$(REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping)" = PONG'\''; do
        sleep 1
    done
' check-legacy "$legacy_container"
printf 'Redis native lifecycle, typed validation, private network, authentication, volume persistence and legacy startup passed.\n'
