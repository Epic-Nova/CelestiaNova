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
        output=b"[UNRESOLVED_IMPORT] Could not resolve '../../../../Legal/CHANGELOG.md?raw'"
        with patch.object(receiver,'stream_build',return_value=subprocess.CompletedProcess([],1,b'',output)), \
                patch.object(receiver,'failure') as failure:
            with self.assertRaises(RuntimeError):
                receiver.run('docker','build','--progress=plain')
            self.assertEqual(failure.call_args.args[-1],'asset-import')
