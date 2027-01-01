#!/bin/sh
# Install local files only. Enrolment material is provisioned separately.
set -eu
cd "$(dirname "$0")/.."
dest=/opt/celestia-fleet
install -d -m 0755 "$dest"
install -d -m 0700 /etc/celestia-fleet
install -m 0644 fleet_*.py celestia_release.py celest_batch.py role_bundle.py "$dest/"
install -m 0755 fleet/contentforge-bootstrap "$dest/"
install -m 0644 fleet/celestia-fleet.service fleet/celestia-role@.service /etc/systemd/system/
systemctl daemon-reload
