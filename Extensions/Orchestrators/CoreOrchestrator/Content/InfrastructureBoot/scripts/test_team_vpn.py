"""Offline owner, NovaVerse and native CDN boundary checks."""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import enable_team_vpn as seed
import owner_release
import team_vpn_worker as worker

ISSUER = '11111111-1111-4111-8111-111111111111'
TARGET = '22222222-2222-4222-8222-222222222222'
OTHER = '33333333-3333-4333-8333-333333333333'


class TeamVpn(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(worker, OWNER_UID=os.getuid(), WEBSITE_UID=os.getuid(),
                                         POLICY=self.home/'policy.json', PEERS=self.home/'peers.json',
                                         RUNTIME=self.home/'storage/work/.runtime'))
        self.enterContext(patch.object(seed, 'ROOT', self.home))
        self.entries = {f'scripts/{name}': (owner_release.HERE/name).read_bytes() for name in owner_release.HELPERS}
        self.zip = seed.archive(self.entries)
        self.ledger = {
            'self': dict(account=ISSUER, device='Personal', address='10.77.241.2/32'),
            'assigned': dict(account=ISSUER, device='Test', address='10.77.241.4/32',
                             target=dict(id=TARGET, name='Hidden', email='private@example.test')),
            'removed': dict(account=OTHER, device='Disabled', address='10.77.241.5/32',
                            target=dict(id=TARGET)),
        }
        self.write(worker.POLICY, {'accounts': [ISSUER]})
        self.write(worker.PEERS, self.ledger)

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def call(self, cmd):
        client, server = socket.socketpair()
        with client, server:
            client.sendall((cmd + '\n').encode())
            client.shutdown(socket.SHUT_WR)
            worker.serve(server)
            server.shutdown(socket.SHUT_WR)
            return client.recv(65536)

    def test_self_target_revocation_and_no_issuer_or_key_disclosure(self):
        self.assertEqual(json.loads(self.call('profiles ' + TARGET)), {
            'profiles': [{'device': 'Test', 'address': '10.77.241.4/32'}]})
        self.assertEqual(json.loads(self.call('profiles ' + ISSUER)), {
            'profiles': [{'device': 'Personal', 'address': '10.77.241.2/32'}]})
        self.assertEqual(json.loads(self.call('profiles ' + OTHER)), {'profiles': []})
        del self.ledger['assigned']
        self.write(worker.PEERS, self.ledger)
        self.assertEqual(json.loads(self.call('profiles ' + TARGET)), {'profiles': []})

    def test_missing_corrupt_or_untrusted_inventory_is_distinct_from_empty(self):
        self.ledger['assigned']['target'] = {}
        self.write(worker.PEERS, self.ledger)
        self.assertIsNone(json.loads(self.call('profiles ' + ISSUER))['profiles'])
        self.write(worker.PEERS, {})
        worker.PEERS.chmod(0o644)
        self.assertIsNone(json.loads(self.call('profiles ' + TARGET))['profiles'])
        worker.PEERS.unlink()
        self.assertIsNone(json.loads(self.call('profiles ' + TARGET))['profiles'])

    def test_peer_and_request_constraints(self):
        for command in ('profiles ../keys', 'profiles ' + ISSUER + ' ' + TARGET, 'delete', 'vpn.create'):
            self.assertEqual(self.call(command), b'')
        with patch.object(worker, 'WEBSITE_UID', os.getuid() + 1):
            self.assertEqual(self.call('scripts'), b'')
            self.assertEqual(self.call('profiles ' + ISSUER), b'')

    def test_immutable_seed_no_credentials_index_visibility_and_integrity(self):
        self.entries['scripts/team-vpn/CelestiaVPN.conf'] = b'never include'
        self.assertEqual(self.zip, seed.archive(self.entries))
        self.assertEqual(worker.DIGEST, hashlib.sha256(self.zip).hexdigest())
        with zipfile.ZipFile(io.BytesIO(self.zip)) as bundle:
            self.assertEqual(set(bundle.namelist()), {*seed.SCRIPTS, 'README.txt'})
            self.assertIn(b'\r\n', bundle.read('Windows.cmd'))
            self.assertIn(b'setup scripts only', bundle.read('README.txt'))
        seed.seed(self.zip)
        seed.seed(self.zip)
        self.assertEqual(self.call('scripts'), self.zip)
        root = worker.RUNTIME/'cdn-publication'
        entry, = json.loads((root/'index.json').read_bytes())['assets']
        self.assertEqual(entry['sha256'], worker.DIGEST)
        self.assertTrue(entry['reference'].startswith('cdn:Protected/'))
        self.assertEqual(entry['size'], len(self.zip))
        (root/'objects'/worker.DIGEST).write_bytes(b'changed')
        with self.assertRaises(ValueError):
            worker.scripts()

    def test_existing_pinned_publication_remains_byte_identical(self):
        root = worker.RUNTIME/'cdn-publication'
        root.mkdir(parents=True)
        (root/'index.json').write_bytes(b'custom index')
        seed.seed(self.zip)
        seed.seed(self.zip)
        self.assertEqual((root/'index.json').read_bytes(), b'custom index')
        self.assertEqual(worker.scripts(), self.zip)
        path = worker.RUNTIME/('cdn-team-vpn-' + worker.VERSION)/'index.json'
        path.write_text('invalid index')
        with self.assertRaises(ValueError):
            worker.scripts()

    def test_package_payload_and_updates_are_bound_to_the_reviewed_files(self):
        program = seed.payload(self.entries)
        compile(program, 'owner-team-vpn', 'exec')
        self.entries['scripts/team-vpn/setup.py'] += b'\n'
        with self.assertRaises(ValueError):
            seed.payload(self.entries)
        path = self.home/'unit'
        seed.write_once(path, b'original', 0o600)
        seed.write_once(path, b'original', 0o600)
        with self.assertRaises(RuntimeError):
            seed.write_once(path, b'changed', 0o600)
        self.assertEqual(path.read_bytes(), b'original')
