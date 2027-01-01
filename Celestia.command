#!/bin/bash
# Keep compatible with the /bin/bash shipped by Apple.
set -euo pipefail
umask 077
invocation_dir=$PWD
root=$(cd -P -- "$(dirname -- "$0")" && pwd)
cd "$root"
build_only=0
check_only=0
test_client=0
update=0
package=
update_usage() {
  echo 'Use bash Celestia.command --update [PATH.cnupdate] or pass one regular .cnupdate file.' >&2
  exit 2
}
check_package() {
  case "$1" in
    *[[:cntrl:]]*|*/.cnupdate) update_usage ;;
    *.cnupdate) [ -f "$1" ] && [ -r "$1" ] && [ ! -L "$1" ] || update_usage ;;
    *) update_usage ;;
  esac
}
case "${1:-}" in
  --desktop) shift; exec /bin/bash "$root/Tools/DeploymentKit/workspace/desktop.sh" "$@" ;;
  --help|-h)
    echo 'bash Celestia.command                 Build and open the native client.'
    echo 'bash Celestia.command --desktop [profile.json]   Open the macOS development workspace.'
    echo 'bash Celestia.command --update [PATH.cnupdate]   Review an owner update. Omit the file to choose it.'
    echo 'bash Celestia.command PATH.cnupdate   Open one owner update package.'
    echo 'bash Celestia.command --check         Check the toolchain and link the TLS probe without launching.'
    echo 'bash Celestia.command --build-only    Build, install and validate the bundled plan without launching.'
    echo 'bash Celestia.command --test          Build and test the installed client in an isolated terminal.'
    exit 0 ;;
  --build-only) build_only=1; shift ;;
  --check) check_only=1; shift ;;
  --test) test_client=1; shift ;;
  --update) update=1; shift ;;
  *.cnupdate) update=1 ;;
