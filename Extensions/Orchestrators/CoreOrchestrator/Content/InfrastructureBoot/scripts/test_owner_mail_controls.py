"""Exercise the owner mail adapter with isolated Stalwart 1.4 JMAP responses."""
import base64
import contextlib
import io
import json
import os
import secrets
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import owner_mail as mail
import owner_receiver


def account(uid, name, **updates):
    return {'id': uid, '@type': 'User', 'name': name, 'domainId': 'd', 'roles': {'@type': 'User'},
            'permissions': {'@type': 'Inherit'}, 'memberGroupIds': {}, 'createdAt': '2027-01-01T10:00:00Z',
            **updates}


class MailControls(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root/'mail-setup'
        self.folder.mkdir(mode=0o700)
        self.extra = self.folder/'domains.json'
        self.admin = self.folder/'admin.json'
        self.secret = secrets.token_hex(24)
        self.auth = base64.b64encode(('admin@epicnova.net:' + self.secret).encode()).decode()
        self.put(self.admin, json.dumps({'username': 'admin@epicnova.net', 'secret': self.secret}))
        self.put(self.folder/'ready', 'ok')
        stack.enter_context(patch.object(mail, 'ROOT', self.root))
        # Simulate root-owned private files without requiring root in the test runner.
        def root_info(info):
            values = list(info)
            values[4] = 0
            return os.stat_result(values)
        stat, fstat = Path.lstat, os.fstat
        stack.enter_context(patch.object(Path, 'lstat', lambda p: root_info(stat(p))))
        stack.enter_context(patch.object(os, 'fstat', lambda fd: root_info(fstat(fd))))
        self.cid = '1' * 64
        self.image = 'sha256:' + '2' * 64
        self.domain = 'epicnova.net'
        self.marker = {'images': {'stalwart': self.image},
                       'sources': {'auth-api': {'domain': 'auth.api.epicnova.net'}}}
        self.metadata = ['/cn-owner-stalwart', self.cid, self.image, 'running', '2000:2000',
                         'false', '172.30.240.14', 'a' * 32]
        self.rows = {
            mail.DOMAIN: [{'id': 'd', 'name': self.domain, 'enable': True},
                          {'id': 'p', 'name': 'partner.example', 'enable': True}],
            mail.ACCOUNT: [
                account('a', 'admin', roles={'@type': 'Admin'}),
                account('b', 'owner', roles={'@type': 'Admin'}),
                account('c', 'support'),
                account('m', 'manager', roles={'@type': 'Custom'}),
                account('g', 'grouped', memberGroupIds={'ops': True}),
                account('k', 'external', externalId='external'),
                account('l', 'outside', domainId='p'),
                account('n', 'blocked', permissions={'@type': 'Merge', 'disabledPermissions': {'authenticate': True}}),
                account('t', 'tenant', memberTenantId='client'),
                account('w', 'list', **{'@type': 'Group'}),
            ],
        }
        self.credentials = {'0': {'@type': 'Passkey'}, '3': {'@type': 'Password', 'secret': '***', 'otpUrl': '***'}}
        self.writes = []
        self.failure = None
        self.calls = []
        stack.enter_context(patch.object(subprocess, 'run', side_effect=self.docker))

    @staticmethod
    def put(path, text):
        path.write_text(text)
        path.chmod(0o600)

    def docker(self, argv, *, input, timeout, env, stdout, stderr):
        self.assertEqual(argv[0], '/usr/bin/docker')
        self.assertNotIn(self.secret, str(argv))
        self.assertNotIn(self.auth, str(argv))
        self.assertEqual(env, {'PATH': '/usr/bin:/bin'})
        self.assertEqual((stdout, stderr), (subprocess.PIPE, subprocess.DEVNULL))
        self.assertTrue(0 < timeout <= 3.8)
        self.calls.append(argv)
        if argv[1] == 'inspect':
            self.assertEqual(argv[-1], 'cn-owner-stalwart')
            return SimpleNamespace(returncode=0, stdout=' '.join(self.metadata).encode())
        self.assertEqual(argv[1:7], ['exec', '-i', '--user', '2000:2000', self.cid, '/usr/bin/curl'])
        self.assertEqual(argv[-1], 'http://127.0.0.1:8080/jmap/')
        header, post = input.decode().splitlines()
        self.assertEqual(header, 'header = "Authorization: Basic ' + self.auth + '"')
        body = json.loads(json.loads(post.removeprefix('data = ')))
        self.assertEqual(body['using'], ['urn:ietf:params:jmap:core', 'urn:stalwart:jmap'])
        replies = []
        for method, fields, tag in body['methodCalls']:
            kind, action = method.split('/')
            rows = self.rows[kind]
            if action == 'query':
                self.assertIs(fields['calculateTotal'], True)
                reply = {'ids': [r['id'] for r in rows], 'total': len(rows) + int(self.failure == 'truncated')}
            elif action == 'get':
                self.assertLessEqual(len(fields['ids']), 50)
                items = [dict(r) for r in rows if r['id'] in fields['ids']]
                if 'credentials' in fields['properties']:
                    self.assertEqual(fields['ids'], ['c'])
                    items[0]['credentials'] = self.credentials
                    if self.failure == 'promotion':
                        items[0]['roles'] = {'@type': 'Admin'}
                reply = {'list': items}
            else:
                self.assertEqual(action, 'set')
                self.writes.append((kind, fields))
                if self.failure == 'reject':
                    reply = {'notUpdated': {'c': {'description': self.secret}}}
                elif 'create' in fields:
                    reply = {'created': {'entry': {'id': 'new'}}}
                else:
                    reply = {'updated': {uid: None for uid in fields['update']}}
            replies.append([method, reply, tag if self.failure != 'tag' else 'mismatch'])
        return SimpleNamespace(returncode=0, stdout=json.dumps({'methodResponses': replies}).encode())

    def apply(self, action, fields, domain=None, revision=None, until=None):
        target = domain or self.domain
        if not revision:
            revision = mail.inventory(self.marker)[target]['revision']
        return mail.apply(self.marker, target, revision, action, fields, until or time.time() + 20)

    def test_inventory_contains_only_approved_ordinary_accounts(self):
        view = mail.inventory(self.marker)
        self.assertEqual(list(view), [self.domain])
        row = view[self.domain]
        self.assertEqual(set(row), {'present', 'users', 'revision'})
        self.assertEqual(row['users'], ['support'])
        self.assertTrue(row['present'])
        self.assertRegex(row['revision'], '^[a-f0-9]{64}$')
        self.assertNotIn(self.secret, json.dumps(view))
        self.rows[mail.ACCOUNT].reverse()
        self.assertEqual(mail.inventory(self.marker), view)
        self.marker['sources']['auth-api']['domain'] = 'auth.test'
        self.assertEqual(mail.inventory(self.marker), {})
        self.marker['mail_domains'] = ['mail.example']
        self.assertEqual(set(mail.inventory(self.marker)), {'mail.example'})

    def test_fresh_install_records_only_first_party_domains(self):
        req = dict(self.marker, owner_email_hash=None, dashboard_zones={
            'first.example': {'network': 'first'}, 'second.example': {'network': 'second'},
            'private.example': {'network': 'internal'}, 'third.example': {'network': 'third'},
        })
        gateway = self.root/'secrets/gateway'
        gateway.mkdir(parents=True)
        for file in ('client.pem', 'ca.pem'):
            (gateway/file).touch()
        with patch.object(owner_receiver, 'ROOT', self.root), patch.object(owner_receiver, 'run'):
            marker = owner_receiver.dashboard(req, '192.0.2.1')
        self.assertEqual(marker['mail_domains'], ['first.example'])

    def test_manual_domain_creation_and_strict_supplement(self):
        self.put(self.extra, '["mail.example"]')
        result = self.apply('mail.domain-create', {}, 'mail.example')
        self.assertEqual(result, {'message': 'Created mail domain.'})
        self.assertEqual(self.writes, [(mail.DOMAIN, {'create': {'entry': {
            'name': 'mail.example', 'dnsManagement': {'@type': 'Manual'},
            'certificateManagement': {'@type': 'Manual'}, 'dkimManagement': {'@type': 'Manual'},
        }}})])
        for body in ['["x.test","x.test"]', '["*.test"]', '["Mixed.Test"]', '["bad"]', '{}']:
            self.put(self.extra, body)
            with self.assertRaises(ValueError):
                mail.inventory(self.marker)
        self.put(self.extra, '[]')
        self.extra.chmod(0o644)
        with self.assertRaises(ValueError):
            mail.inventory(self.marker)

    def test_new_mailbox_uses_only_generated_user_password(self):
        result = self.apply('mail.user-create', {'name': 'new_box.2'})
        self.assertRegex(result['credential'], '^[a-zA-Z0-9_-]{43}$')
        self.assertEqual(result['message'], 'Created mailbox.')
        self.assertNotIn(result['credential'], str(self.calls))
        self.assertEqual(self.writes, [(mail.ACCOUNT, {'create': {'entry': {
            '@type': 'User', 'roles': {'@type': 'User'}, 'domainId': 'd', 'name': 'new_box.2',
            'credentials': {'0': {'@type': 'Password', 'secret': result['credential']}},
        }}})])

    def test_password_change_preserves_second_factors_and_other_credentials(self):
        result = self.apply('mail.user-password', {'user': 'support'})
        self.assertEqual(self.writes, [(mail.ACCOUNT, {'update': {
            'c': {'credentials/3/secret': result['credential']},
        }})])
        self.assertEqual(result['message'], 'Changed mailbox password.')
        self.assertNotIn(result['credential'], str(self.calls))
        self.credentials['4'] = {'@type': 'Password'}
        with self.assertRaises(ValueError):
            self.apply('mail.user-password', {'user': 'support'})
        self.assertEqual(len(self.writes), 1)

    def test_expired_unknown_reserved_and_malformed_edits_never_write(self):
        revision = mail.inventory(self.marker)[self.domain]['revision']
        for who in ('admin', 'owner', 'manager', 'outside', 'external', 'blocked', 'tenant', 'grouped', 'list'):
            with self.assertRaises(ValueError):
                self.apply('mail.user-password', {'user': who})
        for invalid in ('admin', 'user@other.test', 'a..b', 'a.', '.a', 'UPPER', 'a' * 65, '', 'support'):
            with self.assertRaises(ValueError):
                self.apply('mail.user-create', {'name': invalid})
        for kwargs in [dict(domain='partner.example'), dict(until=time.time()-1), dict(until=time.time()+180)]:
            with self.assertRaises(ValueError):
                self.apply('mail.user-create', {'name': 'new'}, revision=revision, **kwargs)
        for action, fields in [('mail.user-create', {'name': 'new', 'password': 'raw'}),
                               ('mail.domain-create', {}), ('mail.user-delete', {'user': 'support'})]:
            with self.assertRaises(ValueError):
                self.apply(action, fields, revision=revision)
        self.assertEqual(self.writes, [])

    def test_stale_actions_and_concurrent_promotion_are_rejected(self):
        revision = mail.inventory(self.marker)[self.domain]['revision']
        self.rows[mail.ACCOUNT].append(account('second', 'new'))
        with self.assertRaises(ValueError):
            self.apply('mail.user-password', {'user': 'support'}, revision=revision)
        self.failure = 'promotion'
        with self.assertRaises(ValueError):
            self.apply('mail.user-password', {'user': 'support'})
        self.assertEqual(self.writes, [])

    def test_private_files_container_identity_and_reply_shape(self):
        for index, value in [(0, '/other'), (2, 'sha256:' + '4' * 64), (3, 'stopped'), (4, '0:0'),
                             (5, 'true'), (6, '127.0.0.1')]:
            previous = self.metadata[index]
            self.metadata[index] = value
            with self.assertRaises(ValueError):
                mail.inventory(self.marker)
            self.metadata[index] = previous
        for failure in ('tag', 'truncated'):
            self.failure = failure
            with self.assertRaises(ValueError):
                mail.inventory(self.marker)
        self.failure = None
        self.admin.chmod(0o640)
        with self.assertRaises(ValueError):
            mail.inventory(self.marker)
        self.admin.unlink()
        self.admin.symlink_to(self.folder/'ready')
        with self.assertRaises(ValueError):
            mail.inventory(self.marker)
        self.assertEqual(self.writes, [])

    def test_rejection_and_timeouts_do_not_leak_or_retry(self):
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            self.failure = 'reject'
            with self.assertRaises(ValueError) as err:
                self.apply('mail.user-password', {'user': 'support'})
            self.assertEqual(len(self.writes), 1)
            self.assertNotIn(self.secret, str(err.exception))
            self.assertNotIn(self.writes[0][1]['update']['c']['credentials/3/secret'], str(err.exception))
            with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('docker', 1, output=self.secret)):
                with self.assertRaisesRegex(ValueError, 'inventory unavailable'):
                    mail.inventory(self.marker)
        self.assertEqual(captured.getvalue(), '')

    def test_batched_get_and_empty_approved_list(self):
        self.rows[mail.ACCOUNT].extend(account('u' + str(i), 'test' + str(i)) for i in range(110))
        self.assertEqual(len(mail.inventory(self.marker)[self.domain]['users']), 111)
        self.assertEqual(len(self.calls), 3)
        self.marker['mail_domains'] = []
        self.assertEqual(mail.inventory(self.marker), {})
        self.assertEqual(len(self.calls), 3)
