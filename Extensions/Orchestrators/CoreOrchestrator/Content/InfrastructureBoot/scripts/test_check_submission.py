"""Offline owner checks and a temporary loopback SMTP server."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import check_submission as check
import owner
import owner_novaverse as site
import owner_receiver


class Deployment(unittest.TestCase):
    def setUp(self):
        self.marker = dict(sources=site.pins(), images={})
        self.r = Mock(ROOT=Path('/etc/celestia-owner'), networks=owner_receiver.networks)
        self.items = {}
        for i, name in enumerate(('stalwart', site.ROLE), 1):
            image = 'sha256:' + str(i)*64
            self.marker['images'][name] = image
            self.items['cn-owner-' + name] = dict(
                Id=str(i)*64, Name='/cn-owner-' + name, Image=image,
                State=dict(Running=True, Restarting=False), HostConfig=dict(Privileged=False),
                NetworkSettings={'Networks': {'cn-data': {'IPAddress': dict(self.r.networks(name))['data']}}})
        self.website = self.items[site.NAME]
        self.website.update(Config=dict(User='www-data'), Mounts=[dict(
            Destination=check.BUNDLE, Source=str(self.r.ROOT/'trust/bundle.pem'), RW=False)])
        self.website['HostConfig']['ExtraHosts'] = [site.ALIAS, site.MAIL_ALIAS]
        self.r.run.side_effect = lambda *cmd: json.dumps([self.items[cmd[-1]]])

    def test_selects_the_installed_website_by_id(self):
        self.assertEqual(self.website['Id'], check.container(self.r, self.marker))

    def test_missing_alias_or_writable_trust_stops_the_check(self):
        self.website['HostConfig']['ExtraHosts'].remove(site.MAIL_ALIAS)
        with self.assertRaisesRegex(RuntimeError, 'upgrade_novaverse'):
            check.container(self.r, self.marker)
        self.website['HostConfig']['ExtraHosts'].append(site.MAIL_ALIAS)
        self.website['Mounts'][0]['RW'] = True
        with self.assertRaisesRegex(RuntimeError, 'read-only CA'):
            check.container(self.r, self.marker)

    def test_wrong_mail_address_stops_the_check(self):
        self.items['cn-owner-stalwart']['NetworkSettings']['Networks']['cn-data']['IPAddress'] = '192.0.2.1'
        with self.assertRaisesRegex(RuntimeError, 'stalwart'):
            check.container(self.r, self.marker)

    def test_wrong_website_image_stops_the_check(self):
        self.website['Image'] = 'sha256:' + '9'*64
        with self.assertRaisesRegex(RuntimeError, 'novaverse'):
            check.container(self.r, self.marker)

    def test_remote_probes_the_private_port_as_www_data_and_suppresses_unexpected_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.r.ROOT = Path(tmp).resolve()
            (self.r.ROOT/'.deployment.lock').touch()
            self.r.run.side_effect = None
            self.r.run.return_value = 'peer payload'
            with patch.object(Path, 'stat', return_value=Mock(st_uid=0, st_mode=0o700)), \
                    patch.object(site, 'private', return_value=json.dumps(self.marker)), \
                    patch.object(check, 'container', return_value=self.website['Id']), \
                    self.assertRaisesRegex(RuntimeError, '^Unexpected SMTP check result.$'):
                check.remote(self.r)
            args = self.r.run.call_args.args
            self.assertEqual(args[:6], ('docker', 'exec', '--user', 'www-data', self.website['Id'], 'php'))
            self.assertIn("gethostbynamel('mlsrv1.epicnova.net') !== ['172.30.240.14']", args[-1])
            self.assertIn("probe('mlsrv1.epicnova.net', '172.30.240.14', 465, '/etc/ssl/certs/ca-certificates.crt')", args[-1])

    def test_owner_payload_includes_the_check_and_uses_the_pinned_connection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules):
            fake = Path(tmp)/'receiver.py'
            fake.write_text("def host(): raise RuntimeError('owner verified first')")
            with patch.object(owner_receiver, '__file__', str(fake)), \
                    patch.object(owner, 'private', return_value='{"identity":"/owner/key"}'), \
                    patch.object(owner.bootstrap, 'owner_connection', return_value=contextlib.nullcontext(['ssh'])) as ssh, \
                    patch.object(owner.bootstrap, 'fido_env', return_value={}), \
                    patch.object(check.subprocess, 'run', return_value=Mock(returncode=0)) as run:
                check.send(Path(tmp))
            ssh.assert_called_once_with(Path('/owner/key'), Path(tmp)/'host.pub')
            self.assertEqual(run.call_args.args[0], ['ssh', 'sudo -n /usr/bin/python3 -IB -'])
            with self.assertRaisesRegex(SystemExit, 'owner verified first'):
                exec(run.call_args.kwargs['input'], {})


@unittest.skipUnless(shutil.which('php') and shutil.which('openssl'), 'PHP and OpenSSL required for TLS fixtures')
class Submission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)

        def openssl(*cmd):
            subprocess.run(['openssl', *cmd], cwd=cls.root, capture_output=True, check=True, timeout=15)

        for name in ('trusted', 'other'):
            openssl('req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=' + name, '-keyout', name + '.key', '-out', name + '.crt')
        openssl('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=mail.example.test',
                '-keyout', 'leaf.key', '-out', 'leaf.csr')
        (cls.root/'ext').write_text('subjectAltName=DNS:mail.example.test\nextendedKeyUsage=serverAuth\n')
        openssl('x509', '-req', '-in', 'leaf.csr', '-CA', 'trusted.crt', '-CAkey', 'trusted.key',
                '-set_serial', '42', '-days', '1', '-extfile', 'ext', '-out', 'leaf.crt')

    def run_probe(self, host='mail.example.test', ca='trusted', reply=b'250-AUTH PLAIN LOGIN\r\n250 SIZE 4000\r\n'):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.root/'leaf.crt', self.root/'leaf.key')
        names, commands = [], []
        context.set_servername_callback(lambda _, name, _ctx: names.append(name))

        def serve(listener):
            raw, _ = listener.accept()
            raw.settimeout(4)
            try:
                with raw, context.wrap_socket(raw, server_side=True) as conn, conn.makefile('rb') as lines:
                    conn.sendall(b'220 mail.example.test ESMTP\r\n')
                    for line in lines:
                        commands.append(line)
                        if line.startswith(b'EHLO '):
                            conn.sendall(b'250-mail.example.test\r\n' + reply)
            except (ssl.SSLError, ConnectionError):
                pass  # The client closes at TLS verification failure.

        with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
            listener.settimeout(4)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            server = pool.submit(serve, listener)
            args = [host, '127.0.0.1', listener.getsockname()[1], str(self.root/(ca + '.crt'))]
            php = check.PROBE + 'probe(...' + json.dumps(args) + ');'
            result = subprocess.run(['php', '-r', php], capture_output=True, text=True, timeout=8, check=True)
            server.result()
        self.assertEqual(names, [host])
        return result.stdout, commands

    def test_trusted_certificate_auth_advertised_and_no_login_or_submission(self):
        result, commands = self.run_probe()
        self.assertRegex(result, '^ok [0-9]+$')
        self.assertEqual(commands, [b'EHLO [172.30.240.11]\r\n', b'QUIT\r\n'])

    def test_wrong_name_and_untrusted_certificate_fail_before_smtp(self):
        self.assertEqual(self.run_probe(host='wrong.example.test'), ('tls', []))
        self.assertEqual(self.run_probe(ca='other'), ('tls', []))

    def test_invalid_reply_or_unsupported_auth_fails_without_relaying_the_banner(self):
        self.assertEqual(self.run_probe(reply=b'550 denied\r\n')[0], 'smtp')
        self.assertEqual(self.run_probe(reply=b'250 AUTH XOAUTH2 LOGIN-PLUS\r\n')[0], 'auth')


if __name__ == '__main__':
    unittest.main()
