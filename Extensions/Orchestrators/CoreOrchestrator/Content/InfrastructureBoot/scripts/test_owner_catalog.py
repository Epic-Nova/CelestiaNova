"""Public catalog is a projection. Never return local deployment secrets."""
import json
from pathlib import Path
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import owner_receiver
import upgrade_controls
from owner_receiver import public_catalog
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'deploy/celestia'))
import dashboard
import owner_dashboard
from server_registry import private_json, write_json


class OwnerRegistryTest(unittest.TestCase):
    def test_owner_routes_survive_upgrade_and_require_matching_grants(self):
        image = 'sha256:' + 'b'*64
        src = dict(repository='git@github.com:Test/Site.git', ref='c'*40, context='Frontend')
        sources = {r:dict(src, domain=d) for r,d in (
            ('network-portal','control.example.test'), ('novaverse','app.example.test'),
            ('document-center','docs.private.example.test'), ('auth-api','auth.example.test'))}
        images = dict.fromkeys([*sources, 'stalwart'], image)
        zone = dict(network='first', subdomains=True, addresses=['192.0.2.1'], nameservers=['ns.example.test'])
        zones = {'example.test':zone, 'private.example.test':dict(zone,network='third')}
        req = dict(images=images,sources=sources,dashboard_zones=zones,owner_email_hash=None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root/'state'
            state.mkdir(mode=0o700)
            gateway = root/'secrets/gateway'
            gateway.mkdir(parents=True)
            for name in ('client.pem','ca.pem'):
                (gateway/name).write_text(ssl.DER_cert_to_PEM_cert(b'test'))
            with patch.object(owner_receiver, 'ROOT',root), patch.object(owner_receiver,'run'):
                binding = owner_receiver.dashboard(req, '192.0.2.1')
            account = binding['initial_account']
            file = root/'secrets/celestia/dashboard-owner.json'
            def rows():
                owner_dashboard.configure(file,state)
                config = private_json(state/'dashboard.json')
                grant = config['operators'][account]
                grant.update(sites=['first'])
                write_json(state/'dashboard.json',config)
                controller = Mock()
                controller.registry.lock = threading.RLock()
                controller.registry.snapshot.return_value = dict(environment='test',deployment='lab',term=1,
                                                                 revision=1,instances=[])
                controller.traffic.return_value = dict(targets=[])
                result = dashboard.Dashboard(state/'dashboard.json').execute(
                    controller, {}, account, 'jti', time.time()+30, {'op':'view'})
                return {r['id']:r for r in result['resources']}
            def attrs(row):
                return {a['label']:a['value'] for a in row['attributes']}
            fresh = rows()
            app = fresh['plan-site:novaverse']
            self.assertEqual(app['actions'], [])
            self.assertEqual(attrs(app)['Service'],'novaverse')
            self.assertEqual(attrs(app)['Zone'],'example.test')
            self.assertEqual(attrs(app)['Public URL'],'https://app.example.test/')
            self.assertNotIn('docs.private.example.test',json.dumps(fresh))
            portal = attrs(fresh['package:network-portal'])
            self.assertEqual(portal['VPN URL'],'https://control.example.test/network/control/')
            self.assertEqual(portal['VPN IP'],'10.77.240.1')
            self.assertEqual(portal['VPN profile'],'owner.conf')
            self.assertNotIn('Public URL',portal)
            self.assertNotIn('plan-site:stalwart',fresh)
            self.assertEqual(attrs(fresh['package:novaverse'])['Container name'],'cn-owner-novaverse')
            cfg = private_json(file)
            denied = list(dashboard.deployment_rows(cfg, {'packages':True}, {'internal','first'}, {'first'}))
            self.assertNotIn('control.example.test',json.dumps(denied))
            self.assertNotIn('owner.conf',json.dumps(denied))
            cfg.pop('catalog')
            write_json(file,cfg)
            write_json(root/'installed.json',dict(images=images,sources=sources,**binding))
            (root/'nginx.conf').write_text('ssl_certificate /etc/celestia-owner/secrets/edge/mail-admin.crt;')
            with patch.object(upgrade_controls,'public_catalog',public_catalog,create=True), \
                    patch.object(upgrade_controls,'docker',side_effect=['healthy','[]','5']), \
                    patch.object(upgrade_controls,'restart'), patch.object(upgrade_controls.signal,'signal'):
                upgrade_controls.upgrade(root,{},'')
            upgraded = rows()
            self.assertEqual(upgraded['plan-site:novaverse'],app)
            self.assertEqual(attrs(upgraded['package:network-portal']),portal)
            self.assertEqual(attrs(upgraded['plan-site:stalwart'])['VPN URL'],'https://mlsrv1.epicnova.net/admin/')
            self.assertNotIn('Public URL',attrs(upgraded['package:stalwart']))
            peer = dict(id='key:vpn:'+'a'*64, section='vpn', attributes=[dict(label='Email',value='private@example.test')])
            dashboard.service_links([*upgraded.values(),peer])
            self.assertIn('vpn-aaaaaaaaaaa.conf',json.dumps(upgraded['package:network-portal']))
            self.assertNotIn('vpn-aaaaaaaaaaa.conf',json.dumps(upgraded['package:stalwart']))
            self.assertNotIn('private@example.test',json.dumps(upgraded))
            folder = state/'sites/app.example.test'
            folder.mkdir(mode=0o700)
            write_json(folder/'site.json',dict(name='Demo',network='first',verified=0,revision=1,challenge='test',
                       candidate='',active='',published=[],releases=[],assignment=dict(source='package:novaverse',pin=image)))
            registered = rows()
            self.assertNotIn('plan-site:novaverse',registered)
            site = attrs(registered['site:app.example.test'])
            self.assertEqual((site['Service'],site['Zone'],site['Pinned revision']),('novaverse','example.test',image))

    def test_mesh_and_managed_links_keep_observations_separate_from_pins(self):
        record = dict(id='one',service='web',network='first',state='ready',health='healthy',host_id='h',site='lab',role='novaverse')
        def traffic(role):
            return list(dashboard.traffic_items([dict(record,actions=[])], {'instances':[dict(record,role=role)]},
                                                {'first'}, {'novaverse'}))[0]['attributes']
        link = dict(label='Package role',value='novaverse')
        self.assertIn(link,traffic('novaverse'))
        self.assertNotIn(link,traffic(None))
        pin = 'sha256:'+'1'*64
        observed = 'sha256:'+'2'*64
        cfg = {'packages':{'novaverse':'registry.example.test/site@'+pin}}
        data = dict(revision='a',weight=1024,restart='always',status='running',health='healthy',image_id=observed)
        with patch.object(dashboard,'management',return_value={'novaverse':data}):
            container, = dashboard.managed_rows(cfg,'owner',{})
        package, = dashboard.deployment_rows(cfg,{'packages':True},{'internal'},set())
        package['attributes'].append(dict(label='Public URL',value='https://app.example.test/'))
        dashboard.service_links([package,container])
        self.assertIn(link,container['attributes'])
        self.assertIn(dict(label='Image ID',value=observed),container['attributes'])
        self.assertIn(dict(label='Public URL',value='https://app.example.test/'),container['attributes'])
        self.assertNotIn(observed,json.dumps(package))
        self.assertNotIn(pin,json.dumps(container))
        self.assertFalse(package['actions'])

    def test_only_pins_and_public_project_fields(self):
        image = 'sha256:' + 64 * '1'
        src = dict(repository='git@github.com:Test/Website.git', domain='example.test', ref=40*'a',
                   context='Frontend', env_file='private.env', dockerfile='private')
        req = dict(images={'novaverse':image, 'network-portal':image, 'redis':'registry/redis@'+image},
                   sources={'novaverse':src, 'network-portal':src})
        catalog = public_catalog(req)
        self.assertNotIn('private', json.dumps(catalog))
        self.assertEqual(catalog['packages']['network-portal'], {'digest':image})
        self.assertEqual(catalog['packages']['redis'], {'digest':image})
        self.assertEqual(catalog['packages']['novaverse'],
                         dict(digest=image, repository='https://github.com/Test/Website.git', ref=40*'a',
                              context='Frontend', domain='example.test'))
        for invalid in [dict(repository='https://secret@github.com/Test/Website.git'),
                        dict(context='../private'), dict(ref='main'), dict(domain='*.example.test')]:
            req['sources']['novaverse'] = dict(src, **invalid)
            self.assertEqual(public_catalog(req)['packages']['novaverse'], {'digest': image})

    def test_gateway_catalog_link(self):
        import owner_receiver as r
        import repair_catalog
        from unittest.mock import patch
        from pathlib import Path
        import tempfile
        compile(repair_catalog.script().split(b'\n',2)[2].rsplit(b'PYTHON',1)[0],'remote','exec')
        with tempfile.TemporaryDirectory() as tmp, patch.object(r,'ROOT',Path(tmp)), \
                patch.object(r,'run',return_value='10001') as run, patch.object(r,'wait_service'), \
                patch.object(r.os,'chown'), patch.object(r,'put'):
            edge=Path(tmp)/'secrets/edge'
            edge.mkdir(parents=True)
            for ext in ['crt','key']:
                (edge/('gateway.'+ext)).write_bytes(b'test')
            r.launch('gateway','image','',dict(attempt='test',native_roles=True,owner_email_hash=True,
                     sources={'auth-api':{'domain':'auth.api.epicnova.net'}}))
            args=next(c.args for c in run.call_args_list if c.args[:2]==('docker','create'))
            self.assertIn('celestia-primary:172.30.240.16',args)
            self.assertIn('GATEWAY_PRIMARY_CATALOG_URL=http://celestia-primary:19080/catalog',args)
            self.assertNotIn('-p',args)
