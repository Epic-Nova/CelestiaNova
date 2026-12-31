import contextlib
import io
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

import owner_canvas as canvas
from owner_diagnostics import Diagnostics, classify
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
            self.assertEqual(cmd[1:], ['-vv', '-K'])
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

    def test_piv_session_options(self):
        wizard = Mock()
        wizard.busy.side_effect = lambda *a, **k: contextlib.nullcontext()
        wizard.choose.side_effect = ['save9a', 'resume9a', 'lock9a', launcher.Cancelled]
        b = launcher.owner.bootstrap
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            root = Path(tmp).resolve()
            sock = root/'session'
            stack.enter_context(patch.dict(launcher.os.environ))
            stack.enter_context(patch.object(launcher,'ui',wizard))
            stack.enter_context(patch.object(canvas,'device_status',return_value='YubiKey connected'))
            stack.enter_context(patch.object(b,'active_session',side_effect=[None,sock,sock,None]))
            stack.enter_context(patch.object(b,'read_slot_9a',return_value=(b'cert','fp')))
            stack.enter_context(patch.object(b,'piv_certificate',return_value=('ssh-rsa lab','fp','2030')))
            stack.enter_context(patch.object(b,'piv_provider',return_value='fixture'))
            agent = stack.enter_context(patch.object(b,'piv_agent'))
            first = launcher.choose_identity(root,{})
            self.assertTrue(agent.call_args.kwargs['remember'])
            self.assertEqual(launcher.choose_identity(root,{}),first)
            self.assertEqual(launcher.os.environ[b.SESSION_ENV],sock.name)
            self.assertTrue(agent.call_args.kwargs['test'])
            with self.assertRaises(launcher.Cancelled):
                launcher.choose_identity(root,{})
            self.assertNotIn(b.SESSION_ENV,launcher.os.environ)
            self.assertIn('lock9a',dict(wizard.choose.call_args_list[2].args[1]))

    def test_piv_preview_before_provider_and_explicit_failure(self):
        wizard = Mock()
        wizard.busy.side_effect = lambda *a, **k: contextlib.nullcontext()
        wizard.choose.side_effect = ['piv9a', launcher.Cancelled]
        fingerprint = ':'.join(f'{i:02X}' for i in range(32))
        b = launcher.owner.bootstrap
        with tempfile.TemporaryDirectory() as tmp, patch.object(launcher, 'ui', wizard), \
                patch.object(canvas, 'device_status', return_value='YubiKey connected'), \
                patch.object(b, 'read_slot_9a', return_value=(b'cert', fingerprint)), \
                patch.object(b, 'piv_certificate', return_value=('ssh-rsa lab', fingerprint, '2030')), \
                patch.object(b, 'piv_provider', side_effect=b.Invalid('Provider missing')), \
                patch.object(b, 'piv_agent') as agent:
            with self.assertRaises(launcher.Cancelled):
                launcher.choose_identity(Path(tmp).resolve(), {})
            wizard.confirm.assert_called_once()
            preview = wizard.confirm.call_args.args[0]
            self.assertIn(fingerprint, ':'.join(preview.splitlines()[1:5]))
            self.assertIn('Provider missing', wizard.show.call_args.args[0])
            self.assertEqual(wizard.show.call_args.kwargs['severity'], 3)
            log = (Path(tmp)/'yubikey.log').read_text()
            self.assertIn('piv9a-failed step=provider', log)
            self.assertNotIn('Provider missing', log)
            self.assertNotIn(fingerprint, log)
            agent.assert_not_called()

    def test_build_progress_stream(self):
        import owner_receiver as receiver
        import sys
        raw=io.StringIO()
        with contextlib.redirect_stdout(raw):
            proc=receiver.stream_build([sys.executable,'-c',
                "import sys; print('#11 37.62 [42/263] Building CXX object secret',file=sys.stderr); sys.exit(1)"],None,5)
        self.assertEqual(proc.returncode,1)
        self.assertIn(b'secret',proc.stderr)
        self.assertNotIn('secret',raw.getvalue())
        self.assertIn('NOVA_BUILD cpp 11 42 263',raw.getvalue())
        self.assertNotIn('complete',raw.getvalue())
        wizard=Mock()
        update=Mock()
        wizard.busy.return_value=contextlib.nullcontext(update)
        log=Mock()
        with patch.dict('os.environ',CELESTIA_UI_LANGUAGE='en'):
            canvas.installation(wizard,io.BytesIO(b'Building owner\n'+raw.getvalue().encode()+
                b'NOVA_BUILD rust 11 0 0 142 60\nNOVA_BUILD secret 1 1 2 3 0\n'
                b'NOVA_BUILD cpp 1 8 3 1 0\nNOVA_BUILD complete 0 0 0 150 0\n'),log)
        self.assertEqual(update.call_count,3)
        self.assertIn('42/263',update.call_args_list[0].args[0])
        self.assertIn('02:22',update.call_args_list[1].args[0])
        self.assertIn('No output for 60s',update.call_args_list[1].args[0])
        self.assertIn('Image built',update.call_args.args[0])
        self.assertNotIn('secret',str(log.mock_calls))

    def test_buildkit_steps_and_timeout(self):
        import owner_receiver as receiver
        import sys
        self.assertEqual(receiver.build_step(b'#8 [celestia_release 4/6] RUN cargo fetch --locked'),('fetch',8,4,6))
        self.assertEqual(receiver.build_step(b'#11 37.62    Compiling hyper'),('rust',11,0,0))
        self.assertIsNone(receiver.build_step(b'NOVA_BUILD complete 0 0 0 1 0'))
        with self.assertRaises(subprocess.TimeoutExpired):
            receiver.stream_build([sys.executable,'-c','import time; time.sleep(20)'],None,0.1)

    def test_only_known_status_lines(self):
        wizard = Mock()
        update=Mock()
        wizard.busy.side_effect = lambda *a, **k: contextlib.nullcontext(update)
        canvas.installation(wizard, io.BytesIO(b'other output\nUbuntu packages and private bridges\n'
            b'Building auth-api\nStarting bad\x1b[0m\nChecking provider placement\n'))
        wizard.busy.assert_called_once()
        self.assertTrue(wizard.busy.call_args.kwargs['terminal'])
        self.assertEqual([x.args[2] for x in update.call_args_list], [20,80])
        self.assertIn('auth-api',update.call_args_list[0].args[0])

    def test_prepare_private_bytes_never_reach_panel(self):
        wizard, update = Mock(), Mock()
        wizard.busy.return_value=contextlib.nullcontext(update)
        data=b'nova:ssh\nnova:packages\nnova:vpn\nPrivateKey = secret\n'
        result=launcher.owner.bootstrap.prepare_stream(io.BytesIO(data),wizard)
        self.assertEqual(result,b'PrivateKey = secret\n')
        self.assertEqual(update.call_count,2)
        self.assertNotIn('secret',str(wizard.mock_calls)+str(update.mock_calls))


