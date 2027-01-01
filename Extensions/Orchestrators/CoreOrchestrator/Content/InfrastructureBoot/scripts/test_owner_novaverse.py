"""Offline owner website checks. No SSH, Docker or live database required."""
import contextlib
import copy
import io
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import cloudflare_tls
import owner
import owner_novaverse as site
import owner_receiver as receiver
import owner_sources
import upgrade_novaverse as upgrade
from upgrade_portal import settings


class Website(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.public = '192.0.2.1'
        self.release = site.pins()
        self.mask = os.umask(0o077)
        self.addCleanup(os.umask, self.mask)
        # Model root-owned files in a private fixture without elevated privileges.
        real_stat = Path.stat
        def file_info(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if path.is_relative_to(self.root):
                row = list(info)
                row[4] = 0
                return os.stat_result(row)
            return info
        stack.enter_context(patch.object(Path, 'stat', file_info))
        self.r = Mock(ROOT=self.root, put=receiver.put, networks=receiver.networks, proxy_config=receiver.proxy_config)
        self.r.host.return_value = self.public
        self.r.run.return_value = '403'
        self.portal_id = str(uuid.uuid4())
        self.portal_secret = secrets.token_urlsafe(32)
        self.site = self.root/'env/novaverse.env'
        self.auth = self.root/'env/auth-api.env'
        self.base = 'APP_KEY=' + secrets.token_urlsafe(32) + '\nMAIL_PORT=587\n'
        self.proxy = self.root/'nginx.conf'
        self.original = receiver.proxy_config({'sources': self.release}, self.public)
        self.database = 'DB_DATABASE=NovaverseApp\nDB_USERNAME=cn_novaverse\nDB_HOST=172.30.240.1\n'
        for path, data in (
            (self.site, self.base), (self.auth, 'APP_KEY=server\n'), (self.proxy, self.original),
            (self.root/'db/novaverse.env', self.database),
            (self.root/'secrets/auth-api/infra_portal_client_id', self.portal_id),
            (self.root/'secrets/auth-api/infra_portal_client_secret', self.portal_secret),
        ):
            receiver.put(path, data)
        (self.root/'.deployment.lock').touch()
        self.marker = self.root/'installed.json'
        self.image = 'sha256:' + '3'*64
        self.old = self.container('novaverse')
        self.auth_api = self.container('auth-api')
        self.document = {'sources': self.release, 'images': {site.ROLE: self.old['Image'], site.AUTH: self.auth_api['Image']}}
        receiver.put(self.marker, json.dumps(self.document))

    def container(self, name):
        mounts = [('trust/bundle.pem', '/etc/ssl/certs/ca-certificates.crt'),
                  ('trust/keyforge.crt', '/usr/local/share/ca-certificates/celestia-keyforge.crt'),
                  ('db/db-ca.crt', '/run/celestia/db-ca.crt')]
        return dict(Name='/cn-owner-' + name, Id='1'*64, Image='sha256:' + ('1' if name == 'novaverse' else '2')*64,
                    Mounts=[dict(Source=str(self.root/src), Destination=dst, RW=False) for src, dst in mounts],
                    State=dict(Running=True, Restarting=False),
                    Config=dict(User='www-data', Labels={'celestia.bootstrap': 'installed'},
                                Env=(self.base + self.database).splitlines()
                                + ['APP_URL=https://epicnova.net', 'APP_ENV=production', 'APP_DEBUG=false']),
                    HostConfig=dict(NetworkMode='cn-data', SecurityOpt=['no-new-privileges'], Privileged=False,
                                    PortBindings={}, CpuShares=512, RestartPolicy=dict(Name='always')),
                    NetworkSettings=dict(Networks={'cn-' + bridge: dict(IPAddress=ip)
                                                   for bridge, ip in receiver.networks(name)}))

    def test_explicit_owner_grant_preserves_teammates_and_is_idempotent(self):
        account = '6242864b-7ec3-43ae-ac34-63dd76d13fa2'
        colleague = '3b5f7c09-d2c3-478a-80f3-7d416e8e8720'
        marker = {'initial_account': account}
        self.assertEqual(upgrade.with_owner(marker, self.base), [account])
        env = self.base + site.SUBJECTS + '=' + colleague + '\n'
        self.assertEqual(upgrade.with_owner(marker, env), [colleague, account])
        self.assertEqual(upgrade.with_owner(marker, env.rstrip() + ',' + account), [colleague, account])
        with self.assertRaisesRegex(RuntimeError, 'installation owner'):
            upgrade.with_owner({}, self.base)
        with self.assertRaises((ValueError, RuntimeError)):
            upgrade.with_owner({'initial_account': 'not-an-account'}, self.base)
        compile(upgrade.program(self.release, True, None, include_owner=True), 'upgrade', 'exec')

    def test_paired_release_and_self_contained_payloads(self):
        req = dict(sources=copy.deepcopy(self.release), native_roles=True)
        deployed = site.initial(Path(receiver.__file__).read_bytes(), req)
        self.assertIs(req['novaverse_login'], True)
        compile(deployed, 'initial', 'exec')
        with patch.dict(sys.modules):
            exec(site.bundle(), {})
            kit = sys.modules['owner_novaverse']
            self.assertIn('AuthConnection', kit.SEED)
            self.assertIn('novaverse_login', kit.BOOTSTRAP)
        for key, value in (('repository', 'https://github.com/Fake/Website.git'), ('ref', 'f'*40),
                           ('domain', 'www.epicnova.net'), ('dockerfile', 'Dockerfile')):
            req = dict(sources=copy.deepcopy(self.release), native_roles=True)
            req['sources'][site.ROLE][key] = value
            self.assertEqual(site.initial(b'base', req), b'base')
            self.assertNotIn('novaverse_login', req)
        for mode in (False, True):
            compile(upgrade.program(self.release, mode, None), 'upgrade', 'exec')

    def test_local_checkout_uses_only_the_pinned_commit(self):
        repo = self.root/'source'
        repo.mkdir()
        def git(*args):
            owner_sources.git(*args, directory=repo)
        git('init', '-q')
        (repo/'public').mkdir()
        for path in ('artisan', 'composer.json', 'public/index.php', '.env'):
            (repo/path).write_text('committed')
        git('add', '-f', '.')
        git('-c', 'user.name=Local', '-c', 'user.email=test@example.test', 'commit', '-qm', 'website')
        ref = owner_sources.git('rev-parse', 'HEAD', directory=repo).decode().strip()
        (repo/'artisan').write_text('uncommitted')
        (repo/'local-secret').write_text('never include this')
        archive = self.root/'web.tar'
        snapshots = owner_sources.Snapshots(self.root)
        recipe = snapshots.local(dict(self.release[site.ROLE], ref=ref), archive, repo)
        with tarfile.open(archive) as tar:
            self.assertIn(recipe, tar.getnames())
            self.assertEqual(tar.extractfile('artisan').read(), b'committed')
            self.assertNotIn('.env', tar.getnames())
            self.assertNotIn('local-secret', tar.getnames())

    def test_production_probes_have_a_separate_private_ingest_credential(self):
        site.prepare(self.r)
        site.provision_reporter(self.r)
        files=self.root/'secrets/auth-api'
        oauth=(files/'synthetic-probe.token').read_text()
        ingest=(files/'auth-status-reporter').read_text()
        uid=(files/'synthetic-probe.id').read_text()
        self.assertNotEqual(oauth,ingest)
        self.assertNotEqual(uid,self.portal_id)
        self.assertEqual(str(uuid.UUID(uid,version=4)),uid)
        self.assertEqual(ingest,(self.root/'secrets/novaverse/auth-status-reporter').read_text())
        self.assertFalse((self.root/'secrets/novaverse/synthetic-probe.token').exists())
        self.assertTrue(all(token not in self.site.read_text()+self.auth.read_text() for token in (oauth,ingest)))
        site.prepare(self.r)
        site.provision_reporter(self.r)
        self.assertEqual(oauth,(files/'synthetic-probe.token').read_text())
        (self.root/'status-client.json').rename(self.root/'retained')
        with self.assertRaisesRegex(RuntimeError,'Restore'):
            site.provision_reporter(self.r)

    def test_retry_credentials_are_distinct_and_not_in_argv_or_env(self):
        site.prepare(self.r)
        pair = site.client(self.r)
        self.assertNotEqual(pair['id'], self.portal_id)
        self.assertNotEqual(pair['secret'], self.portal_secret)
        self.assertEqual((self.root/'novaverse-client.json').stat().st_mode & 0o777, 0o600)
        content = self.site.read_bytes(), self.auth.read_bytes()
        site.prepare(self.r)
        self.assertEqual((self.site.read_bytes(), self.auth.read_bytes()), content)
        self.assertEqual(site.client(self.r), pair)
        self.assertIn(site.INBOX + '=' + pair['id'], self.auth.read_text())
        self.assertTrue(self.site.read_text().startswith(self.base))
        self.assertIn('NOVA_ID_CLIENT_SECRET_FILE=/run/secrets/novaverse-client-secret', self.site.read_text())
        self.assertNotIn(pair['secret'], self.site.read_text() + self.auth.read_text())
        self.r.run.return_value = 'ready'
        site.register(self.r, apply=True)
        self.assertNotIn(pair['secret'], str(self.r.run.call_args.args))
        self.assertEqual(json.loads(self.r.run.call_args.kwargs['data']), dict(pair, apply=True))
        (self.root/'novaverse-client.json').unlink()
        with self.assertRaises(RuntimeError):
            site.client(self.r, create=True)

    def test_missing_corrupt_or_reused_secrets_fail_closed(self):
        path = self.root/'novaverse-client.json'
        with self.assertRaises(RuntimeError):
            site.client(self.r)
        pair = site.client(self.r, create=True)
        for invalid in (dict(pair, id=self.portal_id), dict(pair, secret=self.portal_secret), dict(pair, secret='bad')):
            receiver.put(path, json.dumps(invalid))
            with self.assertRaises(RuntimeError):
                site.client(self.r, create=True)
        receiver.put(path, json.dumps(pair))
        path.chmod(0o644)
        with self.assertRaises(RuntimeError):
            site.client(self.r)
        path.unlink()
        path.symlink_to(self.auth)
        with self.assertRaises(RuntimeError):
            site.client(self.r, create=True)

    def test_service_check_only_relays_public_gateway_diagnostics(self):
        script = Path(__file__).with_name('check_services.sh').read_text()
        # Stand-ins keep the health check offline, including older containers
        # which have no reporter command.
        commands = """
docker() { :; }
curl() { :; }
timeout() {
    test "$*" = "15s docker exec --user www-data cn-owner-novaverse php artisan status:report-gateway --check --no-interaction --no-ansi" || return 1
    printf '%s\\n' "$DIAGNOSTIC"
}
"""
        def run(report):
            return subprocess.check_output(['bash', '-c', commands + script], text=True,
                                           env=dict(os.environ, DIAGNOSTIC=report))
        lines = ('Live Gateway HTTPS: ready (8 ms)\n'
                 'Last saved Gateway report: 2027-01-01T17:30:51+00:00 (fresh)\n'
                 'Recent history samples: 3\n')
        self.assertEqual(run('untrusted\n' + lines + 'Live Gateway HTTPS: extra details'), lines)
        self.assertIn('Gateway reports unavailable', run('unrecognized command'))

    def test_subjects_only_change_on_explicit_selection(self):
        pair = site.client(self.r, create=True)
        team = [str(uuid.uuid4()), str(uuid.uuid4())]
        env = site.configuration(self.base, pair, team)
        self.assertIn(site.SUBJECTS + '=' + ','.join(team), env)
        settings = site.variables(env)
        self.assertEqual(settings['STATUS_HISTORY_CONNECTION'], 'status')
        self.assertEqual(settings['STATUS_GATEWAY_PROBE_HOST'], site.AUTH_HOST)
        self.assertEqual(settings['STATUS_GATEWAY_PROBE_IP'], receiver.networks('gateway')[0][1])
        self.assertNotIn(settings['STATUS_GATEWAY_PROBE_IP'], site.ALIAS)
        with self.assertRaises(RuntimeError):
            site.configuration(self.base + 'STATUS_GATEWAY_PROBE_IP=192.0.2.1\n', pair)
        self.assertEqual(site.configuration(env, pair), env)
        self.assertEqual(site.configuration(env, pair, team), env)
        self.assertEqual(site.configuration(env, pair, []), site.configuration(self.base, pair))
        self.assertNotIn('EPICNOVA_ADMIN', env)
        for invalid in ([team[0]]*2, ['root@example.com'], [team[0] + '\nX=1'], [str(uuid.UUID(int=0))]):
            with self.assertRaises((ValueError, RuntimeError)):
                site.configuration(self.base, pair, invalid)
        for line in ['NOVA_ID_CLIENT_SECRET=raw', 'NOVA_ID_CLIENT_ID=' + self.portal_id,
                     'NOVA_ID_AUTH_API_URL=http://auth-api:8080', 'SESSION_DRIVER=cookie', 'APP_KEY=other']:
            with self.assertRaises(RuntimeError):
                site.configuration(self.base + line, pair)

    def test_private_nginx_scope_and_replay_with_public_certificate(self):
        updated = upgrade.proxy(self.r, self.original, self.public)
        fresh = receiver.proxy_config({'sources': self.release, 'novaverse_login': True}, self.public)
        self.assertEqual(updated, fresh)
        self.assertEqual(upgrade.proxy(self.r, updated, self.public), updated)
        self.assertEqual(upgrade.proxy(self.r, cloudflare_tls.config(self.original)[0], self.public),
                         cloudflare_tls.config(updated)[0])
        public_auth = next(b for b in updated.split('\nserver {') if 'location ^~ /api/v1/' in b)
        self.assertNotIn('172.30.241.22', public_auth)
        private = next(b for b in updated.split('\nserver {') if site.PRIVATE in b)
        self.assertIn('listen 172.30.241.1:443 ssl;', private)
        self.assertIn(site.STATUS,public_auth)
        self.assertIn('network-admin/applications',private)
        self.assertIn('account/settings/status-roles',private)
        self.assertIn(site.DENY_STATUS,updated)
        old=updated.replace(site.STATUS_READ,'').replace(site.STATUS+'\n','').replace(site.DENY_STATUS+'\n','')
        self.assertEqual(upgrade.proxy(self.r,old,self.public),updated)
        self.assertEqual(private.count('allow 172.30.241.22; deny all;'), 2)
        self.assertIn('limit_except GET { deny all; }', private)
        self.assertIn('limit_except POST { deny all; }', private)
        self.assertNotIn('oauth/token', site.PRIVATE)
        self.assertIn('inbox/attachments/(read|store)', private)
        self.assertIn('internal/novaverse/invitations/claim', private)
        self.assertIn('internal/novaverse/team/access', private)
        self.assertNotIn('invitations/claim', public_auth)
        self.assertNotIn('novaverse/team/access', public_auth)
        deployed = updated.replace('|internal/novaverse/team/access', '')
        self.assertEqual(upgrade.proxy(self.r, deployed, self.public), updated)
        self.assertNotIn('reservations/claim', private)
        previous = updated.replace('|internal/novaverse/invitations/claim', '')
        self.assertEqual(upgrade.proxy(self.r, previous, self.public), updated)
        self.assertIn('proxy_intercept_errors off;', updated)
        for drift in ('172.30.241.1:443', '172.30.242.10;', '172.30.240.11:8080'):
            with self.assertRaises(RuntimeError):
                upgrade.proxy(self.r, self.original.replace(drift, 'unknown'), self.public)

    def test_website_secret_and_hosts_apply_to_migration_and_live_replica(self):
        req = dict(attempt='fixture', native_roles=True, sources=self.release, novaverse_login=True)
        site.prepare(self.r)
        with patch.object(receiver, 'ROOT', self.root), patch.object(receiver, 'wait_service'), patch.object(os, 'chown'), \
                patch.object(receiver, 'run', side_effect=lambda *cmd, **kw: 'www-data' if cmd[1]=='image' else '0') as run:
            for migration in (True, False):
                receiver.launch(site.ROLE, self.image, self.public, req, migration)
                cmd = next(c.args for c in run.call_args_list if c.args[:2] == ('docker', 'create'))
                self.assertIn(site.ALIAS, cmd)
                self.assertIn(site.MAIL_ALIAS, cmd)
                self.assertIn(str(self.root/'secrets/novaverse') + ':/run/secrets:ro', cmd)
                self.assertIn(str(self.root/'db'/('novaverse-migration.env' if migration else 'novaverse.env')), cmd)
                self.assertNotIn('-p', cmd)
                run.reset_mock()

    def test_firewall_only_adds_website_to_one_private_tls_listener(self):
        with patch.dict(sys.modules):
            exec(site.bundle(), {})
            boot = {}
            exec(sys.modules['owner_novaverse'].BOOTSTRAP, boot)
        for vpn in (True, False):
            cfg = dict(address=self.public, wan='eth0', port=51820, dashboard_vpn=vpn)
            before = boot['firewall'](cfg, True)
            after = boot['firewall'](dict(cfg, novaverse_login=True), True)
            rule = '        iifname "br-cn-app" ip saddr 172.30.241.22 ip daddr 172.30.241.1 tcp dport 443 accept\n'
            self.assertEqual(after.replace(rule, ''), before)
            self.assertEqual(after.count('172.30.241.22'), 1)
            self.assertNotIn(rule, boot['firewall'](dict(cfg, novaverse_login=True), False))

    def test_failed_probe_rolls_back_nginx_and_firewall(self):
        helper = f'''
from pathlib import Path
BASE = Path({str(self.root)!r})
HELPER, RULES, STATE = (BASE/name for name in ('helper', 'rules', 'state'))
def firewall(cfg, locked): return 'new rules'
def verify_control_plane(state): assert state['firewall'] == RULES.read_text()
def verified_rules(): return 'new rules'
def put(path, content, mode): path.write_text(content)
'''
        (self.root/'lock').touch()
        state = json.dumps(dict(phase='locked', config={}, firewall='old rules'))
        for name, value in [('helper', helper), ('rules', 'old rules'), ('state', state)]:
            (self.root/name).write_text(value)
        with patch.object(site, 'BOOTSTRAP', helper), self.assertRaisesRegex(RuntimeError, 'probe'):
            with site.bridge(self.r), upgrade.publish(self.r, self.original, 'updated'):
                self.assertEqual(self.proxy.read_text(), 'updated')
                self.assertEqual((self.root/'rules').read_text(), 'new rules')
                raise RuntimeError('probe')
        self.assertEqual(self.proxy.read_text(), self.original)
        self.assertEqual((self.root/'state').read_text(), state)
        self.assertEqual((self.root/'rules').read_text(), 'old rules')
        self.r.run.assert_any_call('nft', '-f', '-', data=b'old rules')

    def test_website_health_failure_restores_previous_container_and_credentials(self):
        pair = site.client(self.r, create=True)
        target = site.configuration(self.base, pair)
        desired = upgrade.expected(self.r, self.old, self.base, target)
        original = self.marker.read_bytes()
        active = upgrade.proxy(self.r, self.original, self.public)
        self.proxy.write_text(active)
        self.r.run.side_effect = lambda *cmd, **kw: ('a'*64 if cmd[1] == 'ps'
                                                     else '204' if cmd[0] == 'curl' else '')
        with patch.object(upgrade, 'inspect', return_value=self.old), self.assertRaisesRegex(RuntimeError, 'replacement'):
            upgrade.swap(self.r, self.old, self.image, self.document, self.public, desired, self.base, target, original)
        self.assertEqual(self.marker.read_bytes(), original)
        self.assertEqual(self.proxy.read_text(), active)
        self.assertEqual(self.site.read_text(), self.base)
        self.r.run.assert_any_call('docker', 'start', self.old['Id'])
        self.r.run.assert_any_call('docker', 'update', '--restart', 'always', self.old['Id'])
        self.r.run.assert_any_call('docker', 'rm', '-f', 'a'*64)
        self.assertEqual(self.r.launch.call_count, 2)
        self.assertTrue(self.r.launch.call_args_list[0].kwargs['migrate'])
        self.assertEqual(self.r.launch.call_args.args[3]['runtime']['novaverse'], dict(cpu_shares=512, restart='always'))

    def test_cutover_holds_external_requests_until_both_probes_pass(self):
        self.cutover(512, 512)

    def test_pre_runtime_owner_receives_the_planned_default_cpu_shares(self):
        self.cutover(0, 1024)
        self.assertEqual(self.r.launch.call_args.args[3]['runtime']['novaverse']['cpu_shares'], 1024)

    def test_cutover_rejects_unexpected_cpu_changes_before_login_probes(self):
        for before, after in ((0, 512), (512, 1024)):
            with self.subTest(before=before), self.assertRaisesRegex(RuntimeError, 'CPU shares'):
                self.cutover(before, after)
            self.r.run.assert_any_call('docker', 'start', self.old['Id'])
            self.assertEqual(self.site.read_text(), self.base)

    def cutover(self, before, after):
        self.old['HostConfig']['CpuShares'] = before
        pair = site.client(self.r, create=True)
        target = site.configuration(self.base, pair)
        desired = upgrade.expected(self.r, self.old, self.base, target)
        original = self.marker.read_bytes()
        self.document['images'][site.ROLE] = self.image
        fresh = copy.deepcopy(self.old)
        fresh['HostConfig']['CpuShares'] = after
        fresh['Image'] = self.image
        fresh['Config']['Env'] = desired['env']
        fresh['HostConfig']['ExtraHosts'] = desired['ExtraHosts']
        fresh['Mounts'].append(dict(Source=str(self.root/'secrets/novaverse'), Destination='/run/secrets', RW=False))
        amended = upgrade.proxy(self.r, self.original, self.public)
        self.proxy.write_text(amended)
        def commands(*cmd, **kw):
            if cmd[:2] == ('docker', 'exec'):
                self.assertIn('if ($remote_addr != ' + self.public + ') { return 503; }', self.proxy.read_text())
                self.assertEqual(self.marker.read_bytes(), original)
                self.assertEqual(cmd[-1], 'exchange')
                return 'ready'
            if cmd[0] == 'curl':
                if cmd[-1].endswith('/api/nova-id/configuration'):
                    return json.dumps({'bootstrap': {'sign_in': {'enabled': True}}, 'providers': [
                        {'id': 'com.epicnova.authentication_provider.password', 'status': 'available'}]})
                return '204'
            return ''
        self.r.run.side_effect = commands
        with patch.object(upgrade, 'inspect', side_effect=[self.old, fresh]):
            upgrade.swap(self.r, self.old, self.image, self.document, self.public, desired, self.base, target, original)
        self.r.run.assert_any_call('docker', 'update', '--restart', 'no', self.old['Id'])
        self.assertEqual(self.proxy.read_text(), amended)
        self.assertEqual(self.site.read_text(), target)
        self.assertEqual(json.loads(self.marker.read_text()), self.document)
        self.assertNotIn(pair['secret'], self.marker.read_text())

    def test_diagnosis_is_read_only_even_when_unconfigured(self):
        with patch.object(upgrade, 'inspect', side_effect=[self.old, self.auth_api]), \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(RuntimeError):
            upgrade.remote(self.r, self.release, False, None)
        self.assertIn('Private Auth routes: missing', out.getvalue())
        self.assertNotIn(self.portal_secret, out.getvalue())
        self.assertFalse((self.root/'novaverse-client.json').exists())
        self.r.run.assert_not_called()
        self.r.launch.assert_not_called()
        self.r.build.assert_not_called()

    def test_updated_site_does_not_restart_or_rotate_on_replay(self):
        site.prepare(self.r)
        pair = site.client(self.r)
        self.auth_api['Config']['Env'].append(site.INBOX + '=' + pair['id'])
        current = upgrade.expected(self.r, self.old, self.base, self.site.read_text())
        self.old['HostConfig']['ExtraHosts'] = current['ExtraHosts']
        self.old['Config']['Env'] = current['env']
        self.old['Mounts'].append(dict(Source=str(self.root/'secrets/novaverse'), Destination='/run/secrets', RW=False))
        self.assertEqual(settings(self.old), current)
        self.proxy.write_text(upgrade.proxy(self.r, self.original, self.public))
        self.r.receive.return_value = dict(sources={site.ROLE: self.release[site.ROLE]}, images={}, env={site.ROLE: ''},
                                           archives={site.ROLE: dict(recipe='.celestia/Dockerfile')})
        self.r.build.return_value = {site.ROLE: self.old['Image']}
        self.r.run.side_effect = lambda *cmd, **kw: ('www-data' if cmd[1] == 'image'
                                                     else '403' if cmd[0] == 'curl' else '')
        with patch.object(upgrade, 'inspect', side_effect=[self.old, self.auth_api]*2), \
                patch.object(site, 'verify') as probe, patch.object(site, 'register') as register, \
                patch.object(site, 'bridge', return_value=contextlib.nullcontext()), patch('signal.signal'):
            for mode in (True, False):
                upgrade.remote(self.r, self.release, mode, None)
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(register.call_count, 2)
        self.r.launch.assert_not_called()
        self.assertEqual(site.client(self.r), pair)

    def test_local_diagnosis_uses_pinned_owner_connection_and_never_fetches(self):
        ssh = ['ssh', 'pinned-owner']
        with patch.object(owner, 'private', return_value=b'{"identity":"/fake"}'), \
                patch.object(owner.bootstrap, 'owner_connection', return_value=contextlib.nullcontext(ssh)), \
                patch.object(owner_sources.Snapshots, 'fetch') as fetch, patch.object(upgrade.subprocess, 'run') as run:
            run.return_value.returncode = 0
            upgrade.send(self.root)
        fetch.assert_not_called()
        self.assertEqual(run.call_args.args[0], [*ssh, 'sudo -n /usr/bin/python3 -I -'])
        compile(run.call_args.kwargs['input'], 'check', 'exec')


@unittest.skipUnless(os.getenv('NOVA_TEST_AUTH_TREE') and shutil.which('php'), 'Optional local PHP 8.4 / Auth API fixture')
class Registration(unittest.TestCase):
    def test_auth_console_only_creates_the_intended_client(self):
        src = Path(os.environ['NOVA_TEST_AUTH_TREE']).resolve()
        script = Path(site.__file__).with_name('owner_novaverse_client.php').read_text().removeprefix('<?php')
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/'vendor').symlink_to(src/'vendor', target_is_directory=True)
            for name in ('app', 'bootstrap', 'config', 'routes'):
                shutil.copytree(src/name, folder/name, ignore=shutil.ignore_patterns('cache', '*.log'))
            shutil.copyfile(src/'composer.json', folder/'composer.json')
            (folder/'bootstrap/cache').mkdir()
            (folder/'storage/logs').mkdir(parents=True)
            path = folder/'test.sqlite'
            db = sqlite3.connect(path)
            self.addCleanup(db.close)
            db.executescript('''
                CREATE TABLE Authenticatable (AuthenticatableIdentifier TEXT PRIMARY KEY, AuthenticatableType TEXT,
                    ApplicationOwnerAccountIdentifier TEXT, DeletedAt TEXT, CreatedAt TEXT, UpdatedAt TEXT);
                CREATE TABLE OAuthClients (OAuthClientIdentifier TEXT PRIMARY KEY, ClientName TEXT UNIQUE, ClientSecretHash TEXT,
                    AllowedScopes TEXT, AllowedAudiences TEXT, ApplicationIdentity TEXT, DeveloperOwnerId TEXT,
                    AccessTokenTtlSeconds INT, IsActive INT, CreatedAt TEXT, UpdatedAt TEXT);
            ''')
            pair = dict(id=str(uuid.uuid4()), secret=secrets.token_urlsafe(32))
            def execute(apply, credentials=pair):
                env = dict(PATH=os.environ['PATH'], APP_ENV='testing', LOG_CHANNEL='stderr', BCRYPT_ROUNDS='4',
                           AUTH_DB_URL='sqlite:///test.sqlite', NOVAVERSE_INBOX_CLIENT_IDS=credentials['id'],
                           CACHE_STORE='array', SESSION_DRIVER='array', APP_KEY='X'*32)
                result = subprocess.run(['php', '-r', script], cwd=folder, env=env, capture_output=True, check=False,
                                        input=json.dumps(dict(credentials, apply=apply)).encode(), timeout=20)
                self.assertNotIn(credentials['secret'].encode(), result.stdout + result.stderr)
                return result.returncode, result.stdout
            self.assertEqual(execute(False), (0, b'missing'))
            self.assertEqual(db.execute('SELECT count(*) FROM Authenticatable').fetchone()[0], 0)
            for mode in (True, False, True):
                self.assertEqual(execute(mode), (0, b'ready'))
            self.assertEqual(execute(True, dict(pair, secret=secrets.token_urlsafe(32)))[0], 1)
            self.assertEqual(execute(True, dict(pair, id=str(uuid.uuid4())))[0], 1)
            self.assertEqual(db.execute('SELECT AllowedScopes,AllowedAudiences FROM OAuthClients').fetchall(), [('[]', '[]')])
            db.execute("UPDATE Authenticatable SET ApplicationOwnerAccountIdentifier='other'")
            db.commit()
            self.assertEqual(execute(True)[0], 1)
            self.assertEqual(db.execute('SELECT ApplicationOwnerAccountIdentifier FROM Authenticatable').fetchone()[0], 'other')


if __name__ == '__main__':
    unittest.main()
