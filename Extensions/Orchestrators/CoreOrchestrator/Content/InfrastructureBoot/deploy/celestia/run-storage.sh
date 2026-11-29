#!/bin/sh
set -eu

install -d -m 0700 -o "$STORAGE_UID" -g "$STORAGE_GID" /var/lib/celestia-storage
install -m 0600 -o "$STORAGE_UID" -g "$STORAGE_GID" /run/input/workload-verifier /run/celestia/workload-verifier
install -m 0600 -o "$STORAGE_UID" -g "$STORAGE_GID" /run/input/item-definitions.json /run/celestia/item-definitions.json
if [ -n "${STORAGE_CATALOG_TOKEN_FILE:-}" ]; then
    install -m 0600 -o "$STORAGE_UID" -g "$STORAGE_GID" /run/input/catalog.token "$STORAGE_CATALOG_TOKEN_FILE"
fi

# This role has a single interface on the private Compose control network.
STORAGE_BIND_ADDRESS=$(getent ahostsv4 "$(hostname)" | awk 'NR == 1 { print $1 }')
test -n "$STORAGE_BIND_ADDRESS"
export STORAGE_BIND_ADDRESS

exec setpriv --reuid "$STORAGE_UID" --regid "$STORAGE_GID" --clear-groups --no-new-privs \
    /opt/celestianova/bin/CelestiaNova "$@"
