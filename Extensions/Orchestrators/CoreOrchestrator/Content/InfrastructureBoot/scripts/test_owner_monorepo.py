"""Use real Git trees. Only the network boundary and terminal confirmations are replaced."""
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import owner
import owner_launcher as launcher
import owner_receiver as receiver
import owner_sources as sources


class Portfolio(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.path=self.root/'owner.infraboot'
        self.template=json.loads((launcher.HERE.parent/'examples/ubuntu22-owner.infraboot').read_text())
        self.apps=launcher.enabled(self.template)
        self.api,self.web=self.apps['portfolio-api'],self.apps['portfolio-web']
        self.path.write_text(json.dumps(self.template))
        self.path.chmod(0o600)

    def test_tree_links_and_legacy_drafts_pin_once(self):
        for case in ('preset','tree','legacy','legacy-tree'):
            draft=json.loads(json.dumps(self.template))
            for name in ('portfolio-api','portfolio-web'):
                app=launcher.enabled(draft)[name]
                if case in ('tree','legacy-tree'):
                    app.update(repository='https://github.com/Epgenix/Portfolio/tree/master/'+app['context'],context='.')
                if case=='legacy-tree':
                    app.update(dockerfile='Dockerfile',port='')
                if case=='legacy':
                    app.update(repository='',context='.',dockerfile='Dockerfile',port='')
            self.path.write_text(json.dumps(draft))
            with self.subTest(case=case), patch('builtins.input',return_value='j'), \
                    patch.object(sources,'git',return_value=b'b'*40+b'\trefs/heads/master\n') as lookup:
                launcher.pin_git(self.root,self.path)
                launcher.pin_git(self.root,self.path)
                lookup.assert_called_once_with('ls-remote','--exit-code',self.api['repository'],'refs/heads/master')
                updated=launcher.enabled(json.loads(self.path.read_bytes()))
                for name in ('portfolio-api','portfolio-web'):
                    self.assertEqual(updated[name],dict(self.apps[name],ref='b'*40))
                self.assertEqual(updated['auth-api'],self.apps['auth-api'])
                self.assertEqual(self.path.stat().st_mode & 0o777,0o600)

    def test_cancel_conflict_and_wrong_branch_leave_no_partial_pins(self):
        original=self.path.read_bytes()
        with patch('builtins.input',side_effect=['j','n']),patch.object(sources,'head',return_value='f'*40):
            with self.assertRaises(launcher.Cancelled):
                launcher.pin_git(self.root,self.path)
        self.assertEqual(self.path.read_bytes(),original)
        with patch('builtins.input',return_value='j'),patch.object(sources,'git',return_value=b'a'*40+b'\tHEAD\n'):
            with self.assertRaises(launcher.SetupError):
                launcher.pin_git(self.root,self.path)
        self.assertEqual(self.path.read_bytes(),original)
        def concurrent_edit(*_):
            self.path.write_bytes(original+b'\n')
            return 'a'*40
        with patch('builtins.input',return_value='j'),patch.object(sources,'head',side_effect=concurrent_edit):
            with self.assertRaises(launcher.SetupError):
                launcher.pin_git(self.root,self.path)
        self.assertEqual(self.path.read_bytes(),original+b'\n')

    def test_explicit_revision_link_uses_no_remote_and_preserves_a_sibling_pin(self):
        self.api.update(ref='1'*40)
        self.web.update(repository='https://github.com/example/site/tree/'+'2'*40+'/apps/website')
        self.path.write_text(json.dumps(self.template))
        with patch('builtins.input',return_value='j'),patch.object(sources,'git') as git:
            self.assertEqual(launcher.cli([str(self.root),'--pin-git',str(self.path)]),0)
            git.assert_not_called()
        saved=launcher.enabled(json.loads(self.path.read_bytes()))
        self.assertEqual(saved['portfolio-api'],self.api)
        self.assertEqual(saved['portfolio-web'],dict(self.web,repository='https://github.com/example/site.git',
                                                    ref='2'*40,context='apps/website'))

    def test_isolated_snapshots(self):
        fixture=self.root/'source'
        fixture.mkdir()
        git=sources.git
        git('init','-q',directory=fixture)
        for file in ('Backend/composer.json','Backend/public/index.php','Backend/artisan','Backend/.env',
                     'Frontend/package.json','Frontend/package-lock.json','Frontend/src/pages/index.astro',
                     'Frontend/.env.production','Frontend/.npmrc','private-at-root'):
            path=fixture/file
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('fixture')
        def commit():
            git('add','-f','.',directory=fixture)
            git('-c','user.name=Local','-c','user.email=local@example.test','commit','-qm','fixture',directory=fixture)
            return git('rev-parse','HEAD',directory=fixture).decode().strip()
        rev=commit()
        self.api['ref']=self.web['ref']=rev
        (fixture/'Frontend/package.json').write_text('revision two')
        newer=commit()
        fetched=[]
        def local(*args,directory):
            if args[0]=='fetch':
                fetched.append(args[-1])
                return subprocess.check_output(['git','fetch','--quiet','--no-tags','--depth=1',fixture,args[-1]],cwd=directory)
            return git(*args,directory=directory)
        snaps=sources.Snapshots(self.root)
        with patch.object(sources,'git',side_effect=local):
            for app,name in ((self.web,'web'),(self.api,'api')):
                recipe=snaps.fetch(app,self.root/name,api_domain='api.example.test')
                self.assertEqual(recipe,'.celestia/Dockerfile')
            self.assertEqual(fetched,[rev])
            with tarfile.open(self.root/'api') as api, tarfile.open(self.root/'web') as web:
                self.assertEqual(set(api.getnames()),{'composer.json','public/index.php','artisan',
                                 '.celestia/Dockerfile','.celestia/nginx.conf','.celestia/supervisor.conf'})
                self.assertEqual(set(web.getnames()),{'package.json','package-lock.json','src/pages/index.astro',
                                 '.celestia/Dockerfile','.celestia/astro-nginx.conf'})
                self.assertEqual(web.extractfile('package.json').read(),b'fixture')
                self.assertIn(b'PUBLIC_API_URL=https://api.example.test',web.extractfile(recipe).read())
                self.assertNotIn(b'PUBLIC_API_URL',api.extractfile(recipe).read())
            for folder in ('Backend','../Backend','/Frontend','Frontend/package.json','frontend','Frontend:../'):
                with self.subTest(folder=folder),self.assertRaises(ValueError):
                    snaps.fetch(dict(self.web,context=folder),self.root/'bad')
            with self.assertRaisesRegex(sources.BuildInputError,'package-lock.json'):
                snaps.fetch(dict(self.web,context='Backend'),self.root/'bad')
            snaps.fetch(dict(self.web,ref=newer),self.root/'other')
            self.assertEqual(fetched,[rev,newer])
            with tarfile.open(self.root/'other') as other:
                self.assertEqual(other.extractfile('package.json').read(),b'revision two')

    def test_laravel_needs_its_own_environment(self):
        owner.init(self.root,create_plan=False,draft=self.template)
        api=(self.root/self.api['env_file']).read_bytes()
        self.assertIn(b'APP_KEY=',api)
        self.assertNotIn(b'APP_KEY=',(self.root/self.web['env_file']).read_bytes())
        with self.assertRaises(ValueError):
            owner.environment(api,'portfolio-api',self.api['dockerfile'])
        self.assertEqual(owner.environment(b'CUSTOM=ok','portfolio-api','Dockerfile'),'CUSTOM=ok')
        with self.assertRaises(ValueError):
            dict(sources.recipes('@celestia/astro','example.test\nRUN false'))

    def test_runtime_keeps_database_on_backend_and_passes_public_origin(self):
        self.api.update(domain='api.example.test')
        self.web.update(domain='example.test')
        req={'attempt':'fixture','sources':self.apps}
        self.assertLess(receiver.START_ORDER.index('portfolio-api'),receiver.START_ORDER.index('portfolio-web'))
        with patch.object(receiver,'ROOT',self.root),patch.object(receiver,'wait_service'), \
                patch.object(receiver,'run',return_value='0') as command:
            receiver.launch('portfolio-api','api','192.0.2.1',req,migrate=True)
            receiver.launch('portfolio-web','web','192.0.2.1',req)
            migration,web=[call.args for call in command.call_args_list if call.args[:2]==('docker','create')]
        self.assertIn('cn-data',migration)
        self.assertIn('migrate',migration)
        self.assertIn(str(self.root/'db/portfolio-api-migration.env'),migration)
        self.assertIn('cn-web',web)
        self.assertNotIn('cn-data',web)
        self.assertNotIn(str(self.root/'db/portfolio-api.env'),web)
        self.assertIn('PUBLIC_API_URL=https://api.example.test',web)
        self.assertIn(str(self.root/'env/portfolio-web.env'),web)
