#!/bin/sh
set -eu
umask 077
# Root-only bootstrap copies the single dedicated agent credential into a
# private Linux runtime directory, then permanently drops to the app user.
install -d -m 0700 -o sail -g sail /run/celestia
install -m 0400 -o sail -g sail /run/secrets/celestia-client-bootstrap /run/celestia/client.json
if [ -f /run/secrets/celestia-status-bootstrap ]; then
    install -m 0400 -o sail -g sail /run/secrets/celestia-status-bootstrap /run/celestia/status-reporter.json
fi
exec gosu sail /opt/celestianova/bin/celestia-agent --config /etc/celestianova/agent.json
