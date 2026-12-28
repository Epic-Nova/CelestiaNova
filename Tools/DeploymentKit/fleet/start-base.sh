#!/bin/bash
# Called on the managing host. Only the bootstrap directory crosses into the base.
set -euo pipefail
image="${1:?expected pinned image ID}"
host="${2:?expected enrolled instance name}"
enrolment="$(realpath -e "${3:?expected configuration directory}")"
port="${4:?expected local management port}"
network="${5:?expected private Docker network}"
[[ "$image" =~ ^sha256:[0-9a-f]{64}$ && "$host" =~ ^[a-z0-9][a-z0-9.-]{0,62}$ ]]
[[ "$port" =~ ^[1-9][0-9]{0,4}$ && "$port" -lt 65536 && "$network" != host ]]
[[ -f "$enrolment/host.json" && "$(stat -c '%a' "$enrolment")" == 700 ]]
docker run -d --init --pull=never --restart unless-stopped --name "celestia-$host" \
    --network "$network" --publish "127.0.0.1:$port:9443" --read-only \
    --security-opt=no-new-privileges --cap-drop=ALL --cap-add=CHOWN --cap-add=SETUID \
    --cap-add=SETGID --cap-add=DAC_OVERRIDE --tmpfs /tmp:rw,nosuid,nodev,size=64m \
    --mount "type=bind,src=$enrolment,dst=/etc/celestia-fleet,readonly" \
    --mount "type=volume,src=nova-$host,dst=/var/lib/celestia-fleet" "$image"
