#!/bin/sh
set -eu

install -d -m 0700 -o 65532 -g 65532 /run/providers /run/providers/packages
for name in host.json primary-host.token gateway-host.token mesh-writer-id mesh-writer-secret totp-enrollment-key; do
    install -m 0400 -o 65532 -g 65532 "/run/provider-input/$name" "/run/providers/$name"
done
for package in /run/provider-packages/*.php; do
    install -m 0400 -o 65532 -g 65532 "$package" "/run/providers/packages/${package##*/}"
done

exec setpriv --reuid 65532 --regid 65532 --clear-groups --no-new-privs \
    /usr/bin/python3 /opt/provider-host/provider_host.py "$@"
