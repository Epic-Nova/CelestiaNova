"""Regression coverage for interrupted owner builds and Novaverse assets."""
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import owner
import owner_build
import owner_images
import owner_receiver as receiver
import owner_sources


class ResumeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.addCleanup(os.umask,os.umask(0o077))

    def test_native_roles_without_separate_secrets_mount(self):
        req=dict(native_roles=True,attempt='retry',sources={})
        for name in ('fleet-registry','package-service'):
            with self.subTest(role=name), patch.object(receiver,'ROOT',self.root), \
                    patch.object(receiver,'run',return_value='10001:10001') as run, \
                    patch.object(receiver,'wait_service') as wait:
                receiver.launch(name,'image','192.0.2.1',req)
                create=run.call_args_list[1].args
                self.assertEqual(create[:2],('docker','create'))
                self.assertIn(f'type=bind,src={self.root}/native/{name},dst=/run/owner,readonly',create)
                self.assertNotIn('/run/secrets:', ' '.join(create))
                self.assertIn(receiver.ROLES[name][1],create)
                wait.assert_called_once_with('cn-owner-'+name,name,req)

    def test_wrong_native_user_blocked_before_mount_changes(self):
        req=dict(native_roles=True,attempt='retry',sources={})
        (self.root/'secrets/fleet-registry').mkdir(parents=True)
        for uid in ('0','10002:10002','root',''):
            with self.subTest(uid=uid), patch.object(receiver,'ROOT',self.root), \
                    patch.object(receiver,'run',return_value=uid) as run, patch.object(os,'chown') as chown:
                with self.assertRaisesRegex(RuntimeError,'10001'):
                    receiver.launch('fleet-registry','image','192.0.2.1',req)
                run.assert_called_once()
                chown.assert_not_called()

    def test_checkpoint_matches_context_recipe_and_installed_id(self):
        image='sha256:'+'1'*64
        work=self.root/'tmp'
        work.mkdir()
        (work/'novaverse').write_bytes(b'context')
        def docker(*cmd,**kwargs):
            Path(cmd[cmd.index('--iidfile')+1]).write_text(image)
        def attempt(digest='a',recipe='Dockerfile'):
            return receiver.build_image(work,'novaverse','novaverse',dict(digest=digest*64),recipe)
        with patch.object(receiver,'ROOT',self.root), patch.object(receiver,'run',side_effect=docker) as run, \
                patch.object(subprocess,'run',return_value=Mock(returncode=0,stdout=image.encode())) as inspect:
            self.assertEqual(attempt(),image)
            self.assertEqual(attempt(),image)
            self.assertEqual(run.call_count,1)
            inspect.return_value.returncode=1
            attempt()
            self.assertEqual(run.call_count,2)
            inspect.return_value.returncode=0
            attempt('b')
            attempt('b','other')
            self.assertEqual(run.call_count,4)
            run.side_effect=RuntimeError('failure')
            with self.assertRaises(RuntimeError):
                attempt('c')
            self.assertEqual(attempt('b','other'),image)

    def test_continue_preserves_pins(self):
        owner.init(self.root)
        path=self.root/'owner.json'
        config=json.loads(path.read_bytes())
        config['server_build']=dict(celestia=owner_build.revision(),providers=owner_build.PROVIDER_REV)
        path.write_text(json.dumps(config))
        ui=Mock()
        ui.choose.return_value='resume'
        save=Mock()
        self.assertTrue(owner_images.review(ui,self.root,save))
        self.assertEqual([x[0] for x in ui.choose.call_args.args[1]],['resume','vpn','advanced'])
        save.assert_not_called()

    def test_export_ignore_is_preserved_except_for_required_legal_asset(self):
        repo=self.root/'repo'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git',*args],cwd=repo).decode().strip()
        git('init','-q')
        for name in ['composer.json','public/index.php','artisan','Legal/CHANGELOG.md','CHANGELOG.md']:
            (repo/name).parent.mkdir(exist_ok=True)
            (repo/name).write_text('tracked')
        (repo/'.gitattributes').write_text('CHANGELOG.md export-ignore\n')
        git('add','.')
        git('-c','user.name=Test','-c','user.email=test@example.org','commit','-qm','fixture')
        commit=git('rev-parse','HEAD')
        (repo/'.git/FETCH_HEAD').write_text(commit+'\n')
        (repo/'Legal/CHANGELOG.md').write_text('uncommitted')
        spec=dict(repository='https://github.com/Epic-Nova/Novaverse-Website.git',ref=commit,
                  context='.',dockerfile='@celestia/laravel')
        archive=self.root/'build.tar.gz'
        owner_sources.context(repo,spec,archive)
        with tarfile.open(archive) as f:
            self.assertEqual(f.extractfile('Legal/CHANGELOG.md').read(),b'tracked')
            self.assertNotIn('CHANGELOG.md',f.getnames())
            self.assertNotIn(b'gateway-status', f.extractfile('.celestia/supervisor.conf').read())
        output=b"[UNRESOLVED_IMPORT] Could not resolve '../../../../Legal/CHANGELOG.md?raw'"
        with patch.object(receiver,'stream_build',return_value=subprocess.CompletedProcess([],1,b'',output)), \
                patch.object(receiver,'failure') as failure:
            with self.assertRaises(RuntimeError):
                receiver.run('docker','build','--progress=plain')
            self.assertEqual(failure.call_args.args[-1],'asset-import')

    def test_only_novaverse_with_its_probe_gets_the_supervised_reporter(self):
        repo = self.root/'probe'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=repo).decode().strip()
        git('init', '-q')
        for name in ('composer.json', 'public/index.php', 'artisan', 'scripts/gateway-status.sh',
                     'app/Console/Commands/ReportCelestiaGateway.php'):
            (repo/name).parent.mkdir(parents=True, exist_ok=True)
            (repo/name).write_text('tracked')
        git('add', '.')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'probe')
        commit = git('rev-parse', 'HEAD')
        (repo/'.git/FETCH_HEAD').write_text(commit+'\n')
        for name, count in [('Novaverse-Website', 1), ('Other', 0)]:
            spec = dict(repository=f'https://github.com/Epic-Nova/{name}.git', ref=commit,
                        context='.', dockerfile='@celestia/laravel')
            archive = self.root/(name+'.tar.gz')
            owner_sources.context(repo, spec, archive)
            with tarfile.open(archive) as f:
                config = f.extractfile('.celestia/supervisor.conf').read()
                self.assertEqual(config.count(b'[program:gateway-status]'), count)
                self.assertEqual(config.count(b'/bin/sh /srv/site/scripts/gateway-status.sh'), count)

    def test_portal_build_error_is_specific(self):
        for text,reason in [(b'[UNRESOLVED_IMPORT] Could not resolve "../schemas/auth.json" from "src/scripts/auth-workspace.ts"', 'portal-schema'),
                            (b'npm error code EINTEGRITY','npm-integrity'), (b'npm error code EAI_AGAIN','npm-fetch')]:
            with patch.object(receiver,'stream_build',return_value=subprocess.CompletedProcess([],1,b'',text)), \
                    patch.object(receiver,'failure') as failure, self.assertRaises(RuntimeError):
                receiver.run('docker','build','--progress=plain')
            self.assertEqual(failure.call_args.args[-1],reason)
