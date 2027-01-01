import base64
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import owner_management as broker


class Management(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for attr, value in [('ROOT', self.root), ('UID', os.geteuid())]:
            stub = patch.object(broker, attr, value)
            stub.start()
            self.addCleanup(stub.stop)
        self.folder = self.root/'native/vault'
        self.folder.mkdir(mode=0o700,parents=True)
        self.role = 'app'
        self.origin = 'base64:'+base64.b64encode(os.urandom(32)).decode()
        self.marker = dict(images={self.role:'sha256:'+'1'*64}, initial_account='owner',
                           sources={self.role:{'dockerfile':'@celestia/laravel'}})
        (self.root/'installed.json').write_text(json.dumps(self.marker))
        self.info = dict(cid='a'*64,image='sha256:'+'1'*64,weight=0,supports_weight=True,restart='unless-stopped',status='running',health='healthy')
        self.patches = [patch.object(broker,'inspect',return_value={self.role:self.info}),
                        patch.object(broker,'docker',return_value='APP_KEY='+self.origin)]
        for p in self.patches:
            self.mock=p.start()
            self.addCleanup(p.stop)

    def request(self, action=None, **fields):
        cmd = dict(account='owner')
        if action:
            cmd.update(action=action, fields=fields, role=self.role, until=time.time()+30,
                       revision=broker.handle(cmd)[self.role]['revision'])
        return cmd

    def test_isolated_version_and_staging(self):
        broker.handle(self.request('forge.adopt'))
        old = self.request('forge.assign',alias='current')
        with self.assertRaises(ValueError):
            broker.handle(self.request('forge.adopt'))
        broker.handle(self.request('forge.create',alias='rotation-1'))
        with self.assertRaises(ValueError):
            broker.handle(old)
        broker.handle(self.request('forge.assign',alias='rotation-1'))
        active, _, ids, staged = broker.vault(self.role)
        self.assertEqual(staged,'rotation-1')
        self.assertEqual(broker.credential(active).decode(),self.origin)
        self.assertNotEqual(ids['current'],ids[staged])
        metadata=json.dumps(broker.handle(self.request()))
        for secret in (self.origin, 'base64:', self.info['cid']):
            self.assertNotIn(secret, metadata)
        broker.handle(self.request('forge.assign',alias='current'))
        self.assertEqual(broker.vault(self.role)[3],'')

    def test_reject_unauthorized_invalid_and_stale(self):
        cmd = self.request('forge.create', alias='sample')
        for change in (dict(account='other'),dict(role='other'),dict(action='shell'),dict(until=0),
                       dict(fields={'alias':'../other'}),dict(fields={'alias':'current'})):
            with self.assertRaises(ValueError):
                broker.handle({**cmd,**change})
        self.assertEqual(list(self.folder.iterdir()),[])
        self.info['cid']='b'*64
        with self.assertRaises(ValueError):
            broker.handle(cmd)

    def test_tuning_is_bounded_and_targets_immutable_id(self):
        for weight in ('1','-1','9000','32;id'):
            with self.assertRaises(ValueError):
                broker.handle(self.request('service.resources',weight=weight,restart='always'))
        self.mock.assert_not_called()
        broker.handle(self.request('service.resources',weight='2048',restart='always'))
        self.mock.assert_called_once_with('update','--cpu-shares','2048','--restart','always',self.info['cid'])

    def test_mail_uses_only_the_installed_owner_and_approved_worker_protocol(self):
        cfg = self.root/'secrets/celestia/dashboard-owner.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps(dict(account='owner', mail_controls=True)))
        cfg.chmod(0o600)
        view = dict(account='owner', mail='view')
        request = dict(account='owner', mail='apply', domain='example.test', fields=dict(name='alice'),
                       revision='a'*64, action='mail.user-create', until=time.time()+30)
        with self.assertRaises(ValueError):
            broker.handle(view)  # No installed Stalwart.
        self.marker['images']['stalwart'] = 'sha256:' + 'd'*64
        (self.root/'installed.json').write_text(json.dumps(self.marker))
        helper = Mock()
        module = Mock()
        module.resolve.return_value = module
        module.parent.resolve.return_value = module.parent
        for path in (module, module.parent):
            path.lstat.return_value = Mock(st_uid=0, st_mode=0o755)
        with patch.object(broker, 'MAIL_MODULE', module), patch.object(broker.sys, 'path', []), \
                patch.dict(broker.sys.modules, owner_mail=helper):
            for change in (dict(account='someone'), dict(mail='view'), dict(fields={'password':'x'}),
                           dict(action='mail.domain-disable'), dict(revision='a'), dict(until=time.time()-1),
                           dict(until=time.time()+60), dict(role='app')):
                with self.assertRaises(ValueError):
                    broker.handle(dict(request, **change))
            for account, allowed in [('owner', False), ('other', True)]:
                cfg.write_text(json.dumps(dict(account=account, mail_controls=allowed)))
                with self.assertRaises(ValueError):
                    broker.handle(view)
            cfg.write_text(json.dumps(dict(account='owner', mail_controls=True)))
            module.lstat.return_value.st_uid = 10001
            with self.assertRaises(ValueError):
                broker.handle(view)
            module.lstat.return_value.st_uid = 0
            helper.inventory.assert_not_called()
            helper.apply.assert_not_called()
            self.assertIs(broker.handle(view), helper.inventory.return_value)
            helper.inventory.assert_called_once_with(self.marker)
            self.assertIs(broker.handle(request), helper.apply.return_value)
            helper.apply.assert_called_once_with(self.marker, 'example.test', 'a'*64, 'mail.user-create',
                                                {'name':'alice'}, request['until'])
        self.mock.assert_not_called()

    def test_refuse_external_credential(self):
        path=self.folder/'keyforge_content-app-owner-app-key'
        other=self.root/'external'
        other.write_text(self.origin)
        path.symlink_to(other)
        info=broker.handle(self.request())[self.role]
        self.assertTrue(info['invalid_binding'])
        self.assertNotIn('versions',info)
        with self.assertRaises(ValueError):
            broker.handle(self.request('forge.adopt'))

    def test_changed_image_excluded(self):
        self.info['image']='sha256:'+'2'*64
        self.assertEqual(broker.handle(self.request()),{})

    def test_inventory_reports_the_observed_image_without_the_container_id(self):
        response = broker.handle(self.request())[self.role]
        self.assertEqual(response['image_id'], self.info['image'])
        self.assertFalse(response.keys() & {'cid','reference','image'})
