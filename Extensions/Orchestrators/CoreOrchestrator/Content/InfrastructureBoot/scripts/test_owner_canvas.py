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
            data = plistlib.dumps([{'IORegistryEntryChildren': [{'USB Product Name': p} for p in products]}])
            with patch.object(canvas.sys, 'platform', 'darwin'), patch.object(subprocess, 'check_output', return_value=data):
                self.assertIn(expected, canvas.device_status())

    def test_retry_after_empty_import(self):
        wizard = Mock()
        wizard.choose.side_effect = ['read', 'read', '1']
        attempts = []
        def read(_, action, flag, target):
            target.mkdir(mode=0o700)
            attempts.append(target)
            if len(attempts) == 1:
                raise subprocess.CalledProcessError(1, 'ssh-keygen')
            (target/'handle').touch(mode=0o600)
        with tempfile.TemporaryDirectory() as tmp, patch.object(launcher, 'ui', wizard), patch.object(launcher, 'run', read):
            picked = launcher.choose_identity(Path(tmp).resolve(), {})
            self.assertEqual(picked, attempts[1]/'handle')
            self.assertIn('OpenSSH', wizard.choose.call_args_list[1].args[0])

    def test_only_known_status_lines(self):
        wizard = Mock()
        wizard.busy.side_effect = lambda *a, **k: contextlib.nullcontext()
        canvas.installation(wizard, io.BytesIO(b'other output\nUbuntu packages and private bridges\n'
            b'Building auth-api\nStarting bad\x1b[0m\nChecking provider placement\n'))
        self.assertEqual([x.kwargs['percent'] for x in wizard.busy.call_args_list], [0, 20, 80])
