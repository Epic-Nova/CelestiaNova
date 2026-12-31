import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
import uuid

import owner_onboarding as flow
import owner_receiver as receiver


class OwnerActivation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'owner.infraboot'
        self.plan = json.loads((Path(__file__).resolve().parents[1]/'examples/ubuntu22-owner.infraboot').read_bytes())
        self.apps = {n['id']:n['source'] for n in self.plan['nodes'] if 'source' in n}
        self.email = 'operator@example.org'
        self.ui = Mock()

    def test_confirm_private_draft_and_preserve_custom_repo(self):
        auth = self.apps['auth-api']
        expected = auth['ref']
        auth['ref'] = flow.PREVIOUS['auth-api']
        portal = self.apps['network-portal']
        portal.update(repository='https://github.com/example/private.git',ref=flow.PREVIOUS['network-portal'])
        self.path.write_text(json.dumps(self.plan))
        self.path.chmod(0o600)
        self.ui.field.side_effect = ['invalid', self.email.upper()]
        raw, plan = flow.email_draft(self.ui,self.root,self.path,self.path.read_bytes(),self.plan)
        self.assertEqual(raw, self.path.read_bytes())
        self.assertEqual(plan['owner_email'], self.email)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        services = {n['id']:n['source'] for n in plan['nodes'] if 'source' in n}
        self.assertEqual(services['auth-api']['ref'],expected)
        self.assertEqual(services['network-portal'],portal)
        self.assertIn(expected[:10],self.ui.confirm.call_args.args[0])

    def test_private_dashboard_and_public_login(self):
        records = flow.dns_steps(self.apps,'203.0.113.8')
        self.assertTrue(any('auth.api.epicnova.net   A   203.0.113.8' in r for r in records))
        self.assertEqual([r for r in records if 'dashboard.network.' in r],
                         ['10.77.240.1   dashboard.network.epicnova.net'])

    def test_display_only_and_skip_or_reissue(self):
        self.plan['owner_email'] = self.email
        ssh = Mock(Invalid=ValueError)
        ssh.owner_connection.side_effect = lambda *_: contextlib.nullcontext(['ssh'])
        ssh.capture.return_value = b'0012345678\n'
        self.ui.choose.return_value = 'skip'
        flow.registration(self.ui,ssh,None,None,self.plan,installed=True)
        ssh.capture.assert_not_called()
        self.ui.choose.return_value = 'issue'
        flow.registration(self.ui,ssh,None,None,self.plan,installed=True)
        self.assertTrue(self.ui.show.call_args.args[0].startswith('0012345678\n'))
        self.assertNotIn(self.email, str(ssh.capture.call_args.args))
        self.assertEqual(ssh.capture.call_args.kwargs['data'], (self.email+'\n').encode())
        ssh.capture.return_value = b'warning 0012345678'
        with self.assertRaises(ValueError) as error:
            flow.registration(self.ui,ssh,None,None,self.plan)
        self.assertNotIn('0012345678',str(error.exception))
        self.ui.show.assert_called_once()

    def test_server_binds_claim_to_private_acl_and_refuses_substitution(self):
        digest = hashlib.sha256(self.email.encode()).hexdigest()
        gateway = self.root/'secrets/gateway'
        gateway.mkdir(parents=True)
        for name in ['ca.pem','client.pem','client-key.pem']:
            (gateway/name).write_text(name)
        with patch.object(receiver,'ROOT',self.root), patch.object(receiver,'run'):
            marker = receiver.dashboard(dict(owner_email_hash=digest,sources=self.apps,images={}), '203.0.113.8')
        cfg = self.root/'secrets/celestia/dashboard-owner.json'
        self.assertEqual(cfg.stat().st_mode & 0o777,0o600)
        self.assertFalse((cfg.parent/'client-key.pem').exists())
        self.assertEqual(json.loads(cfg.read_bytes())['account'],marker['initial_account'])
        self.assertEqual(uuid.UUID(marker['initial_account']).version,4)
        self.assertNotIn(self.email,json.dumps(marker))
        with patch.object(Path,'read_bytes',return_value=json.dumps(marker).encode()), \
             patch('subprocess.run') as docker, patch('sys.stdin',types.SimpleNamespace(buffer=io.BytesIO(b'other@example.org\n'))), \
             patch('sys.stdout',types.SimpleNamespace(buffer=io.BytesIO())) as output:
            with self.assertRaises(SystemExit):
                exec(flow.ISSUE,{})
            docker.assert_not_called()
            docker.return_value = types.SimpleNamespace(returncode=0,stdout=b'0123456789\n')
            with patch('sys.stdin',types.SimpleNamespace(buffer=io.BytesIO((self.email+'\n').encode()))):
                exec(flow.ISSUE,{})
            self.assertIn('--account='+marker['initial_account'],docker.call_args.args[0])
            self.assertEqual(output.buffer.getvalue(),b'0123456789\n')

    def test_static_frontdoor_is_explicit_and_never_relays_cookies(self):
        req = dict(sources={'auth-api':self.apps['auth-api']},dashboard_hosts=['site.example.org'])
        nginx = receiver.proxy_config(req,'203.0.113.8')
        self.assertIn('if ($ssl_server_name != site.example.org)',nginx)
        self.assertIn('proxy_pass_request_headers off;',nginx)
        self.assertIn('proxy_pass http://172.30.246.10:9081;',nginx)
        for domain in ['auth.api.epicnova.net','*.example.org','bad;name.org']:
            req['dashboard_hosts'] = [domain]
            with self.assertRaises(RuntimeError):
                receiver.proxy_config(req,'203.0.113.8')

    def test_reject_untrusted_mount_or_download_worker(self):
        with self.assertRaises(RuntimeError):
            receiver.download_mount(dict(socket='/var/run/docker.sock',uid=10002),10001)
        with patch.object(receiver,'run',return_value='/tmp/../'):
            with self.assertRaises((RuntimeError,FileNotFoundError)):
                receiver.launch_origin('unused', {})

    def test_no_owner_pin_for_legacy_installs(self):
        self.assertEqual(receiver.dashboard({},'203.0.113.8'),{})

    def test_validate_zone_scope_before_deploy(self):
        import owner
        spec=dict(network='first', nameservers=['ns.example.org'],addresses=['203.0.113.1'])
        owner.validate_zones({'example.org':spec})
        for change in [dict(subdomains='no'), dict(nameservers=['bad name']),
                       dict(addresses=['0.0.0.0']), dict(network='external')]:
            with self.assertRaises(ValueError):
                owner.validate_zones({'example.org':{**spec,**change}})


class CloudflareTests(unittest.TestCase):
    def test_records(self):
        import cloudflare_plan
        domains = {'network-portal':'private.example.org','portfolio-api':'api.example.org'}
        rows = cloudflare_plan.records('1.2.3.4',domains)
        self.assertEqual(len(rows),1)
        self.assertIn('api.example.org',rows[0])
        self.assertIn('DNS only',rows[0])
        with self.assertRaises(ValueError):
            cloudflare_plan.records('10.77.240.1',domains)
        with self.assertRaises(ValueError):
            cloudflare_plan.records('1.2.3.4',dict(domains,alias='PRIVATE.example.org.'))

    def test_pair(self):
        import owner
        pair = ['alice.ns.cloudflare.com','bob.ns.cloudflare.com']
        spec = dict(network='first', nameservers=['ns.example.org'],addresses=['203.0.113.1'])
        owner.validate_zones({'example.org':dict(spec,cloudflare_nameservers=pair)})
        for bad in [pair[:1],pair[:1]*2,[pair[0],'bad.example.org']]:
            with self.assertRaises(ValueError):
                owner.validate_zones({'example.org':dict(spec,cloudflare_nameservers=bad)})
