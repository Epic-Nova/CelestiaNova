#!/usr/bin/env bash
set -euo pipefail

assets=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
role=${1:-}
case "$role" in
    service)
        if [[ ! ${CELESTIA_SERVICE_EXTENSION:-} =~ ^[a-z][a-z0-9_-]{1,63}$ ]]; then
            printf 'Set CELESTIA_SERVICE_EXTENSION to an installed service extension ID.\n' >&2
            exit 2
        fi
        extensions=("$CELESTIA_SERVICE_EXTENSION" contentforge keyforge)
        ;;
    owner) extensions=(keyforge novagatewayservice novafleetregistryservice novapackageservice novaapiservice novaauthenticationproviderservice corednsorchestrator) ;;
    gateway) extensions=(novagatewayservice) ;;
    ingress) extensions=(novaloadbalancerservice) ;;
    fleet) extensions=(novafleetregistryservice) ;;
    packages) extensions=(novapackageservice) ;;
    keyforge) extensions=(keyforge) ;;
    primary) extensions=(novaapiservice novaauthenticationproviderservice meshcore pulsecore) ;;
    storage) extensions=(novastorageservice) ;;
    cdn) extensions=(novacdnservice) ;;
    coredns) extensions=(corednsorchestrator) ;;
    planner) extensions=(coreorchestrator novagatewayservice novaapiservice novaauthenticationproviderservice mariadborchestrator
        redisorchestrator rabbitmqorchestrator novacdnservice wireguardorchestrator) ;;
    *) printf 'Usage: build-native-role.sh service|owner|gateway|ingress|fleet|packages|keyforge|primary|planner|storage|cdn|coredns <operator-workspace> [destination]\n' >&2; exit 2 ;;
esac
extension_roots=$(IFS=';'; printf '%s' "${extensions[*]}")

workspace=${2:-}
if [[ "$workspace" != /* || ! -d "$workspace" ]]; then
    printf 'Select an existing absolute operator workspace.\n' >&2
    exit 2
fi
checkout=${CELESTIA_SOURCE_DIRECTORY:-"$assets/../../../../.."}
target=${3:-"$workspace/.runtime/celestia-$role-shipping"}
if [[ -e "$target" ]]; then
    printf 'Choose an unused destination for the verified Shipping bundle.\n' >&2
    exit 1
fi
mkdir -p -- "$(dirname -- "$target")"

work=$(mktemp -d "${TMPDIR:-/tmp}/infrastructureboot-$role-XXXXXXXX")
mkdir "$work/source"
# Configure in an isolated source snapshot because the native extension build generates files.
rsync -a --exclude=Binaries --exclude=Intermediate --exclude=.git --exclude='._*' \
    --exclude='.env*' --exclude='*.pem' --exclude='*.key' --exclude='*.pfx' \
    "$checkout/CMakeLists.txt" "$checkout/Source" "$checkout/Extensions" "$checkout/Tools" \
    "$checkout/Utilities" "$checkout/Content" "$checkout/Docs" "$work/source/"

declare -a cache_args=()
if [[ "$role" == service || "$role" == owner || "$role" == gateway || "$role" == ingress || "$role" == planner ]]; then
    cache_args+=("-DNOVA_RUST_SERVICES=ON")
fi
if [[ -n "${NOVA_OPENSSL_RUNTIME_LICENSE:-}" ]]; then
    cache_args+=("-DNOVA_OPENSSL_RUNTIME_LICENSE=$NOVA_OPENSSL_RUNTIME_LICENSE")
fi
if [[ -n "${CELESTIA_DEPENDENCY_CACHE:-}" ]]; then
    cp -a --reflink=auto -- "$CELESTIA_DEPENDENCY_CACHE" "$work/dependencies"
    for dependency in cpptrace libdwarf zstd; do
        cache_args+=("-DFETCHCONTENT_SOURCE_DIR_${dependency^^}=$work/dependencies/$dependency")
    done
fi
if [[ ( "$role" == storage || "$role" == cdn || "$role" == planner ) && -n "${CELESTIA_SQLITE_INCLUDE_DIRECTORY:-}" && -n "${CELESTIA_SQLITE_LIBRARY:-}" ]]; then
    cache_args+=("-DSQLite3_INCLUDE_DIR=$CELESTIA_SQLITE_INCLUDE_DIRECTORY" "-DSQLite3_LIBRARY=$CELESTIA_SQLITE_LIBRARY")
fi
printf 'Building %s in %s\n' "$role" "$work"
cmake -S "$work/source" -B "$work/cmake" -DCMAKE_BUILD_TYPE=Release -DBUILD_CONFIGURATION=Production \
    -DBUILD_OUTPUT_DIR="$work/binaries" "-DNOVA_SHIPPING_EXTENSIONS=$extension_roots" "${cache_args[@]}"
cmake --build "$work/cmake" --parallel "${CELESTIA_BUILD_JOBS:-4}"
cmake --install "$work/cmake" --prefix "$work/package" --component CelestiaRuntime
(
    cd "$work/package"
    for extension in "${extensions[@]}"; do
        ./bin/CelestiaNova --describe-parameters "$extension" --json > "$work/$extension.parameters.json"
    done
    ldd ./bin/CelestiaNova > "$work/ldd.log"
    if grep -q 'not found' "$work/ldd.log"; then cat "$work/ldd.log" >&2; exit 1; fi
)

staging=$(mktemp -d "$(dirname -- "$target")/.celestia-$role-XXXXXXXX")
rsync -aL "$work/package/" "$staging/"
(
    cd "$staging"
    find . -type f -print0 | sort -z | xargs -0 sha256sum > "$work/SHA256SUMS"
    cp -- "$work/SHA256SUMS" .
    sha256sum --check --quiet SHA256SUMS
)
chmod 755 "$staging"
mv -T -n -- "$staging" "$target"
if [[ -d "$staging" ]]; then
    printf 'The destination was created by another build. Verified output is at %s.\n' "$staging" >&2
    exit 1
fi
printf 'Staged %s\n' "$target"
