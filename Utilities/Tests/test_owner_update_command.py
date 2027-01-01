"""Exercise the actual macOS shell dispatcher with an isolated toolchain and installer."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class OwnerUpdateCommand(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.source = self.folder / "client source"
        self.downloads = self.folder / "download directory"
        self.tools = self.folder / "test tools"
        self.workspace = self.folder / "operator workspace"
        self.record = self.folder / "arguments.json"
        for path in (self.source / "Utilities", self.downloads, self.tools):
            path.mkdir(parents=True)
        self.command = self.source / "Celestia.command"
        shutil.copy(ROOT / "Celestia.command", self.command)
        # This shell launches its macOS branch even on Linux. Override build
        # and package-manager commands before any dependency check can run.
        uname = self.tools / "uname"
        uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n')
        uname.chmod(0o700)
        (self.source / "Utilities/select_client_node.py").write_text("print('/usr/bin')\n")
        (self.source / "Utilities/select_macos_toolchain.sh").write_text(r"""
nova_select_macos_toolchain() {
  export SDKROOT=/unused DEVELOPER_DIR=/unused CC=/usr/bin/true CXX=/usr/bin/true
}
brew() {
  case "$1" in
    --prefix) echo "$FAKE_TOOLS";;
    list) return 0;;
    *) exit 90;;
  esac
}
cargo() { exit 91; }
rustc() { echo 'rustc 1.90.0'; }
ninja() { exit 92; }
sysctl() { echo 2; }
cmake() {
  if [ "$1" = -S ]; then mkdir -p "$4"; fi
  if [ "$1" = --install ]; then
    scripts="$4/Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts"
    mkdir -p "$4/bin" "$scripts"
    cp "$FAKE_TOOLS/record.py" "$scripts/owner_update.py"
    printf '%s\n' '#!/bin/sh' 'test "$1" = --run-once' >"$4/bin/CelestiaNova"
    chmod 700 "$4/bin/CelestiaNova"
    if [ -n "${REPLACE_PACKAGE:-}" ]; then mv "$REPLACE_PACKAGE" "$REPLACE_PACKAGE.saved"; fi
  fi
}
""")
        (self.tools / "record.py").write_text("""
import json, os, sys
from pathlib import Path
Path(os.environ['RECORDER']).write_text(json.dumps({
    'argv': sys.argv[1:], 'base': str(Path.cwd()), 'source': os.environ['CELESTIA_SOURCE_DIRECTORY'],
    'workspace': os.environ['INFRA_CELESTIA_WORKSPACE'], 'local': os.environ['CELESTIA_LOCAL_UI_CLIENT'],
    'isolated': bool(sys.flags.dont_write_bytecode and sys.flags.ignore_environment and sys.flags.no_user_site)
}))
sys.exit(int(os.environ.get('RECORDER_EXIT', 0)))
""")
        self.env = dict(PATH=str(self.tools) + os.pathsep + os.environ["PATH"], HOME=str(self.folder),
                        TMPDIR=str(self.folder), FAKE_TOOLS=str(self.tools), RECORDER=str(self.record),
                        INFRA_CELESTIA_WORKSPACE=str(self.workspace), CELESTIA_UI_LANGUAGE="de")

    def launch(self, *args, status=0):
        result = subprocess.run(["/bin/bash", self.command, *args], env=self.env, cwd=self.downloads,
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)

    def test_drag_drop_and_explicit_argument_preserve_one_literal_path(self):
        package = self.downloads / "--Release 'Ü' $(touch unsafe) &.cnupdate"
        package.touch()
        for args in [(package,), ("--update", package.name)]:
            self.launch(*args)
            record = json.loads(self.record.read_text())
            self.assertEqual(record["argv"], ["--canvas", "--language", "de", "--workspace",
                                              str(self.workspace), "--package", str(package)])
            self.assertEqual(record["workspace"], str(self.workspace))
            self.assertEqual(record["local"], "0")
            self.assertEqual(record["source"], str(self.source))
            self.assertTrue(record["isolated"])
            self.assertEqual(Path(record["base"]).name, "Install")
            self.assertEqual(self.workspace.stat().st_mode & 0o777, 0o700)
            self.assertFalse(list(self.folder.rglob("unsafe")))

    def test_no_path_uses_picker_and_propagates_cancellation(self):
        self.env.update(CELESTIA_UI_LANGUAGE="en", RECORDER_EXIT="2")
        self.launch("--update", status=2)
        self.assertEqual(json.loads(self.record.read_text())["argv"],
                         ["--canvas", "--language", "en", "--workspace", str(self.workspace)])

    def test_reject_invalid_or_multiple_packages_before_build(self):
        real = self.downloads / "file.cnupdate"
        real.touch()
        link = self.downloads / "link.cnupdate"
        link.symlink_to(real)
        directory = self.downloads / "directory.cnupdate"
        directory.mkdir()
        (self.downloads / "file.zip").touch()
        fifo = self.downloads / "fifo.cnupdate"
        os.mkfifo(fifo)
        for args in [("--update", ""), ("--update", "file.zip"), ("--update", link), ("--update", directory),
                     (fifo,), ("missing.cnupdate",), (real, real), ("--update", real, real), ("--test", real)]:
            with self.subTest(arguments=args):
                self.launch(*args, status=2)
        self.assertFalse((self.source / "Intermediate").exists())
        self.assertFalse(self.record.exists())

    def test_recheck_selected_package_after_build(self):
        package = self.downloads / "changed.cnupdate"
        package.touch()
        self.env["REPLACE_PACKAGE"] = str(package)
        self.launch("--update", package, status=2)
        self.assertFalse(self.record.exists())


if __name__ == "__main__":
    unittest.main()
