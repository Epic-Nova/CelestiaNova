#!/bin/sh
set -eu
# Apply only to a private copy of the exact Go module already verified by go.sum.
case "$1" in /*) ;; *) echo "Output path must be absolute" >&2; exit 2 ;; esac
work=$(mktemp -d)
go mod download github.com/openshift/coredns-mdns/v4
src=$(go list -m -f '{{.Dir}}' github.com/openshift/coredns-mdns/v4)
cp -R "$src" "$work/mdns"
chmod -R u+w "$work/mdns"
patchfile="$PWD/mdns.patch"
(cd "$work/mdns" && git apply --no-index --unidiff-zero "$patchfile")
cp go.mod go.sum main.go "$work"
(
  cd "$work"
  go mod edit -replace github.com/openshift/coredns-mdns/v4=./mdns
  CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false -ldflags="-s -w" -o "$1" .
  go mod verify
)
"$1" -plugins | grep -Fxq hosts
"$1" -plugins | grep -Fxq mdns
"$1" -plugins | grep -Fxq recursor
