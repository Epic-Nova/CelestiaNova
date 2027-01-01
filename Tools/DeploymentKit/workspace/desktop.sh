#!/bin/bash
set -euo pipefail
umask 077
here=$(cd -P -- "$(dirname -- "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
if [ "$(uname -s)" != Darwin ]; then echo "The menu-bar window requires macOS 13 or later." >&2; exit 2; fi
if [ "$#" -gt 1 ]; then echo "Use --desktop [private-profile.json]" >&2; exit 2; fi
profile=${1:-"$HOME/.celestia-dev/client.json"}
if [ ! -r "$profile" ]; then echo "Enroll your own development VPN identity and install a private profile at $profile. See Tools/DeploymentKit/workspace/README.md." >&2; exit 2; fi
python=$(command -v python3)
"$python" -I -c 'import sys; sys.exit(sys.version_info<(3,10))' || { echo "Use Python 3.10 or newer." >&2; exit 2; }
arch=$(uname -m)
source "$root/Utilities/select_macos_toolchain.sh"
nova_select_macos_toolchain "$arch"
app="$root/Intermediate/desktop-$arch/Celestia Developer.app"
bin="$app/Contents/MacOS/CelestiaDeveloper"
mkdir -p "$app/Contents/MacOS"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>CelestiaDeveloper</string>
<key>CFBundleIdentifier</key><string>net.epicnova.celestia.developer</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleName</key><string>Celestia Developer</string>
<key>LSUIElement</key><true/>
<key>LSMinimumSystemVersion</key><string>13.0</string>
</dict></plist>
PLIST
if [ ! -x "$bin" ] || [ "$here/Desktop.swift" -nt "$bin" ]; then
    xcrun swiftc -parse-as-library -swift-version 5 -target "$arch-apple-macosx13.0" -sdk "$SDKROOT" "$here/Desktop.swift" -o "$bin"
fi
/usr/bin/codesign --force --sign - "$app"
/usr/bin/open "$app" --args "$python" "$here/client.py" "$profile"
