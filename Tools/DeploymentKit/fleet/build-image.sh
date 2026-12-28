#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT
python3 -m pip download --only-binary=:all: --no-deps --require-hashes -r fleet/requirements.txt -d "$stage"
sh fleet/build-contentforge.sh "$stage/contentforge-bootstrap"
options=()
if [[ -n "${CODEX_PROXY_CERT:-}" ]]; then
    options+=(--secret "id=proxy_ca,src=$CODEX_PROXY_CERT")
fi
docker build "${options[@]}" --build-context "wheels=$stage" -f fleet/Dockerfile -t "${1:-celestia-base:staging}" .
