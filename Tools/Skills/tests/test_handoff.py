"""Integration tests for the portable handoff archive, using only Python stdlib."""

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

BUNDLE = Path(__file__).resolve().parents[1] / "chat-handoff/scripts/bundle.py"


class HandoffTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "Workspace"
        self.index = self.root / "Repo A/docs/index.md"
        self.index.parent.mkdir(parents=True)
        self.out = self.root / "handoff.zip"

    def bundle(self, text, *, dry=False, success=True):
        self.index.write_text(text, encoding="utf-8")
        args = [sys.executable, str(BUNDLE), "--root", str(self.root), "--index", str(self.index)]
        if not dry:
            args += ["--zip", str(self.out)]
        proc = subprocess.run(args, capture_output=True)
        self.assertEqual(proc.returncode == 0, success, proc.stderr)
        return proc.stdout

    def test_move_and_check_contents(self):
        file = self.root / "Repo B/Übergabe Plan.md"
        file.parent.mkdir()
        file.write_text("[separate](ignored.md)", encoding="utf-8")
        (file.parent / "ignored.md").write_text("private", encoding="utf-8")
        text = ("[link](../../Repo%20B/Übergabe%20Plan.md#status)\n"
                "[again](../../Repo%20B/Übergabe%20Plan.md)\n"
                "[start](index.md#intro) [web](https://example.org/doc) [here](#status)")
        self.bundle(text, dry=True)
        self.assertFalse(self.out.exists())
        self.bundle(text)
        moved = self.out.rename(self.root.parent / "moved.zip")
        with ZipFile(moved) as archive:
            self.assertCountEqual(archive.namelist(), ["START-HIER.md", "SHA256SUMS", "Repo B/Übergabe Plan.md"])
            index = archive.read("START-HIER.md").decode()
            self.assertIn("(Repo%20B/%C3%9Cbergabe%20Plan.md#status)", index)
            self.assertIn("(START-HIER.md#intro)", index)
            self.assertIn("(https://example.org/doc) [here](#status)", index)
            self.assertEqual(archive.read("Repo B/Übergabe Plan.md"), file.read_bytes())
            for line in archive.read("SHA256SUMS").decode().splitlines():
                digest, name = line.split("  ", 1)
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), digest)

    def test_invalid_selections_leave_no_output(self):
        (self.root.parent / "private.md").touch()
        (self.index.parent / ".env.md").touch()
        (self.index.parent / "secret.key").touch()
        for path in ["missing.md", ".env.md", "secret.key", "../../../private.md",
                     "%2e%2e/../../private.md", "file:///etc/hosts", "https://name:pw@example.org"]:
            with self.subTest(path=path):
                self.bundle(f"[x]({path})", success=False)
                self.assertFalse(self.out.exists())

    def test_reject_symlink(self):
        destination = self.root.parent / "private.md"
        destination.touch()
        try:
            (self.index.parent / "alias.md").symlink_to(destination)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.bundle("[x](alias.md)", success=False)
        self.assertFalse(self.out.exists())

    def test_existing_archive_is_preserved(self):
        self.out.write_bytes(b"previous")
        self.bundle("# Handoff", success=False)
        self.assertEqual(self.out.read_bytes(), b"previous")
