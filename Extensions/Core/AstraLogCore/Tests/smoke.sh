#!/usr/bin/env bash
set -euo pipefail
umask 077

source_extension=$(cd "$(dirname "$0")/.." && pwd)
source_root=$(cd "$source_extension/../../.." && pwd)
base_package=$(realpath "${1:?Pass a Linux Shipping package}")
work=$(mktemp -d /tmp/astralogcore-test.XXXXXX)
package="$work/package"
printf 'AstraLogCore smoke logs at %s\n' "$work"
cp -a "$base_package" "$package"
mkdir -p "$package/Extensions/Core/AstraLogCore" "$work/harness" "$work/snapshot" "$work/unsafe" "$work/runtime"
cp "$source_extension/AstraLogCore.json" "$package/Extensions/Core/AstraLogCore/"

core_library=$(ldd "$package/bin/CelestiaNova" | awk '$1 ~ /^libNovaCore-[[:alnum:]]+\.so$/ { print $1 }')
case "$core_library" in
    libNovaCore-Shipping.so|libNovaCore-Production.so) ;;
    *) printf 'Expected a Shipping or Production NovaCore library.\n' >&2; exit 1 ;;
esac
collector_library="libAstraLogCore${core_library#libNovaCore}"

g++ -std=c++17 -Wall -Wextra -Werror -fPIC -shared -DAstraLogCore_EXPORTS \
    -I"$source_root/Source/Public" "$source_extension/Source/AstraLogCore.cpp" \
    -L"$package/Binaries" "-l:$core_library" -Wl,-rpath,'$ORIGIN' \
    -o "$package/Binaries/$collector_library"
g++ -std=c++17 -Wall -Wextra -Werror -pthread -I"$source_root/Source/Public" \
    -I"$source_extension/Source" "$source_extension/Tests/AstraLogCoreSmoke.cpp" \
    -L"$package/Binaries" "-l:$collector_library" "-l:$core_library" \
    -Wl,-rpath,"$package/Binaries" -o "$work/collector-test"

export CELESTIA_RUNTIME_ROOT="$work/runtime"
export CELESTIA_LOG_DIRECTORY="$work/runtime/logs"
export CELESTIA_ASTRALOG_DIRECTORY="$work/harness"
timeout 20 "$work/collector-test"
test "$(stat -c %a "$work/harness/astralog.jsonl")" = 600
test -z "$(find "$work/harness" -name '*.tmp' -print)"
python3 - "$work/harness/astralog.jsonl" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    rows = [json.loads(line) for line in stream]
assert len(rows) == 4096
assert all(row["schema_version"] == 1 and row["source_instance"] == "local" for row in rows)
assert all(
    row["severity"] == "Warning" and row["message"] == "[redacted]"
    and row["source_extension"] == "local-extension"
    for row in rows[:-1]
)
assert rows[-1]["message"] == "collector stopped"
PY

cd "$package"
cli() {
    timeout 20 ./bin/CelestiaNova --load-extension astralogcore --run-once \
        --status-file "$work/status.json" "$@" >> "$work/cli.log" 2>&1
}
printf 'interrupted pending snapshot\n' > "$work/snapshot/.astralog.tmp"
CELESTIA_ASTRALOG_DIRECTORY="$work/snapshot" cli --astralog-flush
grep -Fq 'Last local snapshot succeeded' "$work/status.json"
grep -Fq 'NovaLog metadata attached' "$work/status.json"
test "$(stat -c %a "$work/snapshot/astralog.jsonl")" = 600
test ! -e "$work/snapshot/.astralog.tmp"
python3 - "$work/snapshot/astralog.jsonl" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    rows = [json.loads(line) for line in stream]
novalog = [row for row in rows if row["source_extension"] == "nova-log"]
assert any(row["severity"] == "Log" for row in novalog)
assert all(row["source_instance"] == "local" and row["message"] == "[redacted]" for row in novalog)
PY
ln -s "$work/snapshot" "$work/directory-link"
if CELESTIA_ASTRALOG_DIRECTORY="$work/directory-link/" cli --astralog-flush; then exit 1; fi
printf 'preserve me\n' > "$work/target"
ln -s "$work/target" "$work/unsafe/astralog.jsonl"
if CELESTIA_ASTRALOG_DIRECTORY="$work/unsafe" cli --astralog-flush; then exit 1; fi
grep -Fq 'Local snapshot failed' "$work/status.json"
test -L "$work/unsafe/astralog.jsonl"
test "$(cat "$work/target")" = 'preserve me'
chmod 0755 "$work/unsafe"
if CELESTIA_ASTRALOG_DIRECTORY="$work/unsafe" cli --astralog-flush; then exit 1; fi
if CELESTIA_ASTRALOG_DIRECTORY= cli --astralog-flush; then exit 1; fi
grep -Fq 'Local snapshot disabled' "$work/status.json"
printf 'AstraLogCore NovaLog subscription, redaction, bounds, concurrent writes, atomic snapshot and unavailable sink status passed.\n'
