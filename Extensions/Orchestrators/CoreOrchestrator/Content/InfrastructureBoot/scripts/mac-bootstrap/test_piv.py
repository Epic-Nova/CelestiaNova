"""Offline PIV coverage. Only synthetic keys, no card or server."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import bootstrap as b


class PivTests(unittest.TestCase):
    def test_card_errors_do_not_expose_raw_output(self):
        for marker, reason in [(b'Failed to connect to yubikey', 'reader'),
                               (b'Failed fetching certificate', 'slot')]:
            result = subprocess.CompletedProcess([], 1, stderr=marker+b' confidential')
            with patch.object(subprocess, 'run', return_value=result), self.assertRaises(b.PivReadError) as caught:
                b.piv_read(['test'], 'read failed')
            self.assertEqual(caught.exception.reason, reason)
            self.assertNotIn('confidential', str(caught.exception))

    def test_certificate(self):
        tool, read = b.tool, b.piv_read
        for usage in ('digitalSignature', 'keyEncipherment'):
            cert = subprocess.check_output(['openssl', 'req', '-x509', '-newkey', 'ec',
                '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', '/dev/null',
                '-subj', '/CN=Lab', '-addext', 'keyUsage='+usage], stderr=subprocess.DEVNULL)

            def reader(cmd, *args):
                if cmd[0] == '/fake/piv':
                    self.assertEqual(cmd[1:], ['-a', 'read-certificate', '-s', '9a'])
                    return cert
                return read(cmd, *args)

            with patch.object(b, 'tool', lambda name: '/fake/piv' if name == 'yubico-piv-tool' else tool(name)), \
                    patch.object(b, 'piv_read', reader):
                if usage == 'digitalSignature':
                    key, fingerprint, _ = b.piv_certificate()
                    self.assertTrue(key.startswith('ecdsa-sha2-nistp256 '))
                    output = subprocess.check_output(['openssl', 'x509', '-noout', '-sha256', '-fingerprint'], input=cert)
                    self.assertEqual(fingerprint, output.decode().strip().split('=')[1])
                else:
                    with self.assertRaisesRegex(b.Invalid, 'digital signatures'):
                        b.piv_certificate()

    def test_private_agent_and_binding(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            for name in ('card', 'other'):
                subprocess.run(['ssh-keygen', '-q', '-t', 'ecdsa', '-N', '', '-f', folder/name], check=True)
            key = ' '.join((folder/'card.pub').read_text().split()[:2])
            identity = b.remember_piv(folder, key)
            self.assertEqual(identity.stat().st_mode & 0o777, 0o600)
            run = subprocess.run
            token = folder/'card'

            def add(cmd, **kwargs):
                if cmd[1] == '-s':
                    self.assertEqual(kwargs['env']['CELESTIA_PIV_LOGIN'], '1')
                    return run([cmd[0], token], **kwargs)
                return run(cmd, **kwargs)

            with patch.object(b, 'piv_provider', return_value='/fake/ykcs11'), \
                    patch.object(b, 'piv_certificate', return_value=(key, '', '')), \
                    patch.object(b, 'pin', return_value='ssh-ed25519 lab'), \
                    patch.object(subprocess, 'run', add):
                with self.assertRaisesRegex(b.Invalid, 'changed after review'):
                    with b.piv_agent(identity, approved='different'):
                        self.fail('accepted changed certificate')
                self.assertEqual(b.admin_key(identity), key)
                with b.owner_connection(identity, None) as args:
                    socket = Path(next(a.split('=', 1)[1] for a in args if a.startswith('IdentityAgent=')))
                    self.assertTrue(socket.is_socket())
                    self.assertIn('IdentitiesOnly=yes', args)
                    self.assertIn('ForwardAgent=no', args)
                    self.assertEqual(Path(args[args.index('-i')+1]).read_text().strip(), key)
                self.assertFalse(socket.exists())
                token = folder/'other'
                with self.assertRaisesRegex(b.Invalid, 'signature'):
                    b.admin_key(identity)
                identity.write_text('changed')
                with self.assertRaisesRegex(b.Invalid, 'does not match'):
                    b.admin_key(identity)
