#!/usr/bin/env bash
# Import only into new private repositories owned by Epic-Nova. Never overwrite an existing branch.
set -euo pipefail
cd "$(dirname "$0")"
for name in Auth DNS VPN Services Sites; do
  repo="Nova-Dashboard-$name"
  if [[ ! -d "$repo/.git" ]]; then git clone -q "$repo.bundle" "$repo"; fi
  git -C "$repo" fsck --no-dangling
  if [[ "${1:-}" == "--publish" ]]; then
    url="https://github.com/Epic-Nova/$repo.git"
    if ! gh repo view "Epic-Nova/$repo" --json isPrivate >/dev/null 2>&1; then
      gh repo create "Epic-Nova/$repo" --private
    fi
    [[ "$(gh repo view "Epic-Nova/$repo" --json isPrivate --jq .isPrivate)" == true ]]
    if git -C "$repo" ls-remote --exit-code "$url" refs/heads/main >/dev/null; then
      [[ "$(git -C "$repo" ls-remote "$url" refs/heads/main | cut -f1)" == "$(git -C "$repo" rev-parse main)" ]] || exit 1
    else
      git -C "$repo" push "$url" main:refs/heads/main
    fi
  fi
done
