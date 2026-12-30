"""Offline regression tests for the Apple SDK link check. No real Xcode required."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1] / "select_macos_toolchain.sh"

# Restrict tool lookup to these fixtures even when tests run on a Mac.
SELECT = r'''
set -euo pipefail
source "$1"
xcode-select() { printf '%s\n' "$ACTIVE"; }
xcrun() {
  [ "$DEVELOPER_DIR" = "$ACTIVE" ] || [ "$DEVELOPER_DIR" = "$EXTRA" ] || return 1
  case "$*" in
    *--show-sdk-path) printf '%s\n' "$DEVELOPER_DIR/SDKs/MacOSX.sdk" ;;
    *--find*) printf '%s\n' "$DEVELOPER_DIR/bin/${!#}" ;;
    *) return 1 ;;
  esac
}
nova_select_macos_toolchain arm64 || exit 1
printf '%s\n' "$DEVELOPER_DIR" "$SDKROOT" "$CC" "$CXX"
'''

COMPILER = r'''#!/bin/bash
set -eu
[ "$1" = -arch ] && [ "$2" = arm64 ] && [ "$3" = -isysroot ] && [ "$4" = "$SDKROOT" ] || exit 7
[ "$0" = "$DEVELOPER_DIR/bin/${0##*/}" ] || exit 8
case "$*" in *" -c "*) exit 9 ;; esac
cat >/dev/null
printf '%s %s\n' "${0##*/}" "${SDKROOT##*/}" >> "$HISTORY"
if [ -f "$SDKROOT/reject-${0##*/}" ]; then
  echo 'ld: tapi error: unknown architecture arm64e.x1-macos' >&2
  exit 1
fi
: > "${!#}"
'''


class SdkSelection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.active = self.toolchain('Command Line Tools')
        self.extra = self.toolchain('Xcode Beta.app/Contents/Developer')
        self.new = self.active / 'SDKs/MacOSX27.0.sdk'
        self.new.mkdir(parents=True)
        (self.active / 'SDKs/MacOSX.sdk').symlink_to(self.new)

    def toolchain(self, folder):
        developer = self.root / folder
        (developer / 'bin').mkdir(parents=True)
        for name in ('clang', 'clang++'):
            path = developer / 'bin' / name
            path.write_text(COMPILER)
            path.chmod(0o700)
        return developer

    def select(self, sdk='', developer=''):
        history = self.root / 'probes'
        env = dict(os.environ, ACTIVE=str(self.active), EXTRA=str(self.extra), HISTORY=str(history),
                   DEVELOPER_DIR=str(developer), SDKROOT=str(sdk), TMPDIR=str(self.root))
        result = subprocess.run(['/bin/bash', '-c', SELECT, 'test', str(HELPER)], env=env,
                                text=True, capture_output=True, timeout=15)
        self.assertFalse(list(self.root.glob('celestia-link.*')))
        return result, history.read_text().splitlines()

    def test_default(self):
        result, calls = self.select()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['clang MacOSX27.0.sdk', 'clang++ MacOSX27.0.sdk'])

    def test_linker_rejects_default_and_cpp_rejects_next(self):
        (self.new / 'reject-clang').touch()
        for version in ('25.0', '26.9', '26.10'):
            (self.active / ('SDKs/MacOSX'+version+'.sdk')).mkdir()
        (self.active / 'SDKs/MacOSX26.10.sdk/reject-clang++').touch()
        result, calls = self.select()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['clang MacOSX27.0.sdk', 'clang MacOSX26.10.sdk',
                                'clang++ MacOSX26.10.sdk', 'clang MacOSX26.9.sdk', 'clang++ MacOSX26.9.sdk'])
        self.assertEqual(result.stdout.splitlines()[-4:], [str(self.active), str(self.active/'SDKs/MacOSX26.9.sdk'),
                                                          str(self.active/'bin/clang'), str(self.active/'bin/clang++')])

    def test_explicit_sdk(self):
        sdk = self.active / 'SDKs/MacOSX26.5.sdk'
        sdk.mkdir()
        result, calls = self.select(sdk=sdk)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['clang MacOSX26.5.sdk', 'clang++ MacOSX26.5.sdk'])

    def test_xcode_platform_sdk_and_spaces(self):
        sdk = self.extra / 'Platforms/MacOSX.platform/Developer/SDKs/MacOSX26.2.sdk'
        sdk.mkdir(parents=True)
        result, calls = self.select(developer=self.extra.parent.parent)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-4:-2], [str(self.extra), str(sdk)])

    def test_no_working_pair(self):
        (self.new / 'reject-clang').touch()
        result, calls = self.select()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ['clang MacOSX27.0.sdk'])
        self.assertIn('arm64e.x1', result.stderr)
        self.assertIn('Software Update', result.stderr)


if __name__ == '__main__':
    unittest.main()
