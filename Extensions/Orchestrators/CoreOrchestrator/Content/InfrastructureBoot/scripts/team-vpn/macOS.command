#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin
exec /usr/bin/sudo "$(command -v python3)" -I ./setup.py "$@"
