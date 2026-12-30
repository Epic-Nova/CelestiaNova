"""Policy checks and backup fault injection using only temporary files."""
import argparse
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import protect


class Policy(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = json.loads(Path(__file__).with_name("auth.example.json").read_text())
        self.cfg["work_dir"] = str(self.root)
        self.spec = self.cfg["staging"]["projection"]

    def test_explicit_user_release(self):
        protect.validate(self.cfg)
        self.assertEqual(len(protect.projection(self.cfg, False)), 1)
        with self.assertRaises(ValueError):
            protect.projection(self.cfg, True)
        self.spec["allow_users"] = True
        self.assertEqual(len(protect.projection(self.cfg, False)), 1)
        self.assertEqual(len(protect.projection(self.cfg, True)), 4)
        self.spec["tables"][-1]["scope"] = "reference"
        with self.assertRaises(ValueError):
            protect.projection(self.cfg, False)

    def test_forbidden_data_and_identifiers(self):
        self.spec["allow_users"] = True
        for bad in ["*", "password_hash", "refreshToken", "attached_data", "TOTP", "x,y", "Session"]:
            self.spec["tables"][0]["columns"] = [bad]
            with self.assertRaises(ValueError):
                protect.projection(self.cfg, True)

    def test_bad_destination(self):
        for key in ["database", "user", "environment", "password_file"]:
            with patch.dict(self.cfg["staging"], {key: self.cfg["source"][key]}):
                with self.assertRaises(ValueError):
                    protect.validate(self.cfg)
        with patch.dict(self.cfg["offsite"], {"url": "http://example.invalid/repo/"}):
            with self.assertRaises(ValueError):
                protect.validate(self.cfg)

    def test_disabled_and_missing_receipt(self):
        with patch.object(protect, "connect") as connect:
            args = argparse.Namespace(command="backup")
            with self.assertRaises(ValueError):
                protect.command(self.cfg, args)
            self.cfg["enabled"] = True
            args = argparse.Namespace(command="sync", include_users=False,
                                      target_id=self.cfg["staging"]["target_id"])
            with self.assertRaises(FileNotFoundError):
                protect.command(self.cfg, args)
            connect.assert_not_called()

    def test_corruption_still_attempts_other_repository(self):
        receipt = self.root / "verified.json"
        receipt.write_text("previous")
        log = b'{"message_type":"summary","total_bytes_processed":7,"snapshot_id":"' + b"a"*64 + b'"}'
        with patch.object(protect, "secret", side_effect=["local", "remote"]), \
                patch.object(protect, "dump", side_effect=lambda cfg, work, stream: stream.write(b"fixture")), \
                patch.object(protect, "restic") as restic, \
                patch.object(protect, "retrieve", side_effect=lambda a,b,c,f:f.write(b"corrupt")), \
                redirect_stderr(io.StringIO()) as stderr:
            restic.return_value.stdout = log
            with self.assertRaises(RuntimeError):
                protect.backup(self.cfg, self.root)
            self.assertEqual([call.args[1] for call in restic.call_args_list], ["local", "offsite"])
            self.assertIn("CRITICAL", stderr.getvalue())
        self.assertEqual(receipt.read_text(), "previous")

    def test_missing_local_key_does_not_skip_offsite(self):
        log = b'{"message_type":"summary","total_bytes_processed":7,"snapshot_id":"' + b"a"*64 + b'"}'
        with patch.object(protect, "secret", side_effect=[FileNotFoundError(), "remote"]), \
                patch.object(protect, "dump", side_effect=lambda cfg, work, stream: stream.write(b"fixture")), \
                patch.object(protect, "restic") as restic, \
                patch.object(protect, "retrieve", side_effect=lambda a,b,c,f:f.write(b"fixture")), \
                redirect_stderr(io.StringIO()):
            restic.return_value.stdout = log
            with self.assertRaises(RuntimeError):
                protect.backup(self.cfg, self.root)
            self.assertEqual([call.args[1] for call in restic.call_args_list], ["offsite"])
        self.assertFalse((self.root / "verified.json").exists())

    def test_failed_alarm_fails_the_job(self):
        self.cfg["enabled"] = True
        self.cfg["work_dir"] = str(self.root / "unavailable")
        with patch.object(protect, "alert", return_value=False) as send:
            with self.assertRaises(ValueError):
                protect.command(self.cfg, argparse.Namespace(command="alert"))
            send.assert_called_once()

    def test_private_secret(self):
        key = self.root / "fixture"
        key.write_text("test")
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            protect.secret(key)
        key.chmod(0o600)
        shortcut = self.root / "link"
        shortcut.symlink_to(key)
        with self.assertRaises(ValueError):
            protect.secret(shortcut)
        self.assertEqual(protect.secret(key), "test")
