"""Exercise package authentication, upload framing, cancellation, resume and secret filtering."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import owner
import owner_receiver
import owner_release as release
from owner_update_remote import selection
import owner_update as updater
import upgrade_portal


class OwnerUpdate(unittest.TestCase):
    @staticmethod
    def portal(missing=False):
        body = io.BytesIO()
        entries = {'scripts/entry.ts': b'import layout from "../schemas/auth-workspace.json";'}
        if not missing:
            entries['schemas/auth-workspace.json'] = b'{}'
        with tarfile.open(fileobj=body, mode='w:gz') as archive:
            for name, content in entries.items():
                item = tarfile.TarInfo('apps/network-portal/src/' + name)
                item.size = len(content)
                archive.addfile(item, io.BytesIO(content))
        return body.getvalue()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root/'Owner one.cnupdate'
        self.lock = self.root/'approved'
        self.enterContext(patch.object(release, 'LOCK', self.lock))
        self.files = {p.relative_to(release.BASE).as_posix():p.read_bytes() for p in release.modules()}
        self.files.update({'images/'+role+'.tar.gz': role.encode() for role in release.ROLES})
        self.files['images/network-portal.tar.gz'] = self.portal()
        self.files[release.WORKER] = b"worker"
        self.files[release.PULSE] = b"optional-collector"
        self.publish(self.files)
        (self.root/'owner.json').write_text('{"identity":"/fake/owner.pub"}')
        (self.root/'owner.json').chmod(0o600)
        self.pin = self.enterContext(patch.object(owner.bootstrap,'pin',return_value='pinned'))
        self.login = self.enterContext(patch.object(owner.bootstrap,'owner_connection',
                                                    return_value=contextlib.nullcontext(['ssh'])))

    def publish(self, files):
        raw = release.create(files)
        self.path.write_bytes(raw)
        self.lock.write_text(release.sha(raw)+'\n')

    def make(self):
        return updater.Update(self.root,*release.read(self.path))

    def test_pinned_portal_without_its_schema_is_rejected_before_connection(self):
        self.files['images/network-portal.tar.gz'] = self.portal(missing=True)
        self.publish(self.files)
        with self.assertRaises(release.owner_sources.BuildInputError):
            self.make()
        self.pin.assert_not_called()
        self.login.assert_not_called()

    def test_failed_build_journal_only_keeps_recognized_activity_and_reason(self):
        u = self.make()
        u.stage = 'network-portal'
        with u.messages(Mock()):
            os.write(u.output['stdout'], b'NOVA_BUILD astro 11 0 0 13 0\nNOVA_FAIL docker-build 1 portal-schema\n'
                                       b'NOVA_FAIL docker-build 1 secret\nNOVA_FAIL secret 1 command\n')
        u.record('failed')
        data = json.loads(u.receipt.read_bytes())
        self.assertEqual(data['build'], dict(activity='astro', vertex=11, seconds=13))
        self.assertEqual(data['reason'], 'NOVA_FAIL docker-build 1 portal-schema')
        self.assertTrue(updater.build_hint(data['reason']))
        self.assertNotIn('secret', str(data))

    def test_novaverse_export_is_not_an_activation_error_and_retry_observes_images(self):
        target = self.target()
        u = self.make()
        u.completed = {role: target['versions'][role]['image'] for role in ('network-portal','auth-api')}
        u.record('verified')
        ui = Mock(stage=5)
        ui.busy.side_effect = lambda *a, **kw: contextlib.nullcontext(Mock())
        def fail(*args, package, **kw):
            os.write(package.output['stdout'],
                     b'NOVA_BUILD export 20 0 0 18 0\nNOVA_BUILD complete 0 0 0 19 0\n'
                     b'Stopping only NovaVerse for the database migration and website upgrade.\n'
                     b'Restoring previous NovaVerse settings and container.\n'
                     b'Unexpected replacement settings.\n'
                     b'Check Laravel startup in the website container. secret\n')
            raise RuntimeError('secret')
        with patch.object(updater, 'prompt_network'), patch.object(updater.Update, 'read_target', return_value=target), \
                patch.object(updater.upgrade_auth, 'send') as auth, patch.object(upgrade_portal, 'send') as portal, \
                patch.object(updater.upgrade_novaverse, 'send', side_effect=fail):
            self.assertEqual(updater.wizard(ui, self.path, self.root), 1)
            portal.assert_not_called()
            self.assertTrue(all('apply' not in call.kwargs for call in auth.call_args_list))
        data = json.loads(u.receipt.read_bytes())
        self.assertEqual(data['reason'], 'novaverse-replacement-settings')
        self.assertEqual(data['phase'], 'activation')
        self.assertEqual(data['rollback'], 'started')
        self.assertNotIn('build', data)
        self.assertNotIn('secret', str(data) + str(ui.finish.call_args))
        self.assertEqual(self.make().completed, u.completed)
        self.assertEqual([k for k,_ in self.make().plan(target,False)][:2], ['auth-menus','novaverse'])

    def test_only_bounded_migration_fields_survive_and_do_not_leak_into_next_job(self):
        u = self.make()
        u.stage = 'novaverse'
        with u.messages(Mock()):
            os.write(u.output['stdout'], b'Reusing novaverse\nNOVA_MIGRATION schema 2026_12_30_020000 42S01\n'
                       b'NOVA_MIGRATION schema 2026_12_30_020000 SECRET\nNOVA_FAIL docker-wait 1 migration-exit\n')
        u.record('failed')
        data = json.loads(u.receipt.read_bytes())
        self.assertEqual(data['migration'], dict(phase='schema', revision='2026_12_30_020000', sqlstate='42S01'))
        self.assertEqual(data['reason'], 'NOVA_FAIL docker-wait 1 migration-exit')
        u.install([('health', lambda: None)], Mock())
        self.assertNotIn('migration', json.loads(u.receipt.read_bytes()))

    def test_unknown_server_failure_never_writes_empty_reason_or_untrusted_text(self):
        u = self.make()
        u.stage = 'novaverse'
        with u.messages(Mock()):
            os.write(u.output['stdout'], b'NOVA_BUILD complete 0 0 0 19 0\nNovaVerse check stopped (secret)\n')
        u.record('failed')
        data = json.loads(u.receipt.read_bytes())
        self.assertEqual(data['phase'], 'after-build')
        self.assertEqual(data['reason'], 'step-incomplete')
        self.assertNotIn('secret', str(data))
        self.assertEqual(updater.failure_code(subprocess.CalledProcessError(255,['ssh','secret'])), 'connection-lost')

    def test_website_reports_failed_phase_and_only_confirms_a_restarted_container(self):
        u = self.make()
        u.stage = 'novaverse'
        with u.messages(Mock()):
            os.write(u.output['stdout'], b'NOVA_STEP migration\nNOVA_STEP activation\nNOVA_STEP secret\n'
                       b'Restoring previous NovaVerse settings and container.\nNOVA_STEP container-restored\n'
                       b'Unexpected replacement CPU shares.\n')
        u.record('failed')
        data = json.loads(u.receipt.read_bytes())
        self.assertEqual(data['phase'], 'activation')
        self.assertEqual(data['rollback'], 'container-restored')
        self.assertEqual(data['reason'], 'novaverse-cpu-mismatch')
        self.assertNotIn('secret', str(data))

    def test_repair_only_reconstructs_the_exact_current_release_from_the_exact_predecessor(self):
        old = self.root/'old.cnupdate'
        helper = 'scripts/upgrade_novaverse.py'
        old.write_bytes(release.create({**self.files, helper:b'never execute the old helper'}))
        original = old.read_bytes()
        with patch.object(release, 'PREVIOUS_202', release.sha(original)), \
                patch.object(release, 'REPAIR_203', release.sha(self.path.read_bytes())):
            with self.assertRaises(release.Invalid):
                release.read(old)  # strict verification remains strict
            self.assertEqual(release.read(old, resume=True), release.read(self.path))
            self.assertEqual(old.read_bytes(), original)
            old.write_bytes(original + b'corrupt')
            with patch.object(release.zipfile,'ZipFile',side_effect=AssertionError), self.assertRaises(release.Invalid):
                release.read(old, resume=True)
            # Even a separately approved input may not change any other bytes.
            old.write_bytes(release.create({**self.files,helper:b'old','images/auth-api.tar.gz':b'changed'}))
            with patch.object(release, 'PREVIOUS_202', release.sha(old.read_bytes())), self.assertRaises(release.Invalid):
                release.read(old, resume=True)
            self.login.assert_not_called()

    def test_failed_202_novaverse_receipt_only_carries_confirmed_roles_on_same_host(self):
        old = updater.Update(self.root,release.PREVIOUS_202,self.files)
        old.stage = 'novaverse'
        target = self.target()
        old.completed = {k:v['image'] for k,v in target['versions'].items()}
        old.record('failed')
        original = old.receipt.read_bytes()
        self.assertEqual(self.make().completed, {})  # no upgrade path for arbitrary other packages
        with patch.object(release, 'REPAIR_203', release.sha(self.path.read_bytes())):
            u = self.make()
            self.assertEqual(set(u.completed), {'auth-api','network-portal'})
            self.assertEqual([k for k,_ in u.plan(target,False)][:2], ['auth-menus','novaverse'])
            target['versions']['auth-api']['ref'] = '0'*40
            target['versions']['network-portal']['image'] = 'sha256:' + '3'*64
            self.assertEqual([k for k,_ in u.plan(target,False)][:2], ['network-portal','auth-api'])
            self.pin.return_value = 'another server'
            self.assertEqual(self.make().completed, {})
            self.pin.return_value = 'pinned'
            u.completed = {}
            u.record('running')
            self.assertEqual(self.make().completed, {})  # new receipt takes precedence
            self.assertEqual(old.receipt.read_bytes(), original)

    def test_gateway_update_uses_its_own_archive_and_only_reuses_verified_unchanged_roles(self):
        target = self.target()
        prior = updater.Update(self.root, release.REPAIR_203, self.files)
        prior.completed = {k:v['image'] for k,v in target['versions'].items()}
        prior.stage = 'health'
        prior.record('complete')
        with patch.object(release, 'GATEWAY_204', release.sha(self.path.read_bytes())):
            update = self.make()
            self.assertEqual(set(update.completed), {'auth-api', 'network-portal'})
            self.assertEqual([k for k,_ in update.plan(target,False)][:2], ['auth-menus', 'novaverse'])
            target['versions']['auth-api']['image'] = 'sha256:' + '0'*64
            self.assertFalse(update.observed('auth-api',target))
            self.pin.return_value = 'different owner'
            self.assertEqual(self.make().completed, {})
            self.pin.return_value = 'pinned'
            prior.record('failed')
            self.assertEqual(self.make().completed, {})
            old = self.root/'old.cnupdate'
            old.write_bytes(release.create({**self.files,'images/novaverse.tar.gz':b'old website'}))
            with patch.object(release, 'REPAIR_203', release.sha(old.read_bytes())), self.assertRaises(release.Invalid):
                release.read(old, resume=True)

    @staticmethod
    def target():
        return dict(environment='production', deployment='release', versions={k:dict(v,image='sha256:'+'1'*64) for k,v in release.sources().items()},
                    dns=True, vpn=True)

    def test_primary_selection_has_matching_defaults_and_exposes_only_labels(self):
        self.assertEqual(selection(['OTHER=private']), dict(environment='production',deployment='release'))
        self.assertEqual(selection(['CELESTIA_CATALOG_ENVIRONMENT=development', 'OTHER=private',
                                    'CELESTIA_CATALOG_DEPLOYMENT=testing']),
                         dict(environment='development',deployment='testing'))
        for env in (['CELESTIA_CATALOG_ENVIRONMENT=one','CELESTIA_CATALOG_ENVIRONMENT=two'],
                    ['CELESTIA_CATALOG_DEPLOYMENT=release\nOTHER']):
            with self.assertRaises(RuntimeError):
                selection(env)

    def test_digest_precedes_zip_parsing_and_no_code_loading(self):
        self.assertEqual(self.files,release.read(self.path)[1])
        self.assertEqual(self.path.read_bytes(),release.create(dict(reversed(list(self.files.items())))))
        self.path.write_bytes(self.path.read_bytes()+b'corrupt')
        with patch.object(release.zipfile,'ZipFile',side_effect=AssertionError), self.assertRaises(release.Invalid):
            release.read(self.path)
        self.publish({**self.files,'../surprise':b''})
        with self.assertRaises(release.Invalid):
            release.read(self.path)
        self.publish({**self.files,'scripts/owner_receiver.py':b'raise AssertionError()'})
        with self.assertRaises(release.Invalid):
            release.read(self.path)
        self.login.assert_not_called()

    def test_picker_cancel_and_abort_before_connection(self):
        ui=Mock(stage=1)
        ui.busy.side_effect=lambda *a,**kw:contextlib.nullcontext()
        ui.choose.side_effect=updater.Cancelled
        self.assertEqual(updater.wizard(ui,self.path,self.root),2)
        self.login.assert_not_called()
        with patch.object(sys,'platform','darwin'), patch.object(subprocess,'check_output',return_value='\n'):
            with self.assertRaises(updater.Cancelled):
                updater.select_package(ui)

    def test_transfer_is_pinned_and_requires_the_same_host(self):
        update=self.make()
        with update.connect():
            with patch.object(updater.release.owner_sources.Snapshots,'fetch',side_effect=AssertionError):
                class Sink(io.BytesIO):
                    def close(self):
                        self.raw=self.getvalue()
                        super().close()
                sink=Sink()
                process=Mock(stdin=sink)
                process.wait.return_value=0
                with patch.object(subprocess,'Popen',return_value=contextlib.nullcontext(process)) as sent:
                    upgrade_portal.send(self.root, package=update)
                remote=shlex.split(sent.call_args.args[0][-1])[-1]
                self.assertIn('sys.modules[r.__name__]=r', remote)
                prefix = Path(owner_receiver.__file__).read_bytes()+Path(upgrade_portal.__file__).read_bytes()
                request=owner_receiver.receive(io.BytesIO(sink.raw[len(prefix):]),self.root)
                self.assertEqual(request['sources']['network-portal'],release.sources()['network-portal'])
                self.assertEqual((self.root/'network-portal').read_bytes(),self.files['images/network-portal.tar.gz'])
            self.pin.return_value='changed'
            with self.assertRaises(updater.Stopped):
                update.connection(self.root)
        with self.assertRaises(updater.Stopped):
            update.connection(self.root)
        with self.assertRaises(release.Invalid):
            update.archive('auth-api',{},self.root/'wrong')

    def test_receiver_can_lookup_its_module_during_auth_migration(self):
        # Exercise the real isolated uploader code with a harmless helper and no SSH.
        with patch.object(subprocess,'Popen',return_value=contextlib.nullcontext(Mock(stdin=io.BytesIO(),wait=lambda:0))) as cmd:
            helper=b'import sys; assert sys.modules[receiver.__name__] is receiver; sys.stdin.buffer.read()'
            update=self.make()
            with update.connect():
                upgrade_portal.upload(self.root,'auth-api',update.sources['auth-api'],helper,'Auth',package=update)
        code=shlex.split(cmd.call_args.args[0][-1])[-1]
        subprocess.run([sys.executable,'-I','-c',code],check=True,
                       input=Path(owner_receiver.__file__).read_bytes()+helper+b'\n')

    def test_resume_only_verified_images_with_matching_receipt(self):
        update=self.make()
        target=self.target()
        update.read_target=lambda:target
        with patch.object(upgrade_portal,'send'), patch.object(updater.upgrade_auth,'send',side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                update.install(update.plan(target,False),Mock())
        again=self.make()
        self.assertEqual(list(again.completed),['network-portal'])
        self.assertEqual([k for k,_ in again.plan(target,False)],
             ['auth-api','auth-menus','novaverse','novaverse-check','primary','wireguard','team-vpn','dns','health'])
        target['versions']['network-portal']['image']='sha256:'+'2'*64
        self.assertEqual(again.plan(target,False)[0][0],'network-portal')
        self.pin.return_value='another server'
        self.assertEqual(self.make().completed,{})

    def test_review_is_mandatory_and_target_drift_stops_install(self):
        for cancel, change in [(True,{}), (False,dict(vpn=False)), (False,dict(environment="staging"))]:
            ui=Mock(stage=5)
            ui.busy.side_effect=lambda *a,**kw:contextlib.nullcontext(Mock())
            if cancel:
                ui.confirm.side_effect=updater.Cancelled
            with patch.object(updater,'prompt_network'),patch.object(updater.upgrade_auth,'send') as auth, \
                 patch.object(updater.Update,'read_target',side_effect=[self.target(),dict(self.target(),**change)]), \
                 patch.object(updater.Update,'install') as install:
                self.assertEqual(updater.wizard(ui,self.path,self.root),2 if cancel else 1)
                ui.confirm.assert_called_once()
                self.assertIn("PRODUCTION / RELEASE", ui.confirm.call_args.args[0])
                self.assertEqual(auth.call_count,1)
                self.assertNotIn('apply',auth.call_args.kwargs)
                install.assert_not_called()

    def test_pipeline_one_identity_no_privilege_grant_and_safe_diagnostics(self):
        ui=Mock(stage=5)
        ui.busy.side_effect=lambda *a,**kw:contextlib.nullcontext(Mock())
        target=dict(self.target(),dns=False,vpn=False)
        ui.choose.return_value='keep'
        with patch.object(updater,'prompt_network'), patch.object(updater.Update,'read_target',return_value=target), \
             patch.object(updater.Update,'worker') as worker, patch.object(updater.upgrade_auth,'send') as auth, \
             patch.object(updater.upgrade_novaverse,'send') as website, patch.object(upgrade_portal,'send') as portal, \
             patch.object(updater.upgrade_controls,'send') as primary:
            self.assertEqual(updater.wizard(ui,self.path,self.root),0)
            portal.assert_called_once()
            self.assertEqual(auth.call_count,3)
            self.assertTrue(all('grant' not in call.kwargs for call in auth.call_args_list))
            self.assertEqual(website.call_count,2)
            primary.assert_called_once()
            self.assertTrue(primary.call_args.kwargs['management'])
            self.assertEqual(worker.call_count, 2)
            publish, health = worker.call_args_list
            self.assertEqual(publish.args[0], '/usr/bin/python3 -IB -')
            self.assertIn(b'celestia-vpn-team.socket', publish.args[1])
            self.assertNotIn(b'wg-quick@wg-cn-vpn.service', publish.args[1])
            self.assertEqual(health.args[0], '/bin/bash -s')
            subprocess.run(['bash','-n'],input=worker.call_args.args[1],check=True)
            self.login.assert_called_once()
        u=self.make()
        self.assertEqual(json.loads(u.receipt.read_bytes())['result'],'complete')
        emit=Mock()
        with u.messages(emit):
            os.write(u.output['stdout'],b'password=example\nNOVA_BUILD cpp 2 17 130 40 3\nNOVA_FAIL docker-build 1 timeout\n')
        emit.assert_called_once()
        self.assertNotIn('password',str(emit.call_args))
        self.assertEqual(u.reason,'NOVA_FAIL docker-build 1 timeout')
        self.assertEqual(u.receipt.stat().st_mode & 0o777,0o600)
