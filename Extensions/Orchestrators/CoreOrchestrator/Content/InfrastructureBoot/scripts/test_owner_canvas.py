import contextlib
import io
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

import owner_canvas as canvas
import owner_launcher as launcher


class WizardTests(unittest.TestCase):
    def test_inventory(self):
        for products, expected in [([], 'Kein YubiKey'), (['YubiKey 5'], 'YubiKey verbunden'),
                                   (['YubiKey', 'YubiKey'], '2 YubiKeys')]:
            data = plistlib.dumps([{'idVendor': 1452}, *[{'USB Product Name': p} for p in products]])
            with patch.object(canvas.sys, 'platform', 'darwin'), patch.object(subprocess, 'check_output', return_value=data):
                self.assertIn(expected, canvas.device_status())

    def test_mac_fallbacks(self):
        for replies in [
            [plistlib.dumps({'idVendor': 4184})],
            [b'broken plist', b'"idVendor" = 4184'],
            [b'broken plist', b'', b'{"SPUSBDataType":[{"_items":[{"vendor_id":"0x1050 (Yubico)"}]}]}'],
        ]:
            with patch.object(canvas.sys, 'platform', 'darwin'), patch.object(subprocess, 'check_output', side_effect=replies):
                self.assertIn('verbunden', canvas.device_status())

    def test_safe_errors(self):
        self.assertIn('FIDO2-PIN', canvas.key_error(b'Incorrect PIN'))
        self.assertIn('resident', canvas.key_error(b'No resident keys'))
        self.assertNotIn('secret', canvas.key_error(b'device not found secret'))
        self.assertNotIn('secret', canvas.key_error(b'unknown error secret'))

    def test_retry_after_empty_import(self):
        wizard = Mock()
        wizard.busy.side_effect = lambda *a, **k: contextlib.nullcontext()
        wizard.choose.side_effect = ['read', 'read', '1']
        attempts = []
        pin = Mock()
        pin.wait.return_value = 0
        def read(cmd, *, cwd, timeout, env, stdin, stdout, stderr):
            self.assertEqual(cmd[1:], ['-K'])
            self.assertEqual(timeout, 120)
            self.assertIs(stdin, pin.stdout)
            self.assertEqual(env['CELESTIA_RESIDENT_IMPORT'], '1')
            self.assertEqual((stdout, stderr), (subprocess.DEVNULL, subprocess.PIPE))
            attempts.append(cwd)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(cmd, 1, stderr=b'Provider "internal" returned failure -4')
            (cwd/'handle').touch(mode=0o600)
            return subprocess.CompletedProcess(cmd, 0)
        with tempfile.TemporaryDirectory() as tmp, patch.object(launcher, 'ui', wizard), \
                patch.object(canvas, 'device_status', return_value='YubiKey verbunden'), \
                patch.object(subprocess, 'Popen', return_value=contextlib.nullcontext(pin)), \
                patch.object(subprocess, 'run', read):
            picked = launcher.choose_identity(Path(tmp).resolve(), {})
            self.assertEqual(picked, attempts[1]/'handle')
            self.assertIn('OpenSSH', wizard.choose.call_args_list[1].args[0])

    def test_only_known_status_lines(self):
        wizard = Mock()
        wizard.busy.side_effect = lambda *a, **k: contextlib.nullcontext()
        canvas.installation(wizard, io.BytesIO(b'other output\nUbuntu packages and private bridges\n'
            b'Building auth-api\nStarting bad\x1b[0m\nChecking provider placement\n'))
        self.assertEqual([x.kwargs['percent'] for x in wizard.busy.call_args_list], [0, 20, 80])
