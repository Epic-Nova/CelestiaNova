#!/bin/sh
# Run from a locally verified release. No download of bootstrap scripts or enrollment material.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
fail() { printf '%s\n' "$1" >&2; exit 1; }
[ "$(id -u)" = 0 ] || fail 'Run as root'
[ "$#" = 1 ] || fail 'Usage: fleet/install-barebone.sh /absolute/path/to/identity.json'
identity=$1
[ -f "$identity" ] && [ "$(realpath -e -- "$identity")" = "$identity" ] &&
    [ "$(stat -c '%u:%a' -- "$identity")" = 0:600 ] || fail 'Expected a canonical root-owned mode 0600 identity'
grep -Eq '^ID="?ubuntu"?$' /etc/os-release && grep -Eq '^VERSION_ID="?22\.04"?$' /etc/os-release ||
    fail 'Barebone installation requires Ubuntu 22.04'
[ "$(dpkg --print-architecture)" = amd64 ] || fail 'Fleet roles require amd64'
[ -d /run/systemd/system ] || fail 'The host needs systemd'
if systemctl is-active --quiet celestia-fleet.service || systemctl is-enabled --quiet celestia-fleet.service; then
    fail 'Disable the existing fleet daemon before selecting outbound bootstrap'
fi
cd "$(dirname "$0")/.."
dest=/opt/celestia-fleet
conf=/etc/celestia-fleet
cfg=$conf/identity.json
for path in "$conf" "$dest" "$cfg"; do
    [ "$(realpath -m "$path")" = "$path" ] && [ ! -L "$path" ] || fail 'Unexpected installation symlink'
done
if [ "$identity" != "$cfg" ] && [ -e "$cfg" ]; then
    cmp -s "$identity" "$cfg" || fail 'Refusing to overwrite an existing identity'
fi
[ -f fleet_bootstrap.py ] && [ -f fleet_prerequisites.py ] || fail 'Incomplete bootstrap bundle'
helper=fleet/contentforge-bootstrap
set -- python3 libpython3-stdlib ca-certificates gpgv libstdc++6 libssl3 libpcsclite1 iproute2
if [ ! -x "$helper" ]; then
    [ -f ../../Extensions/Core/ContentForge/Source/ArtifactRegistry.cpp ] &&
        [ -d ../../Source/Public ] || fail 'Supply the local ContentForge binary or its trusted sources'
    set -- "$@" g++ libssl-dev
fi
missing=''
for pkg do
    if [ "$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)" != 'install ok installed' ]; then
        missing="$missing $pkg"
    fi
done
if [ -n "$missing" ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get -o APT::Update::Error-Mode=any update
    # Only the fixed distribution package names above can be selected.
    # shellcheck disable=SC2086
    apt-get -y --no-install-recommends --no-remove install $missing
fi
/usr/bin/python3 -I "$PWD/fleet_bootstrap.py" --config "$identity" --check-config
install -d -o root -g root -m 0755 "$dest"
install -d -o root -g root -m 0700 "$conf"
work=$(mktemp -d "$dest/.prepare.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
if [ ! -x "$helper" ]; then
    helper=$work/contentforge-bootstrap
    sh fleet/build-contentforge.sh "$helper"
fi
if systemctl is-active --quiet celestia-bootstrap.timer; then
    systemctl stop celestia-bootstrap.timer
    trap 'rm -rf -- "$work"; systemctl start celestia-bootstrap.timer' EXIT
fi
if [ -f /etc/systemd/system/celestia-bootstrap.service ]; then
    case "$(systemctl show -p ActiveState --value celestia-bootstrap.service)" in
        inactive|failed) ;;
        *) fail 'An existing reconciliation is in progress. Retry when it has finished.' ;;
    esac
fi
install -o root -g root -m 0644 fleet_*.py celestia_release.py role_bundle.py "$dest/"
install -o root -g root -m 0755 "$helper" "$dest/contentforge-bootstrap"
if [ "$identity" != "$cfg" ] && [ ! -e "$cfg" ]; then
    install -o root -g root -m 0600 "$identity" "$cfg"
fi
/usr/bin/python3 -I "$dest/fleet_bootstrap.py" --config "$cfg" --check-config
install -o root -g root -m 0644 fleet/celestia-role@.service fleet/celestia-bootstrap.service \
    fleet/celestia-bootstrap.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now celestia-bootstrap.timer
trap 'rm -rf -- "$work"' EXIT
