#!/usr/bin/env bash
set -euo pipefail
umask 077

package=$(realpath "${1:?Usage: smoke-linux.sh /path/to/packaged/CelestiaNova}")
work=$(mktemp -d /tmp/celestia-astrascale.XXXXXX)
mkdir "$work/runtime"
export CELESTIA_RUNTIME_ROOT="$work/runtime"
export CELESTIA_LOG_DIRECTORY="$work/runtime/logs"
export ASTRASCALE_SHARD_ID=scale-fixture
export ASTRASCALE_PROFILE_FILE="$work/profile.json"
cat > "$ASTRASCALE_PROFILE_FILE" <<'JSON'
{
    "shard_id": "scale-fixture",
    "scaling": {
        "enabled": true,
        "cpu_millicores": {"minimum": 250, "maximum": 750, "step": 100},
        "memory_bytes": {"minimum": 67108864, "maximum": 268435456, "step": 67108864},
        "scale_up_percent": 65,
        "consecutive_samples": 3,
        "max_sample_age_seconds": 30
    }
}
JSON

docker_cmd=(docker --host unix:///var/run/docker.sock)
container=
cleanup() {
    if [[ "$container" =~ ^[0-9a-f]{64}$ ]]; then
        "${docker_cmd[@]}" container stop --time 1 "$container" >/dev/null
    fi
    printf 'Fixture logs: %s\n' "$work"
}
trap cleanup EXIT

cd "$package"
cli() {
    timeout 60 ./bin/CelestiaNova --load-extension astrascalecore --run-once \
        --status-file "$work/status.json" "$1" "$2" > "$work/${1#--}.log" 2>&1
}
assert_status() {
    python3 - "$work/status.json" "$1" "$2" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as output:
    snapshot = json.load(output)
scaling, = [entry for entry in snapshot["extensions"] if entry["id"] == "astrascalecore"]
health = scaling["health"]
assert scaling["loaded"] and health["status"] == sys.argv[2], scaling
assert sys.argv[3] in health["summary"] and health["updatedAtUtc"], health
PY
}

cli --astrascale-validate-profile scale-fixture
assert_status healthy 'enables vertical scaling advice'
if ASTRASCALE_SHARD_ID=foreign-shard cli --astrascale-validate-profile foreign-shard; then
    echo 'AstraScale accepted a profile for a different Shard.' >&2
    exit 1
fi
assert_status degraded 'profile was rejected'

image=mariadb:11@sha256:c4124d1afa875e47f2892edf26b482fa54f796e2f342d3717a04ca091a22a9bd
container=$("${docker_cmd[@]}" run --pull never --detach --rm --network none --read-only --cap-drop all \
    --security-opt no-new-privileges --cpus 0.5 --memory 128m \
    --label com.epicnova.celestia.shard=scale-fixture --entrypoint sh "$image" -c 'while :; do :; done')
cli --astrascale-preview "$container"
assert_status healthy 'Vertical scaling preview: increase'
python3 - "$work/astrascale-preview.log" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as output:
    results = [json.loads(line) for line in output if line.startswith('{"current":')]
assert results == [{
    "current": {"cpu_millicores": 500, "memory_bytes": 134217728},
    "outcome": "increase",
    "recommended": {"cpu_millicores": 600, "memory_bytes": 134217728},
}], results
PY
test "$("${docker_cmd[@]}" container inspect --format '{{.HostConfig.NanoCpus}}:{{.HostConfig.Memory}}' "$container")" \
    = '500000000:134217728'
sed 's/scale-fixture/foreign-shard/g' "$ASTRASCALE_PROFILE_FILE" > "$work/foreign.json"
if ASTRASCALE_PROFILE_FILE="$work/foreign.json" ASTRASCALE_SHARD_ID=foreign-shard cli --astrascale-preview "$container"; then
    echo 'AstraScale observed a container assigned to a different Shard.' >&2
    exit 1
fi
printf 'AstraScale Shard binding, measured CPU recommendation, and read-only execution passed.\n'
