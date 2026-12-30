#!/bin/bash
set -eu
umask 077
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v brew >/dev/null; then
  base=$(brew --prefix)
  export PATH="$base/opt/openssh/bin:$base/opt/python/libexec/bin:$base/opt/node/bin:$PATH"
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info<(3,10))' || ! node -e 'process.exit(+process.versions.node.split(".")[0]<22?1:0)'; then
  echo 'Install Python 3.10+ and Node 22+ first. See MAC-SETUP.md.'
  exit 1
fi
exec python3 -B scripts/owner_launcher.py "${1:-$HOME/.celestia-owner}"
