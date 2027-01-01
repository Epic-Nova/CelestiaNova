"""Offline VPN policy, device lifecycle, pinned setup and Dashboard boundary."""
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import enable_vpn as installer
import owner_vpn as service

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOME/'deploy/celestia'))
import dashboard
import dashboard_keys
from server_registry import write_json

ALICE = '10000000-0000-0000-0000-000000000001'
BOB = '20000000-0000-0000-0000-000000000002'
JTI = '30000000-0000-0000-0000-000000000003'
SERVER = base64.b64encode(b'a'*32).decode()


class Devices(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.policy = self.root/'policy.json'
        self.accounts([ALICE, BOB])
        self.peers = self.root/'peers.json'
        service.write(self.peers, {})
        self.active = {}
        self.used = set()
        self.real = shutil.which('wg')
        self.patches = [
            patch.multiple(service, ROOT=self.root, POLICY=self.policy, wg=self.wg, authorize=self.auth),
            patch.object(dashboard_keys, '_vpn_request', side_effect=lambda account, **f: service.handle(dict(account=account, **f)))
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def accounts(self, ids):
        service.write(self.policy, dict(public=SERVER, endpoint='192.0.2.1', accounts=ids))

    def auth(self, req):
        service.allowed(req['jti'] == JTI)
        if 'target' in req:
            service.allowed(req['target'] in ('bob@example.test', BOB))
        if 'otp' in req:
            service.allowed(req['otp'] != '000000' and req['otp'] not in self.used)
            self.used.add(req['otp'])
        if 'target' in req:
            return dict(id=BOB, email='bob@example.test', name='Bob')

    def wg(self, *args, data=''):
        if args[0] in ('genkey', 'pubkey'):
            if self.real:
                return subprocess.check_output([self.real, *args], input=data, text=True).strip()
            raw = os.urandom(32) if args[0] == 'genkey' else hashlib.sha256(data.encode()).digest()
            return base64.b64encode(raw).decode()
        self.assertEqual(args[1], 'wg-cn-vpn')
        if args[0] == 'show':
            return {'public-key': SERVER, 'listen-port': '51821',
                    'allowed-ips': '\n'.join(k+'\t'+a for k, a in self.active.items())}[args[2]]
        self.assertEqual(args[0], 'set')
        args = list(args[2:])
        while args:
            self.assertEqual(args.pop(0), 'peer')
            public, operation = args.pop(0), args.pop(0)
            if operation == 'remove':
                self.active.pop(public)
            else:
                self.assertEqual(operation, 'allowed-ips')
                self.active[public] = args.pop(0)
        return ''

    def create(self, who=ALICE, name='My_iPad', otp='123456'):
        return dashboard_keys.vpn_create(who, JTI, dict(device=name, otp=otp))

    def test_pending_team_pickup_once(self):
        import team_vpn_worker as team
        self.accounts([ALICE])
        dashboard_keys.vpn_reserve(ALICE, JTI, dict(device='Phone', target=BOB, otp='123456'))
        self.assertFalse(self.active)
        with patch.multiple(team, OWNER_UID=os.getuid(), PEERS=self.peers, POLICY=self.policy):
            self.assertEqual(team.profiles(ALICE), [])
            row, = team.profiles(BOB)
            public = self.wg('pubkey', data=self.wg('genkey')+'\n')
            request = dict(command='vpn.pickup', subject=BOB, public=public,
                           ticket='t'*64, reservation=row['reservation'])
            with patch.object(service, 'authorize') as verify:
                with self.assertRaises(PermissionError):
                    service.handle(dict(request, subject=ALICE), pickup=True)
                self.assertEqual(service.handle(request, pickup=True)['address'], row['address'])
                verify.assert_called_once_with(dict(command='vpn.pickup', account=ALICE, subject=BOB, ticket='t'*64))
                with self.assertRaises(PermissionError):
                    service.handle(request, pickup=True)
            self.assertEqual(self.active, {public: row['address']})
            self.assertNotIn('reservation', team.profiles(BOB)[0])

    def test_self_collection(self):
        dashboard_keys.vpn_reserve(ALICE, JTI, dict(device='Phone', otp='123456'))
        rid = dashboard_keys.vpn_view(ALICE)[1]['id']
        _, conf = dashboard_keys.vpn_collect(ALICE, JTI, rid, dict(otp='234567'))
        self.assertIn(b'DNS = 10.77.240.1', conf)
        self.assertEqual(len(self.active), 1)

    def test_device_download_binding_reboot_and_revocation(self):
        name, file = self.create()
        self.assertRegex(name, r'^vpn-[0-9a-f]{11}\.conf$')
        text = file.decode()
        private = re.search('PrivateKey = (.*)', text)[1]
        self.assertIn('Address = 10.77.241.2/32', text)
        self.assertIn('Endpoint = 192.0.2.1:51821', text)
        self.assertIn('AllowedIPs = 10.77.240.1/32', text)
        self.assertNotIn('10.77.240.2', text)
        self.assertNotIn('PostUp', text)
        public = self.wg('pubkey', data=private+'\n')
        self.assertEqual(self.active, {public:'10.77.241.2/32'})
        self.assertEqual(self.peers.stat().st_mode & 0o777, 0o600)
        for path in self.root.iterdir():
            self.assertNotIn(private, path.read_text())
            self.assertNotIn('123456', path.read_text())
        rows = dashboard_keys.vpn_view(ALICE)
        self.assertEqual([r['actions'][0]['id'] for r in rows], ['vpn.create','vpn.revoke'])
        self.assertNotIn(private, json.dumps(rows))
        self.assertNotIn(public, json.dumps(rows))
        self.assertEqual(len(dashboard_keys.vpn_view(BOB)), 1)
        self.assertNotEqual(self.create(BOB, otp='234567')[1], file)
        rid = rows[1]['id']
        with self.assertRaises(PermissionError):
            dashboard_keys.vpn_revoke(BOB, JTI, rid)
        self.active.clear()
        service.handle(None, sync=True)
        self.assertEqual(set(self.active.values()), {'10.77.241.2/32', '10.77.241.3/32'})
        dashboard_keys.vpn_revoke(ALICE, JTI, rid)
        self.assertEqual(list(self.active.values()), ['10.77.241.3/32'])
        self.create(otp='345678')
        with self.assertRaises(PermissionError):
            dashboard_keys.vpn_revoke(ALICE, JTI, rid)
        self.accounts([BOB])
        service.handle(None, sync=True)
        self.assertEqual(list(self.active.values()), ['10.77.241.3/32'])

    def test_worker_rejects_non_primary_and_expired_messages(self):
        for uid, delay in [(10001, -1), (10002, 10)]:
            conn = Mock()
            conn.getsockopt.return_value = struct.pack('iII', 1, uid, uid)
            conn.recv.return_value = json.dumps(dict(account=ALICE, before=time.monotonic()+delay)).encode()
            with self.assertRaises(PermissionError):
                service.respond(conn)
            conn.send.assert_not_called()
        conn = Mock()
        conn.getsockopt.return_value = struct.pack('iII', 1, 10001, 10001)
        conn.recv.return_value = json.dumps(dict(account=ALICE, before=time.monotonic()+10)).encode()
        service.respond(conn)
        self.assertEqual(json.loads(conn.send.call_args.args[0]), dict(devices=[], available=True, assignment=True, reservation=True))

    def test_issue_to_account_without_grant_and_preserve_legacy_device(self):
        self.accounts([ALICE])
        self.create()
        original = json.loads(self.peers.read_bytes())
        self.assertNotIn('target', next(iter(original.values())))
        inputs = dict(device='My_iPad', target='bob@example.test', otp='234567')
        with patch.object(service, 'authorize', wraps=self.auth) as verify:
            filename, profile = dashboard_keys.vpn_create(ALICE, JTI, inputs)
            verify.assert_called_once_with(dict(account=ALICE, command='vpn.create', jti=JTI, **inputs))
        self.assertNotIn(b'bob', profile)
        self.assertNotIn('234567', self.peers.read_text())
        self.assertEqual(json.loads(self.policy.read_text())['accounts'], [ALICE])
        self.active.clear()
        service.handle(None, sync=True)
        self.assertEqual(len(self.active), 2)
        rows = dashboard_keys.vpn_view(ALICE)
        self.assertEqual([f['id'] for f in rows[0]['actions'][0]['fields']], ['device', 'target', 'otp'])
        self.assertEqual(filename, 'vpn-'+rows[2]['id'].split(':')[-1][:11]+'.conf')
        values = {a['label']:a['value'] for a in rows[2]['attributes']}
        self.assertEqual([values[k] for k in ('Account', 'Email', 'Account ID')], ['Bob', 'bob@example.test', BOB])
        with self.assertRaises(PermissionError):
            dashboard_keys.vpn_view(BOB)
        self.accounts([ALICE, BOB])
        self.assertEqual(len(dashboard_keys.vpn_view(BOB)), 1)
        with self.assertRaises(PermissionError):
            dashboard_keys.vpn_revoke(BOB, JTI, rows[2]['id'])
        with self.assertRaises(PermissionError):
            dashboard_keys.vpn_create(ALICE, JTI, dict(inputs, target=BOB, otp='345678'))
        dashboard_keys.vpn_revoke(ALICE, JTI, rows[2]['id'])
        self.assertEqual(json.loads(self.peers.read_text()), original)
        dashboard_keys.vpn_create(ALICE, JTI, dict(inputs, target=BOB, otp='456789'))
        self.accounts([BOB])
        service.handle(None, sync=True)
        self.assertFalse(self.active)

    def test_invalid_assignment_or_legacy_verifier_cannot_fall_back_to_self(self):
        inputs = dict(device='Desk', target=BOB, otp='234567')
        for target in ('not-activated@example.test', 'unknown', ' ', 'a\nb', 'x'*255, {'account':BOB}):
            with self.assertRaises(PermissionError):
                dashboard_keys.vpn_create(ALICE, JTI, dict(inputs, target=target))
        with patch.object(service, 'authorize', return_value=None), self.assertRaises(PermissionError):
            dashboard_keys.vpn_create(ALICE, JTI, inputs)
        self.assertFalse(self.active)
        with patch.object(dashboard_keys, '_vpn_request', return_value=dict(available=True, devices=[])):
            fields = dashboard_keys.vpn_view(ALICE)[0]['actions'][0]['fields']
            self.assertEqual([f['id'] for f in fields], ['device', 'otp'])

    def test_diagnostic_never_changes_the_ledger_or_interface(self):
        self.create()
        probe = dict(command='vpn.status', account=ALICE)
        with patch.object(service, 'write', side_effect=AssertionError):
            self.assertEqual(service.handle(probe), dict(assignment=True))
            self.active.clear()
            with self.assertRaises(ValueError):
                service.handle(probe)
        self.assertFalse(self.active)
        self.assertEqual(len(json.loads(self.peers.read_text())), 1)

    def test_bad_code_throttle_unlisted_duplicate_and_replay(self):
        for bad in ['bad/name', 'a\nPostUp=echo', 'x'*33, '', '../x']:
            with self.assertRaises(PermissionError):
                self.create(name=bad)
        with self.assertRaises(PermissionError):
            self.create(who=JTI)
        with self.assertRaises(PermissionError):
            service.handle(dict(account=ALICE, command='vpn.create', device='A', otp='123456', jti=JTI, role='admin'))
        self.create()
        with self.assertRaises(PermissionError):
            self.create(name='my_ipad', otp='654321')
        with self.assertRaises(PermissionError):
            self.create(name='A')
        for _ in range(3):
            with self.assertRaises(PermissionError):
                self.create(name='A', otp='000000')
        with self.assertRaises(PermissionError):
            self.create(name='A', otp='444444')
        self.assertEqual(len(self.active), 1)
        self.assertEqual(self.used, {'123456'})

    def test_partial_apply_is_rolled_back(self):
        apply = service.reconcile

        def fail(peers):
            apply(peers)
            if peers:
                raise ValueError
        with patch.object(service, 'reconcile', side_effect=fail), self.assertRaises(ValueError):
            self.create()
        self.assertFalse(self.active)
        self.assertEqual(json.loads(self.peers.read_bytes()), {})

    def test_dashboard_current_acl_confirmation_no_secret_audit(self):
        config = self.root/'dashboard.json'
        grant = dict(networks=['internal'], keys=False, menus=['vpn'])
        backend = dashboard.Dashboard(config)
        controller = Mock()
        controller.registry.lock = threading.RLock()
        controller.registry.snapshot.return_value = dict(environment='test', deployment='lab', term=1,
                                                         revision=2, instances=[])
        controller.traffic.return_value = dict(targets=[])

        def call(op='view', **kw):
            write_json(config, dict(schema_version=1, networks=dict(internal=dict(label='Internal', party='internal')),
                                    operators={ALICE: grant}))
            msg = dict(action='dashboard', op=op, **kw)
            dashboard.validate(msg)
            return backend.execute(controller, {}, ALICE, JTI, time.time()+30, msg)
        cmd = dict(id='key:vpn:new', command='vpn.create', inputs=dict(device='Pad', otp='123456'))
        # Stock disabled view from the owner screenshot. A missing worker,
        # denied host policy and a failed worker need different remedies.
        def section():
            return next(s for s in call()['sections'] if s['id']=='vpn')
        self.assertIn('no VPN provisioning grant', section()['empty'])
        grant.update(packages=True, vpn=False)
        with patch.object(Path, 'is_socket', return_value=False):
            self.assertEqual(section()['state'], 'unavailable')
            self.assertIn('VPN setup required', section()['empty'])
            self.assertEqual(call()['resources'], [])
        with self.assertRaises(dashboard.Conflict):
            call('download', **cmd)
        grant['vpn'] = True
        with patch.object(dashboard_keys, 'vpn_view', side_effect=PermissionError):
            self.assertIn('host policy', section()['empty'])
        with patch.object(dashboard_keys, 'vpn_view', side_effect=ConnectionRefusedError):
            self.assertIn('worker is unavailable', section()['empty'])
        self.assertEqual(section()['state'], 'ready')
        with self.assertRaises(PermissionError):
            call('prepare', **cmd)
        with self.assertRaises(dashboard.BadInput):
            call('download', **dict(cmd, inputs=dict(cmd['inputs'], account=BOB)))
        with patch('sys.stderr', new_callable=io.StringIO) as logs:
            reply = call('download', **cmd)
            self.assertNotIn('123456', logs.getvalue())
            self.assertNotIn(reply['data'], logs.getvalue())
        rows = call()['resources']
        self.assertEqual(rows[1]['name'], 'Pad')
        args = dict(id=rows[1]['id'], command='vpn.revoke', inputs={})
        with self.assertRaises(PermissionError):
            call('download', **args)
        ticket = call('prepare', **args)['ticket']
        grant['vpn'] = False
        with self.assertRaises(dashboard.Conflict):
            call('confirm', ticket=ticket)
        self.assertEqual(len(self.active), 1)
        grant['vpn'] = True
        call('confirm', ticket=call('prepare', **args)['ticket'])
        self.assertFalse(self.active)
        with patch('sys.stderr', new_callable=io.StringIO) as logs:
            inputs = dict(cmd['inputs'], target='bob@example.test', otp='234567')
            call('download', **dict(cmd, inputs=inputs))
            args['id'] = call()['resources'][1]['id']
            review = call('prepare', **args)
            for label in ('Bob', 'bob@example.test', BOB):
                self.assertIn(label, review['preview'])
            call('confirm', ticket=review['ticket'])
            for part in ('Bob', 'bob@example.test', BOB, '234567'):
                self.assertNotIn(part, logs.getvalue())
        self.assertFalse(self.active)

        cmd = dict(id='key:vpn:new', command='vpn.reserve', inputs=dict(device='Phone', target='', otp='345678'))
        review = call('prepare', **cmd)
        self.assertNotIn('345678', review['preview'])
        call('confirm', ticket=review['ticket'])
        self.assertFalse(self.active)
        rid = call()['resources'][1]['id']
        call('download', id=rid, command='vpn.collect', inputs=dict(otp='456789'))
        self.assertEqual(len(self.active), 1)


class Setup(unittest.TestCase):
    def owner_tree(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stat = Path.stat
        def metadata(path, *args, **kwargs):
            info = list(stat(path, *args, **kwargs))
            if path.is_relative_to(root):
                info[4] = 10001 if path.name == 'dashboard-workers.json' else 0
            return os.stat_result(info)
        stack.enter_context(patch.object(Path, 'stat', metadata))
        stack.enter_context(patch.object(installer.signal, 'signal'))
        self.addCleanup(os.umask, os.umask(0o077))
        return root, stack

    def test_stock_missing_worker_check_and_new_install(self):
        root, stack = self.owner_tree()
        app, data, system, secrets = (root/name for name in ('vpn', 'data', 'units', 'secrets'))
        system.mkdir()
        secrets.mkdir()
        stack.enter_context(patch.multiple(installer, ROOT=root, APP=app, DATA=data, SYSTEM=system,
                                           CONF=root/'wg.conf', AUTH=app/'owner_vpn_auth.php', SECRETS=secrets))
        brief = dict(initial_account=ALICE, images={'celestia':'image', 'auth-api':'image'},
                     sources={'network-portal':{'domain':'dashboard.test'}})
        (root/'installed.json').write_text(json.dumps(brief))
        (secrets/'dashboard-owner.json').write_text(json.dumps(dict(account=ALICE)))
        block = ('server {\nlisten 10.77.240.1:443 ssl;\nserver_name dashboard.test;\nssl_protocols TLSv1.3;\n'
                 'allow 10.77.240.2;\ndeny all;\nlocation = / { return 302 /network/control/; }\n'
                 'location / { proxy_pass http://172.30.242.10:8080; }\n}\n')
        (root/'nginx.conf').write_text(block)
        helper = f"""from pathlib import Path
HELPER, RULES, STATE = (Path({str(root)!r})/name for name in ('helper', 'rules', 'state'))
def verify_control_plane(state): pass
def firewall(cfg, locked): return 'updated'
def verified_rules(): return 'checked'
def put(path, data, mode): path.write_text(data)
"""
        (root/'helper').write_text(helper)
        (root/'rules').write_text('baseline')
        (root/'state').write_text(json.dumps(dict(phase='locked', config={'address':'1.1.1.1', 'port':51820})))
        def run(*cmd, **kwargs):
            if cmd[:2] == ('docker', 'inspect'):
                return 'image'
            if 'id' in cmd:
                return '10001'
            if 'python3' in cmd:
                return 'True'
            if cmd[:1] == ('wg',):
                return SERVER
            return 'OK'
        operations = stack.enter_context(patch.object(installer, 'run', side_effect=run))
        stack.enter_context(patch.object(installer, 'put', lambda p, text, *a, **kw: p.write_text(text)))
        stack.enter_context(patch.object(installer, 'preflight'))
        stack.enter_context(patch.object(installer, 'restart'))
        probe = stack.enter_context(patch.object(installer, 'probe'))
        with self.assertRaisesRegex(RuntimeError, 'worker is not installed'):
            installer.install(helper, 'worker', 'auth', True)
        self.assertTrue(all(call.args[0]=='docker' for call in operations.call_args_list))
        self.assertFalse(app.exists())
        self.assertEqual((root/'nginx.conf').read_text(), block)
        installer.install(helper, 'worker', 'auth')
        self.assertTrue(json.loads((secrets/'dashboard-workers.json').read_text())['vpn'])
        self.assertEqual(json.loads((app/'policy.json').read_text())['accounts'], [ALICE])
        self.assertEqual((data/'peers.json').read_text(), '{}')
        self.assertIn('allow 10.77.241.0/24;', (root/'nginx.conf').read_text())
        self.assertEqual(probe.call_count, 2)

    def test_payload_and_unchanged_default_bootstrap(self):
        code = installer.payload()
        compile(code, 'remote', 'exec')
        self.assertNotIn(b'--enroll', code)
        compile(installer.payload(True), 'diagnostic', 'exec')
        src = (HOME/'scripts/server-bootstrap/ubuntu22.sh').read_text().split("<<'PYTHON'\n",1)[1].split('\nPYTHON\n')[0]
        ns = dict(__name__='fixture')
        exec(src, ns)
        cfg = dict(wan='eth0',address='192.0.2.1',port=51820)
        normal = ns['firewall'](cfg, True)
        enabled = ns['firewall'](dict(cfg, dashboard_vpn=True), True)
        mobile = ns['firewall'](dict(cfg, dashboard_vpn=True, dashboard_dns=True), True)
        for proto in ('tcp','udp'):
            rule = f'iifname "wg-cn-vpn" ip saddr 10.77.241.0/24 ip daddr 10.77.240.1 {proto} dport 53 accept'
            self.assertEqual(mobile.count(rule), 2)
            self.assertNotIn(rule, enabled)
        self.assertIn('--listen-address=10.77.240.1', installer.DNS_UNIT)
        self.assertNotIn('wg-cn-vpn', normal)
        self.assertEqual(enabled.count('iifname "wg-cn-vpn" ip saddr 10.77.241.0/24 ip daddr 10.77.240.1 tcp dport 443 accept'), 2)
        self.assertEqual(enabled.count('iifname "wg-cn-vpn" drop'), 3)
        self.assertIn('oifname "wg-cn-vpn" drop', enabled)
        self.assertEqual(enabled.count('udp dport 51821 accept'), 1)
        self.assertEqual(''.join(line for line in enabled.splitlines(True)
                                 if not any(x in line for x in ('wg-cn-vpn', '51821', '10.77.241.0'))), normal)
        self.assertIn('-/run/docker.sock', installer.UNITS['celestia-vpn.service'])

    def test_existing_upgrade_refuses_custom_files_and_rolls_back_without_resetting_peers(self):
        root, stack = self.owner_tree()
        app, data, system = (root/name for name in ('vpn', 'data', 'units'))
        for folder in (app, data, system):
            folder.mkdir(mode=0o700)
        worker, auth = app/'owner_vpn.py', app/'owner_vpn_auth.php'
        old = {}
        for path in (worker, auth):
            path.write_text('old ' + path.name)
            old[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        for name, body in installer.UNITS.items():
            (system/name).write_text(body)
        state = data/'peers.json'
        state.write_text('original')
        stack.enter_context(patch.multiple(installer, APP=app, AUTH=auth, SYSTEM=system, DATA=data, OLD_WORKERS=old))
        stack.enter_context(patch.object(installer, 'put', lambda p, text, mode: p.write_text(text)))
        run = stack.enter_context(patch.object(installer, 'run'))
        probe = stack.enter_context(patch.object(installer, 'probe'))
        def upgrade(read_only=False):
            installer.existing(ALICE, 'new worker', 'new auth', read_only)
        with self.assertRaisesRegex(RuntimeError, 'needs an upgrade'):
            upgrade(True)
        run.assert_not_called()
        probe.side_effect = RuntimeError('failed post-upgrade check')
        with self.assertRaisesRegex(RuntimeError, 'post-upgrade'):
            upgrade()
        self.assertEqual(worker.read_text(), 'old owner_vpn.py')
        self.assertEqual(auth.read_text(), 'old owner_vpn_auth.php')
        probe.side_effect = None
        upgrade()
        self.assertEqual((worker.read_text(), auth.read_text()), ('new worker', 'new auth'))
        self.assertTrue(all(installer.WG not in call.args for call in run.call_args_list))
        run.reset_mock()
        upgrade(True)
        auth.write_text('custom')
        with self.assertRaisesRegex(RuntimeError, 'Unrecognized'):
            upgrade()
        run.assert_not_called()
        self.assertEqual(state.read_text(), 'original')

    def test_probe_distinguishes_denied_grants_and_worker_failure(self):
        with patch.object(installer.socket, 'socket') as sock, patch.object(installer, 'run') as run, \
                patch.object(installer, 'SECRETS') as secrets:
            listener = secrets/'vpn.sock'
            listener.resolve.return_value = listener
            listener.stat.return_value = Mock(st_uid=0, st_gid=10001, st_mode=0o660)
            reply = sock.return_value.__enter__.return_value.makefile.return_value.__enter__.return_value
            reply.read.return_value = b'DENIED'
            with self.assertRaisesRegex(RuntimeError, 'network administrator role'):
                installer.probe(ALICE)
            reply.read.return_value = b'OK'
            run.return_value = 'denied'
            with self.assertRaisesRegex(RuntimeError, 'host policy'):
                installer.probe(ALICE)
            run.return_value = 'ready'
            installer.probe(ALICE)
            self.assertIn("command='vpn.status'", run.call_args.args[-1])
            listener.stat.return_value.st_gid = 0
            with self.assertRaisesRegex(RuntimeError, 'root:10001'):
                installer.probe(ALICE)
            run.side_effect = RuntimeError
            with self.assertRaisesRegex(RuntimeError, 'worker unavailable'):
                installer.probe(ALICE)

    def test_approval_socket_and_qr_bounds(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            # Linux abstract namespace avoids leftover credential endpoints.
            name = b'\0vpn-test-' + os.urandom(8)
            server.bind(name)
            server.listen()
            incoming = []
            def accept():
                for reply in [b'NO', b'OK']:
                    conn, _ = server.accept()
                    with conn:
                        incoming.append(json.loads(conn.recv(2049)))
                        conn.sendall(reply)
            thread = threading.Thread(target=accept, daemon=True)
            thread.start()
            with patch.object(service, 'AUTH', name):
                with self.assertRaises(PermissionError):
                    service.authorize({'otp':'000000'})
                service.authorize({'otp':'123456'})
            thread.join(2)
            self.assertEqual(incoming, [{'otp':'000000'}, {'otp':'123456'}])
        with self.assertRaises(RuntimeError):
            list(installer.qr_lines(dict(size=21, modules='1'*440+'!')))
        lines = list(installer.qr_lines(dict(size=21, modules='1'*441)))
        self.assertEqual(lines[0], ' '*29)
        self.assertEqual(lines[2], ' '*4+'█'*21+' '*4)

    def test_only_dashboard_proxy_changes(self):
        block = ('server {\nlisten 10.77.240.1:443 ssl;\nserver_name dashboard.test;\nssl_protocols TLSv1.3;\n'
                 'allow 10.77.240.2;\ndeny all;\nlocation = / { return 302 /network/control/; }\n'
                 'location / { proxy_pass http://172.30.242.10:8080; }\n}\n')
        mail = block.replace('dashboard.test', 'mail.test').replace('242.10', '240.14')
        result = installer.proxy(mail+block, 'dashboard.test')
        self.assertTrue(result.startswith(mail))
        self.assertEqual(result.count('allow 10.77.241.0/24;'), 1)
        for unsupported in (mail, block+block, block.replace('deny all;', ''), block.replace('242.10', '240.14')):
            with self.assertRaises(RuntimeError):
                installer.proxy(unsupported, 'dashboard.test')


@unittest.skipUnless(os.environ.get('AUTH_TEST_ROOT'), 'Set AUTH_TEST_ROOT to an Auth-API checkout with Composer dependencies')
class AuthLookup(unittest.TestCase):
    def test_real_nova_id_lookup_on_isolated_sqlite(self):
        # Exercise the actual Auth models and email canonicalizer without a
        # provider, external database, OAuth client or portal grant.
        source = (HOME/'scripts/owner_vpn_auth.php').read_text().removeprefix('<?php').split("if (PHP_SAPI")[0]
        fixture = r"""
require 'vendor/autoload.php';
$app = require 'bootstrap/app.php';
$app->make(Kernel::class)->bootstrap();
foreach (['AuthConnection', 'RestrictionsConnection'] as $name) {
    config(['database.connections.'.$name => ['driver' => 'sqlite', 'database' => ':memory:']]);
    DB::purge($name);
}
$db = DB::connection('AuthConnection');
$ban = DB::connection('RestrictionsConnection');
$db->statement('CREATE TABLE Accounts (AccountIdentifier, ClosedAt, DeletedAt)');
$db->statement('CREATE TABLE Authenticatable (AuthenticatableIdentifier, AuthenticatableType, DeletedAt)');
$db->statement('CREATE TABLE EmailIdentities (AuthenticatableIdentifier, OriginalEmailAddress, CanonicalIdentityKey, bIsPrimary, VerifiedAt)');
$db->statement('CREATE TABLE Profiles (ProfileIdentifier, AccountIdentifier, ProfileStatus, ProfileName, ProfileNickname, DeletedAt)');
$ban->statement('CREATE TABLE BannedAuthenticatable (BanIdentifier, BannedAuthenticatable, BanStatus, BanType, BannedAt, BanExpires)');
$ban->statement('CREATE TABLE BannedAuthenticatableBannedIn (BanIdentifier)');
$id = '20000000-0000-0000-0000-000000000002';
$email = 'bob@example.test';
$key = app(EmailAddressRegistry::class)->canonicalKey($email);
$db->insert("INSERT INTO Authenticatable VALUES (?, 'Account', null)", [$id]);
$db->insert("INSERT INTO EmailIdentities VALUES (?, ?, ?, 1, '2026-01-01')", [$id, $email, $key]);
function denied($target) {
    try { vpnRecipient($target); } catch (RuntimeException $error) { return; }
    throw new Exception('Invalid target accepted');
}
denied($email);
$db->insert("INSERT INTO Accounts VALUES (?, null, null)", [$id]);
if (vpnRecipient($id)['name'] !== '') throw new Exception('No-profile account');
$db->insert("INSERT INTO Profiles VALUES ('first', ?, 'Active', 'Bob', 'Bob B.', null)", [$id]);
$expected = ['id' => $id, 'email' => $email, 'name' => 'Bob B.'];
if (vpnRecipient('bob@EXAMPLE.test') !== $expected || vpnRecipient($id) !== $expected) throw new Exception('Binding');
denied('missing@example.test');
$db->update('UPDATE EmailIdentities SET bIsPrimary=0');
denied($email);
$db->update('UPDATE EmailIdentities SET bIsPrimary=1, VerifiedAt=null');
denied($id);
$db->update("UPDATE EmailIdentities SET VerifiedAt='2026-01-01'");
$db->update("UPDATE Accounts SET ClosedAt='2026-01-01'");
denied($id);
$db->update("UPDATE Accounts SET ClosedAt=null, DeletedAt='2026-01-01'");
denied($email);
$db->update("UPDATE Accounts SET DeletedAt=null");
$ban->insert("INSERT INTO BannedAuthenticatable VALUES (1, ?, 'Active', 'Global', '2026-01-01', null)", [$id]);
denied($id);
echo "verified";
"""
        environment = dict(os.environ, APP_ENV='testing', CACHE_STORE='array', SESSION_DRIVER='array', LOG_CHANNEL='null')
        result = subprocess.run([os.environ.get('PHP_BIN', 'php'), '-r', source + fixture],
                                cwd=os.environ['AUTH_TEST_ROOT'], env=environment, capture_output=True, timeout=20)
        self.assertEqual((result.returncode, result.stdout), (0, b'verified'), result.stderr[:800])


if __name__ == '__main__':
    unittest.main()
