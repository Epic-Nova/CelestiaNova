"""Offline PIV coverage. Only synthetic keys, no card or server."""
from pathlib import Path
import os
import socket
import time
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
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

    def test_pin_pipe_with_real_ssh_add(self):
        # Synthetic agent and dummy answer. No desktop agent, card or library.
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp, socket.socket(socket.AF_UNIX) as agent:
            path = Path(tmp)/'agent'
            agent.bind(str(path))
            agent.listen()
            agent.settimeout(5)
            prompt = Path(tmp)/'canvas'
            prompt.write_text("#!/bin/sh\n[ \"$1\" = --piv-pin ] || exit 1\necho 786512\n")
            prompt.chmod(0o700)
            add = b.tool('ssh-add')
            steps = []
            with patch.dict(os.environ, CELESTIA_OWNER_CANVAS='1'), patch.object(b, 'canvas_tool', return_value=prompt):
                with ThreadPoolExecutor(1) as pool:
                    task = pool.submit(b.piv_login, add, '/fake', path, steps.append)
                    with agent.accept()[0] as conn:
                        conn.settimeout(5)
                        with conn.makefile('rb') as stream:
                            size, = struct.unpack('>I', stream.read(4))
                            self.assertEqual(stream.read(size), bytes([20])+struct.pack('>I',5)+b'/fake'+struct.pack('>I',6)+b'786512')
                            conn.sendall(bytes.fromhex('0000000106'))
                    task.result()
                self.assertEqual(steps, ['pin-dialog', 'login'])
                for rc in (2, 13, 15):
                    prompt.write_text(f'#!/bin/sh\nexit {rc}\n')
                    with self.assertRaises(b.Invalid), patch.object(subprocess, 'run') as invoke:
                        b.piv_login(add, '/fake', path, steps.append)
                    invoke.assert_not_called()

    def test_session_reuse_lock_and_expiry(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, CELESTIA_OWNER_CANVAS='1'):
            folder = Path(root)
            private = folder/'fixture'
            subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',private],check=True)
            key = ' '.join((folder/'fixture.pub').read_text().split()[:2])
            identity = b.remember_piv(folder,key)

            def login(add,provider,sock,trace):
                subprocess.run([add,private],env={**b.ssh_env(),'SSH_AUTH_SOCK':str(sock)},
                               capture_output=True,check=True)

            with patch.object(b,'piv_provider',return_value='/fake/provider'), \
                    patch.object(b,'piv_certificate',return_value=(key,'first','')) as card, \
                    patch.object(b,'piv_login',side_effect=login) as unlock, \
                    patch.object(b,'session_directory',return_value=folder/'session'):
                with b.piv_agent(identity,remember=True) as (_,sock,_):
                    self.assertTrue(sock.is_socket())
                try:
                    self.assertEqual(b.active_session(folder),sock)
                    self.assertEqual(b.admin_key(identity),key)
                    unlock.assert_called_once()
                    card.return_value = (key,'replaced','')
                    with self.assertRaisesRegex(b.Invalid,'YubiKey changed'):
                        b.admin_key(identity)
                finally:
                    b.lock_session(sock)
                self.assertIsNone(b.active_session(folder))
                card.return_value = (key,'first','')
                with patch.object(b,'PIV_TTL',2):
                    with b.piv_agent(identity,remember=True) as (_,sock,_):
                        self.assertTrue(sock.is_socket())
                    for _ in range(60):
                        if not sock.exists():
                            break
                        time.sleep(.1)
                    self.assertFalse(sock.exists())
                    self.assertIsNone(b.active_session(folder))

    def test_private_agent_and_binding(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            for name in ('card', 'other'):
                subprocess.run(['ssh-keygen', '-q', '-t', 'rsa', '-b', '2048', '-N', '', '-f', folder/name], check=True)
            key = ' '.join((folder/'card.pub').read_text().split()[:2])
            identity = b.remember_piv(folder, key)
            self.assertEqual(identity.stat().st_mode & 0o777, 0o600)
            run = subprocess.run
            token = folder/'card'

            def add(cmd, **kwargs):
                if cmd[1] == '-s':
                    self.assertEqual(kwargs['env']['SSH_ASKPASS_REQUIRE'], 'never')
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

class ReaderRecovery(unittest.TestCase):
    def test_only_reader_errors_retry(self):
        reader=b.PivReadError('busy','reader',1)
        pem=b'-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----\n'
        with patch.object(b,'tool',side_effect=lambda name:name),patch.object(b.shutil,'which',return_value='/bin/ykman'),patch.object(time,'sleep'),patch.object(b,'piv_read',side_effect=[reader,reader,reader,pem]) as read:
            self.assertEqual(b.read_slot_9a()[0],pem)
            self.assertEqual(read.call_args.args[0],['ykman','piv','certificates','export','9a','-'])
            read.reset_mock()
            read.side_effect=b.PivReadError('missing','slot',1)
            with self.assertRaises(b.PivReadError):
                b.read_slot_9a()
            read.assert_called_once()