class DiagnosticTests(unittest.TestCase):
    def test_install_failure_log(self):
        import owner_receiver as receiver
        from owner_diagnostics import InstallDiagnostics
        wizard = Mock()
        wizard.busy.return_value = contextlib.nullcontext(Mock())
        with tempfile.TemporaryDirectory() as tmp:
            log = InstallDiagnostics(Path(tmp))
            raw = io.StringIO()
            proc = subprocess.CompletedProcess([], 1, b'', b'Temporary failure resolving secret.example')
            with patch.object(subprocess,'run',return_value=proc), contextlib.redirect_stdout(raw):
                with self.assertRaises(RuntimeError):
                    receiver.run('docker','build','secret')
            events = (b'NOVA_STAGE bridge-app\nBuilding owner\n'+raw.getvalue().encode()
                      + b'NOVA_STOP 102 validation\nNOVA_FAIL docker-build 1 secret\n'
                      + b'NOVA_STAGE secret\nBuilding secret\nsecret.example\n')
            canvas.installation(wizard,io.BytesIO(events),log)
            self.assertEqual(log.failure,'docker-build exit=1 category=dns')
            content=log.path.read_text()
            self.assertIn('bridge-app',content)
            self.assertIn('stage=Building-owner',content)
            self.assertIn('line=102',content)
            self.assertNotIn('secret',content+raw.getvalue())
            self.assertEqual(log.path.stat().st_mode & 0o777,0o600)
            self.assertFalse((Path(tmp)/'yubikey.log').exists())

    def test_install_log_refuses_links(self):
        from owner_diagnostics import InstallDiagnostics
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'protected').write_text('private')
            (root/'install.log').symlink_to(root/'protected')
            self.assertFalse(InstallDiagnostics(root).available)
            self.assertEqual((root/'protected').read_text(),'private')


    def test_external_output_is_never_copied(self):
        raw = b'PIN_INVALID secret=555888 /Users/private/path\nProvider "internal" returned failure -4\n'
        tags = classify(raw)
        self.assertIn('pin-invalid', tags)
        self.assertIn('provider-code=-4', tags)
        self.assertNotIn('555888', tags)
        self.assertNotIn('/Users', tags)
        self.assertEqual(classify(b'secret'), 'unclassified')
        self.assertEqual(classify(None), 'no-output')

    def test_log_refuses_links_and_unrelated_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root/'other'
            target.write_text('private')
            target.chmod(0o600)
            log = root/'yubikey.log'
            log.symlink_to(target)
            self.assertFalse(Diagnostics(root).available)
            log.unlink()
            log.hardlink_to(target)
            self.assertFalse(Diagnostics(root).available)
            log.unlink()
            target.rename(log)
            self.assertFalse(Diagnostics(root).available)
            self.assertEqual(log.read_text(), 'private')

    def test_size_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            diag = Diagnostics(Path(tmp))
            for _ in range(1000):
                diag.record('ssh-keygen-finished', exit=1, signals='device-not-found')
            self.assertTrue(diag.available)
            self.assertLessEqual(diag.path.stat().st_size, 65536)
            self.assertIn('device-not-found', diag.path.read_text())
