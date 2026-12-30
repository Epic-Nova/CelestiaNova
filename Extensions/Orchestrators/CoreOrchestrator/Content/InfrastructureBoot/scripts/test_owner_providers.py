"""Owner provider wiring, using disposable TLS identities and no networking."""
import base64
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import owner
import owner_providers as providers
import owner_receiver as receiver


def tls_fixture(root):
    folder = root/'secrets/providers'
    with tempfile.TemporaryDirectory() as temp:
        def openssl(*cmd):
            subprocess.run(['openssl', *cmd], check=True, capture_output=True, cwd=temp)

        for stem in ('ca', 'primary', 'host'):
            openssl('ecparam', '-name', 'prime256v1', '-genkey', '-noout', '-out', stem+'.key')
        cfg = Path(temp)/'openssl.cnf'
        cfg.write_text('[req]\ndistinguished_name=dn\n[dn]\n[root]\nbasicConstraints=critical,CA:TRUE\n'
                       'keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n')
        openssl('req', '-new', '-x509', '-key', 'ca.key', '-config', cfg, '-extensions', 'root',
                '-days', '1', '-subj', '/CN=Fixture CA', '-out', folder/'ca.pem')
        for stem, hostname in (('primary', 'celestia'), ('host', 'provider-host')):
            (folder/(stem+'.key')).write_bytes((Path(temp)/(stem+'.key')).read_bytes())
            openssl('req', '-new', '-key', stem+'.key', '-subj', '/CN='+hostname, '-out', 'leaf.csr')
            cfg.write_text('basicConstraints=critical,CA:FALSE\nsubjectAltName=DNS:'+hostname+
                           '\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n'
                           'subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n')
            openssl('x509', '-req', '-in', 'leaf.csr', '-CA', folder/'ca.pem', '-CAkey', 'ca.key',
                    '-CAcreateserial', '-CAserial', 'ca.srl', '-extfile', cfg, '-days', '1', '-out', folder/(stem+'.crt'))


