# Sourced by Celestia.command. Compatible with Apple's Bash 3.2.
# A working compiler frontend does not imply that ld understands the SDK's
# text-based dylib stubs. Test both languages with the exact target and SDK.
nova_link_macos_probes() (
  # This is already a subshell. Bash 3.2 can unwind a function's locals
  # before an EXIT trap runs on failure. Keep the path in the subshell and
  # finish both success and failure through the same cleanup path.
  work=$(mktemp -d "${TMPDIR:-/tmp}/celestia-link.XXXXXXXX") || exit 1
  trap 'rm -f "$work/c" "$work/cxx"; rmdir "$work"' EXIT
  export DEVELOPER_DIR="$1" SDKROOT="$2"
  result=0
  "$3" -arch "$5" -isysroot "$2" -x c - -o "$work/c" <<'C' || result=$?
int main(void) { return 0; }
C
  if [ "$result" -eq 0 ]; then
    "$4" -arch "$5" -isysroot "$2" -std=c++17 -x c++ - -o "$work/cxx" <<'CPP' || result=$?
#include <filesystem>
int main() { return std::filesystem::current_path().empty(); }
CPP
  fi
  rm -f "$work/c" "$work/cxx"
  rmdir "$work"
  trap - EXIT
  return "$result"
)

nova_macos_sdks() {
  local directory="$1" sdk name
  # Versioned SDKs, newest first. BSD sort on older Macs lacks -V.
  for sdk in "$directory"/MacOSX[0-9]*.sdk; do
    [ -d "$sdk" ] || continue
    name=${sdk##*/MacOSX}
    printf '%s\n' "${name%.sdk}"
  done | LC_ALL=C sort -t. -k1,1nr -k2,2nr -k3,3nr |
    while IFS= read -r name; do printf '%s/MacOSX%s.sdk\n' "$directory" "$name"; done
}

# Keep case patterns out of process substitutions. Bash 3.2 on macOS
# interprets the closing ')' in a case arm as the end of the substitution.
nova_macos_candidates() {
  local requested="$1" developer="$2" default_sdk="$3"
  case "$requested" in /*) printf '%s\n' "$requested" ;; esac
  printf '%s\n' "$default_sdk"
  nova_macos_sdks "$developer/SDKs"
  nova_macos_sdks "$developer/Platforms/MacOSX.platform/Developer/SDKs"
}

nova_select_macos_toolchain() {
  local arch="$1" active developer sdk candidate default_sdk cc cxx diagnostic
  local seen_developers=$'\n' seen_sdks requested="${SDKROOT:-}"
  active=$(xcode-select -p 2>/dev/null || true)
  for developer in "${DEVELOPER_DIR:-}" "$active" /Applications/Xcode.app/Contents/Developer \
                   /Library/Developer/CommandLineTools /Applications/Xcode*.app/Contents/Developer; do
    case "$developer" in *.app) developer="$developer/Contents/Developer" ;; esac
    [ -d "$developer" ] || continue
    developer=$(cd -P -- "$developer" && pwd) || continue
    case "$seen_developers" in *$'\n'"$developer"$'\n'*) continue ;; esac
    seen_developers+="$developer"$'\n'
    cc=$(DEVELOPER_DIR="$developer" SDKROOT='' xcrun --no-cache --sdk macosx --find clang 2>/dev/null) || continue
    cxx=$(DEVELOPER_DIR="$developer" SDKROOT='' xcrun --no-cache --sdk macosx --find clang++ 2>/dev/null) || continue
    [ -x "$cc" ] && [ -x "$cxx" ] || continue
    default_sdk=$(DEVELOPER_DIR="$developer" SDKROOT='' xcrun --no-cache --sdk macosx --show-sdk-path 2>/dev/null || true)
    seen_sdks=$'\n'
    while IFS= read -r candidate; do
      [ -d "$candidate" ] || continue
      sdk=$(cd -P -- "$candidate" && pwd) || continue
      case "$seen_sdks" in *$'\n'"$sdk"$'\n'*) continue ;; esac
      seen_sdks+="$sdk"$'\n'
      if diagnostic=$(nova_link_macos_probes "$developer" "$sdk" "$cc" "$cxx" "$arch" 2>&1); then
        export DEVELOPER_DIR="$developer" SDKROOT="$sdk" CC="$cc" CXX="$cxx"
        printf 'Apple toolchain · %s\nmacOS SDK · %s\n' "$developer" "$sdk"
        return 0
      fi
      printf 'Link test failed · %s · %s\n' "$cc" "$sdk" >&2
      printf '%s\n' "$diagnostic" | sed -n '1,5p' >&2
    done < <(nova_macos_candidates "$requested" "$developer" "$default_sdk")
  done
  echo 'No installed Apple toolchain could link both C and C++17 for this Mac.' >&2
  echo 'Update Command Line Tools in System Settings → General → Software Update, or install a compatible Xcode.' >&2
  echo 'If no tools are installed, run xcode-select --install. Then rerun bash Celestia.command.' >&2
  return 1
}
