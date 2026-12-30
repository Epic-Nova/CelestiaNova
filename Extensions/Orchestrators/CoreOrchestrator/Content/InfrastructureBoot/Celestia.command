#!/bin/bash
set -eu
root=$(cd -P -- "$(dirname -- "$0")/../../../../.." && pwd)
if [ ! -f "$root/Celestia.command" ]; then
  echo 'Build from the CelestiaNova source folder, or open Plan in the installed Celestia Nova client.' >&2
  exit 1
fi
exec /bin/bash "$root/Celestia.command" "$@"