def provider_fixture(root):
    tls_fixture(root)
    directory = root/'providers'
    (directory/'packages').mkdir()
    rows, contracts = [], []
    for identifier, kind in providers.TYPES.items():
        body = b'<?php // fixture '+kind.encode()
        sha = hashlib.sha256(body).hexdigest()
        (directory/'packages'/(sha+'.php')).write_bytes(body)
        package = dict(provider_id=identifier, version='1.4.0', sha256=sha)
        rows.append(package)
        actions = {'submit': dict(method='POST', path='/api/v1/authentication/challenges/{challenge_id}/steps/{step_id}')}
        if kind == 'password':
            actions['start'] = dict(method='POST', path='/api/v1/authentication/challenges')
        contract = dict(id=identifier, kind=kind, status='available', actions=actions,
                        steps=[dict(id='fixture', fields=[dict(id='value', type='text')])])
        contracts.append(dict(package, contract=contract))
    for group, items in [('providers', rows), ('contracts', contracts)]:
        (directory/(group+'-1.4.0.json')).write_text(json.dumps(dict(schema_version=1, providers=items)))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.root = Path(tmp.name).resolve()
        (self.root/'secrets').mkdir()
        providers.init(self.root)
        provider_fixture(self.root)

    def prepare(self, **overrides):
        files = {path: base64.b64encode(letter*43).decode() for path, letter in (
            ('auth-api/infra_portal_client_secret', b'p'), ('auth-api/infra_workload_verifier', b'w'),
            ('network-portal/session-key', b's'))}
        env = {service: '' for service in ('auth-api', 'gateway', 'celestia', 'provider-host')}
        env.update(overrides)
        providers.configure(self.root, owner.private, env, files, 'auth.example.test', '00000000-0000-0000-0000-000000000001')
        return env, files

    def test_scoped_credentials_and_private_https(self):
        env, files = self.prepare()
        providers.init(self.root)
        self.assertEqual(self.prepare(), (env, files))
        self.assertIn('AUTH_PROVIDER_GATEWAY_ORIGIN=https://auth.example.test', env['auth-api'])
        self.assertIn('CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED=1', env['celestia'])
        self.assertIn('PROVIDERS_HOST_MESH_ENDPOINT=https://provider-host:8094', env['provider-host'])
        self.assertNotIn('http://', str(env))
        self.assertNotIn('LOCAL_TEST', str(env))
        for name in providers.TOKENS:
            value = (self.root/'secrets/providers'/name).read_bytes()
            self.assertNotIn(value.decode(), str(env))
            self.assertEqual(list(files.values()).count(base64.b64encode(value).decode()),
                             1 if name == 'totp-enrollment-key' else 2)
        for caller, stem in [('gateway', 'gateway'), ('celestia', 'primary')]:
            data = json.loads(base64.b64decode(files[caller+'/'+stem+'.json']))
            self.assertEqual(data['hosts'][0]['origin'], providers.HOST)
            self.assertEqual(data['hosts'][0]['token_file'], '/run/secrets/'+stem+'-host.token')
            self.assertNotIn(caller+'/mesh-writer-secret', files)
            self.assertNotIn(caller+'/host.key', files)
        self.assertEqual(len([k for k in files if k.startswith('provider-packages/')]), 2)
        self.assertIn('provider-input/provider-contracts.json', files)
        self.assertIn('celestia/keyforge_oauth-auth-api-owner-celestianova-owner-registry-client-secret', files)
        with patch.object(receiver, 'ROOT', self.root/'remote'):
            receiver.settings(dict(env=env, files=files, sources={}))
            self.assertEqual({p.name for p in (receiver.ROOT/'secrets/provider-input').iterdir()},
                             {*providers.AUTH_INPUT, 'provider-contracts.json'})

    def test_rejects_reuse_and_local_bypasses(self):
        for role, line in [('celestia', 'CELESTIA_LOCAL_TEST_MODE=1'), ('auth-api', 'INFRA_DEV_SANDBOX=development'),
                           ('provider-host', 'PROVIDERS_HOST_ALLOW_PRIVATE_HTTP=1'),
                           ('gateway', 'GATEWAY_PROVIDER_PRIMARY_ORIGIN=http://other')]:
            with self.assertRaises(ValueError):
                self.prepare(**{role: line})
        folder = self.root/'secrets/providers'
        (folder/'mesh-writer-secret').write_bytes((folder/'mesh-reader-secret').read_bytes())
        with self.assertRaisesRegex(ValueError, 'reused'):
            self.prepare()

    def test_invalid_key_or_hostname_rejected(self):
        folder = self.root/'secrets/providers'
        for file in ('primary.key', 'primary.crt'):
            (folder/file).write_bytes((folder/file.replace('primary', 'host')).read_bytes())
            with self.assertRaisesRegex(ValueError, 'TLS'):
                self.prepare()

    def test_wrong_release_and_tampered_packages_rejected(self):
        contracts = self.root/'providers/contracts-1.4.0.json'
        good = contracts.read_text()
        contracts.write_text(good.replace('1.4.0', '1.4.1'))
        with self.assertRaisesRegex(ValueError, 'release'):
            self.prepare()
        contracts.write_text(good)
        next((self.root/'providers/packages').iterdir()).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.prepare()

    def test_private_nginx_and_launch(self):
        req = {'attempt': 'test', 'sources': {'auth-api': {'domain': 'auth.example.test', 'port': '8080'},
                                             'novaverse': {'domain': 'web.example.test', 'port': '8080'}}}
        cfg = receiver.proxy_config(req, '192.0.2.1')
        self.assertIn('location = /api/v1/celestia-instances { allow 172.30.241.13; deny all;', cfg)
        self.assertIn('location = /api/v1/celestia-instances/heartbeat { allow 172.30.241.14; deny all;', cfg)
        self.assertIn('location ^~ /providers/ { return 404; }', cfg)
        self.assertLess(receiver.START_ORDER.index('auth-api'), receiver.START_ORDER.index('provider-host'))
        self.assertLess(receiver.START_ORDER.index('provider-host'), receiver.START_ORDER.index('gateway'))
        with patch.object(receiver,'ROOT',self.root), patch.object(receiver,'run',return_value='0') as command:
            receiver.launch('novaverse', 'demo', '192.0.2.1', req, True)
            args = next(c.args for c in command.call_args_list if c.args[:2]==('docker','create'))
            self.assertIn('&& php artisan migrate --database=status --path=database/migrations/status',args[-1])

    def test_worker_mounts_do_not_publish_any_port(self):
        env, files = self.prepare()
        with patch.object(receiver, 'ROOT', self.root/'remote'), patch.object(receiver, 'wait_service'), \
                patch.object(receiver, 'run', return_value='65532:65532') as command, patch.object(os, 'chown'):
            receiver.settings(dict(env=env, files=files, sources={}))
            req = {'attempt': 'test', 'sources': {'auth-api': {'domain': 'auth.example.test'}}}
            receiver.launch('provider-host', 'demo', '192.0.2.1', req)
            args = next(c.args for c in command.call_args_list if c.args[:2]==('docker','create'))
            self.assertNotIn('-p', args)
            self.assertIn('--read-only', args)
            self.assertIn('auth.example.test:172.30.241.1', args)
            self.assertIn('https://provider-host:8094/health', args[args.index('--health-cmd')+1])
            self.assertIn(str(receiver.ROOT/'secrets/provider-packages')+':/run/provider-packages:ro', args)

    def test_placement_allows_startup_delay_but_blocks_wrong_peer(self):
        env, files = self.prepare()
        with patch.object(receiver, 'ROOT', self.root/'remote'), patch.object(receiver.time, 'sleep'), \
                patch.object(receiver.socket, 'create_connection') as socket, \
                patch.object(receiver.ssl, 'create_default_context') as context, \
                patch.object(receiver.http.client, 'HTTPSConnection') as connection:
            receiver.settings(dict(env=env,files=files,sources={}))
            rows = json.loads(base64.b64decode(files['provider-host/host.json']))['providers']
            response = connection.return_value.getresponse.return_value
            connection.return_value.getresponse.side_effect = [SimpleNamespace(status=503), response, response, response]
            response.status = 200
            response.read.side_effect = [json.dumps(dict(row,state='ready',host_id='provider-host')) for row in rows]
            receiver.await_providers()
            self.assertEqual(socket.call_count, 3)
            self.assertEqual(context.return_value.wrap_socket.call_args.kwargs['server_hostname'], 'celestia')
            self.assertEqual(connection.return_value.request.call_args.args[:2], ('POST', '/providers/v1/ensure'))
            response.read.side_effect = [json.dumps(dict(rows[0],state='ready',host_id='other'))]
            with self.assertRaisesRegex(RuntimeError,'Unexpected provider'):
                receiver.await_providers()

    def test_rejects_nonmatching_live_bootstrap_state(self):
        with patch('pathlib.Path.read_text',return_value='ID=ubuntu\nVERSION_ID="22.04"'), \
                patch('os.geteuid',return_value=0), patch.object(receiver.subprocess,'run') as command:
            for status, output in [(1,b'locked\n'), (0,b'prepared\n'), (0,b'locked\nnoise')]:
                command.return_value = subprocess.CompletedProcess([],status,stdout=output)
                with self.assertRaisesRegex(RuntimeError,'Verify live'):
                    receiver.host()
                self.assertEqual(command.call_args.args[0],['/usr/local/sbin/celestia-bootstrap','verify'])


if __name__ == '__main__':
    unittest.main()
