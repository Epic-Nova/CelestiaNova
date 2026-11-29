#!/usr/bin/env bash
# Legacy file-key signing is intentionally disabled. Production releases must
# be signed by the pinned OpenPGP key on the configured YubiKey.
set -euo pipefail
echo "Refusing legacy private-key-file signing." >&2
echo "Use Tools/DeploymentKit/package_and_deploy.py with a provisioned YubiKey, pinned fingerprint/card serial, and HTTPS release server." >&2
echo "The private release key must never exist as a PEM file or leave the YubiKey." >&2
exit 78