esac
if [ "$update" = 1 ] && [ "$#" -gt 0 ]; then
  [ "$#" -eq 1 ] || update_usage
  case "$1" in
    /*) package=$1 ;;
    *) package="$invocation_dir/$1" ;;
  esac
  check_package "$package"
  shift
fi
if [ "$#" -ne 0 ]; then
  echo 'Open Plan → Import .infraboot in Celestia Nova to select a plan.' >&2
  exit 2
fi
platform=$(uname -s)
arch=$(uname -m)
build="$root/Intermediate/client-$platform-$arch"
options=(-DCMAKE_POLICY_VERSION_MINIMUM=3.5)
die() { echo "$*" >&2; exit 1; }
case "$platform" in
  Darwin)
    source "$root/Utilities/select_macos_toolchain.sh"
    nova_select_macos_toolchain "$arch" || exit 1
    # Never inherit a failed compiler check (or a cached SDK from a different
    # Xcode). Keep repeat builds incremental when the selected tools match.
    toolchain_id=$(
      { printf '%s\n' "$DEVELOPER_DIR" "$SDKROOT" "$CC" "$CXX"; "$CC" --version; } |
        shasum -a 256 | cut -c1-16
    )
    build="$build/$toolchain_id"
    options+=("-DCMAKE_C_COMPILER=$CC" "-DCMAKE_CXX_COMPILER=$CXX"
              "-DCMAKE_OSX_SYSROOT=$SDKROOT" "-DFETCHCONTENT_BASE_DIR=$build/_deps")
    if [ "$arch" = arm64 ]; then
      export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
    else
      export PATH="/usr/local/bin:$PATH"
    fi
    command -v brew >/dev/null || die 'Install Homebrew from https://brew.sh and run this command again.'
    brew_root=$(brew --prefix)
    export PATH="$brew_root/opt/openssh/bin:$brew_root/opt/openssl@3/bin:$brew_root/opt/python/libexec/bin:$brew_root/bin:$PATH"
    missing=()
    export PATH="$HOME/.cargo/bin:$PATH"
    if ! command -v cargo >/dev/null || ! command -v rustc >/dev/null; then missing+=(rust); fi
    for formula in cmake ninja openssl@3 python openssh wireguard-tools yubico-piv-tool; do
      if ! brew list --versions "$formula" >/dev/null 2>&1; then
        missing+=("$formula")
      fi
    done
    if [ "${#missing[@]}" -ne 0 ]; then
      printf 'Installing dependencies with Homebrew · %s\n' "${missing[*]}"
      brew install "${missing[@]}"
      hash -r
    fi
    options+=("-DOPENSSL_ROOT_DIR=$(brew --prefix openssl@3)" "-DCMAKE_OSX_ARCHITECTURES=$arch"
              -DCPPTRACE_GET_SYMBOLS_WITH_LIBDL=ON)
    jobs=$(sysctl -n hw.logicalcpu)
    ;;
  Linux)
    options+=(-DCPPTRACE_GET_SYMBOLS_WITH_ADDR2LINE=ON)
    jobs=$(getconf _NPROCESSORS_ONLN)
    ;;
  *) die "Unsupported client build platform · $platform" ;;
esac
export PATH="$HOME/.cargo/bin:$PATH"
prefix="$build/Install"
for tool in cargo rustc cmake ninja python3 git; do
  command -v "$tool" >/dev/null || die "Missing prerequisite · $tool"
done
rustc --version | python3 -c 'import sys; sys.exit(tuple(map(int, sys.stdin.read().split()[1].split(".")[:2])) < (1,88))' || die 'Rust 1.88+ required for CanvasCore. Update rustup stable or Homebrew rust.'
python3 -c 'import sys; sys.exit(sys.version_info < (3,10))' || die 'Python 3.10+ required.'
# Plan validation and setup launch "node" by name, including after changing directory.
node_args=("$root/Utilities/select_client_node.py")
if [ "$platform" = Darwin ]; then node_args+=("$brew_root"); fi
node_dir=$(python3 "${node_args[@]}") || exit 1
export PATH="$node_dir:$PATH"
if [ "$jobs" -gt 4 ]; then jobs=4; fi
printf '\nCelestia Nova · Native client · %s / %s\n' "$platform" "$arch"
cmake -S "$root" -B "$build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_CONFIGURATION=Production \
  -DNOVA_SHIPPING_EXTENSIONS=coreorchestrator -DNOVA_LOCAL_PLAN_CLIENT=ON \
  -DNOVA_GENERATE_EXTENSION_CMAKELISTS_AT_CONFIGURE=OFF \
  "-DBUILD_OUTPUT_DIR=$build/out" "-DINTERMEDIATE_PLATFORM_DIR=$build/modules" \
  "${options[@]}"
if [ "$check_only" = 1 ] || [ "$test_client" = 1 ]; then
  # Include the static Apple checks on Linux too. These fixtures never
  # change xcode-select or the active SDK.
  (
    if [ "$platform" = Darwin ]; then
      CMAKE_PREFIX_PATH="$(brew --prefix openssl@3)${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}"
      export CMAKE_PREFIX_PATH
    fi
    python3 -B -m unittest discover -s Utilities/Tests -v
  )
fi
if [ "$platform" = Darwin ] || [ "$check_only" = 1 ] || [ "$test_client" = 1 ]; then
  echo 'Checking native TLS and system certificate linkage…'
  cmake --build "$build" --target NovaClientLinkCheck
  if [ "$check_only" = 1 ]; then
    echo 'Toolchain and TLS link checks passed. Run bash Celestia.command for the full client.'
    exit 0
  fi
fi
cmake --build "$build" --parallel "${CMAKE_BUILD_PARALLEL_LEVEL:-$jobs}"
cmake --install "$build" --prefix "$prefix" --component CelestiaRuntime --config Release >"$build/install.log"
client="$prefix/bin/CelestiaNova"
[ -x "$client" ] || die 'Celestia Nova executable missing.'
if [ -e "$prefix/share/celestianova/shipping-extensions.json" ]; then
  die 'This installation has a managed role. Use a fresh source directory for the local client.'
fi
cd "$prefix"
export CELESTIA_LOCAL_UI_CLIENT=0
example=Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot
# Exercise the packaged client and its real extension loader before launching.
echo 'Checking the bundled Ubuntu plan with Celestia Nova…'
check=$(mktemp -d "${TMPDIR:-/tmp}/celestia-plan.XXXXXXXX")
trap 'rmdir "$check" 2>/dev/null || true' EXIT
if ! CELESTIA_DISABLE_DESKTOP_SESSION=1 "$client" --run-once --load-extension coreorchestrator \
  --infrastructure-workspace "$(cd -P "$check" && pwd)" --infrastructure-catalog-base owner \
  --validate-infrastructure-plan "$prefix/$example" >"$build/plan-check.log" 2>&1; then
  tail -n 25 "$build/plan-check.log" >&2
  die "Cannot open the bundled plan. See $build/plan-check.log"
fi
rmdir "$check"
trap - EXIT
printf '\nBuilt Celestia Nova · %s\n' "$client"
if [ "$test_client" = 1 ]; then
  cmake --build "$build" --target NovaPlanTopologyTests NovaExtensionExplorerTests NovaNotificationTests
  "$build/checks/NovaPlanTopologyTests"
  cd "$root"
  "$build/checks/NovaExtensionExplorerTests"
  "$build/checks/NovaNotificationTests"
  python3 -B Extensions/Core/CanvasCore/Tests/ClientMenuPty.py --installed-client "$prefix"
  exit 0
fi
if [ "$build_only" = 1 ]; then exit 0; fi
export CELESTIA_SOURCE_DIRECTORY="$root"
export INFRA_CELESTIA_WORKSPACE="${INFRA_CELESTIA_WORKSPACE:-$HOME/.celestia-owner}"
case "$INFRA_CELESTIA_WORKSPACE" in /*) ;; *) die 'Use an absolute INFRA_CELESTIA_WORKSPACE path.' ;; esac
if [ ! -e "$INFRA_CELESTIA_WORKSPACE" ]; then mkdir -m 700 "$INFRA_CELESTIA_WORKSPACE"; fi
if [ ! -d "$INFRA_CELESTIA_WORKSPACE" ] || [ -L "$INFRA_CELESTIA_WORKSPACE" ]; then
  die 'Select a private local folder for INFRA_CELESTIA_WORKSPACE.'
fi
if [ "$update" = 1 ]; then
  updater="$prefix/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/owner_update.py"
  [ -f "$updater" ] && [ ! -L "$updater" ] || die 'Owner update tool missing. Rebuild the local client.'
  language=en
  case "${CELESTIA_UI_LANGUAGE:-${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}}}" in
    de|de_*|de-*|de.*) language=de ;;
  esac
  command=(python3 -B -E -s "$updater" --canvas --language "$language" --workspace "$INFRA_CELESTIA_WORKSPACE")
  if [ -n "$package" ]; then
    check_package "$package"
    command+=(--package "$package")
  fi
  # With no package, the same native picker is used as in Plan → Apply update.
  exec "${command[@]}"
fi
exec "$client"
