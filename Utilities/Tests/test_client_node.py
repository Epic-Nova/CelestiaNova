"""Offline launcher checks with simulated Homebrew kegs and a broken dylib."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1] / "select_client_node.py"
BROKEN = 'echo "dyld: Library not loaded: libllhttp.9.4.dylib" >&2\nexit 134'


def executable(file, script):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("#!/bin/sh\nset -eu\n" + script + "\n")
    file.chmod(0o700)


class NodeSelection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "Homebrew prefix"
        self.path = self.root / "bin"
        self.keg = self.root / "opt/node@24/bin"
        self.default = self.root / "opt/node/bin/node"
        executable(self.default, BROKEN)
        self.path.mkdir()
        (self.path / "node").symlink_to(self.default)
        executable(self.path / "brew", "exit 5")

    def select(self, mac=True, extra=None):
        path = str(self.path)
        if extra:
            path += os.pathsep + str(extra)
        command = [sys.executable, "-B", str(HELPER)]
        if mac:
            command.append(str(self.root))
        return subprocess.run(command, env=dict(os.environ, PATH=path, ROOT=str(self.root)),
                              capture_output=True, text=True, timeout=15)

    def test_existing_keg_avoids_broken_node(self):
        executable(self.keg / "node", 'echo 24.9.1')
        result = self.select()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(self.keg))
        self.assertNotIn("dyld", result.stderr)

    def test_fallback_install_and_recheck(self):
        self.keg.mkdir(parents=True)
        executable(self.path / "brew", r'''
[ "$*" = "install node@24" ]
echo "brew output"
printf '#!/bin/sh\necho 24.10.1\n' > "$ROOT/opt/node@24/bin/node"
/bin/chmod +x "$ROOT/opt/node@24/bin/node"''')
        result = self.select()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, str(self.keg) + "\n")
        self.assertEqual(result.stderr.count("libllhttp.9.4.dylib"), 1)
        self.assertIn("24.10.1", result.stderr)
        self.assertIn("brew output", result.stderr)

    def test_valid_path_fallback_without_install(self):
        other = self.root / "other tools"
        executable(other / "node", 'echo 22.0.0')
        result = self.select(extra=other)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(other))

    def test_broken_versioned_install_gives_repair_command(self):
        executable(self.keg / "node", BROKEN)
        result = self.select()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("brew reinstall node@24", result.stderr)
        self.assertNotIn("Unsupported Node.js version", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_linux_reports_old_version_and_does_not_install(self):
        executable(self.default, "echo 20.0.0")
        result = self.select(mac=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("20.0.0", result.stderr)
        self.assertIn("on PATH and retry", result.stderr)
