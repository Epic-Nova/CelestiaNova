#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v cargo >/dev/null 2>&1; then
    echo "Install Rust 1.88+ with cargo, for example with brew install rust."
    exit 1
fi
exec cargo run --release --locked -- "$@"
