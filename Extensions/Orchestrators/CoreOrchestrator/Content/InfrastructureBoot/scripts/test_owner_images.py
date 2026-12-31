import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import owner
import owner_images
import owner_launcher as app
import owner_receiver as receiver


class ImageReview(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.addCleanup(os.umask,os.umask(0o077))
        owner.init(self.root)
        self.config=self.root/'owner.json'
        self.file=self.root/'approved-images.json'
        self.pin='registry.example.org/team/owner@sha256:'+'1'*64
        self.ui=Mock(notes=[])

    def test_partial_approval_and_restart_preserve_prior_choices(self):
        self.ui.choose.side_effect=['native','vpn']
        self.ui.field.return_value=self.pin
        self.assertFalse(owner_images.review(self.ui,self.root,app.save_settings))
        data=json.loads(self.config.read_bytes())
        self.assertEqual(self.config.stat().st_mode & 0o777,0o600)
        self.assertEqual(set(owner_images.missing(data['images'])),set(owner.CORE)-set(owner.NATIVE))
        refs={role:'registry.example.org/'+role+'@sha256:'+'a'*64 for role in owner.CORE}
        self.file.write_text(json.dumps({'images':refs}))
        self.ui.choose.side_effect=['import']
        self.ui.field.return_value=str(self.file)
        self.assertTrue(owner_images.review(self.ui,self.root,app.save_settings))
        after=json.loads(self.config.read_bytes())
        self.assertEqual(after['images']['keyforge'],self.pin)
        self.assertEqual(after['images']['redis'],refs['redis'])
        self.assertEqual(after['identity'],data['identity'])

    def test_reject_ambiguous_and_unsafe_input(self):
        for raw in ['{"images":{},"images":{}}','{"images":{"redis":"redis:latest"}}',
                    json.dumps({'images':{'not-a-role':self.pin}}),
                    json.dumps({'images':{'redis':self.pin},'identity':'overwrite'})]:
            self.file.write_text(raw)
            with self.assertRaises(ValueError):
                owner_images.manifest(self.file)
        self.file.unlink()
        self.file.symlink_to(self.config)
        with self.assertRaises(OSError):
            owner_images.manifest(self.file)

    def test_cancel_never_commits_images(self):
        before=self.config.read_bytes()
        self.ui.choose.return_value='native'
        self.ui.field.return_value=self.pin
        self.ui.confirm.side_effect=app.Cancelled()
        with self.assertRaises(app.Cancelled):
            owner_images.review(self.ui,self.root,app.save_settings)
        self.assertEqual(before,self.config.read_bytes())

    def test_no_role_or_ca_key_cross_mount(self):
        for role,(extension,*flags) in receiver.ROLES.items():
            args=[]
            cmd=receiver.role_args(role,args,dict(sources={'auth-api':{'domain':'auth.example.org'}}))
            self.assertEqual(cmd[2],extension)
            self.assertIn('--read-only',args)
            self.assertNotIn('-p',args)
            self.assertNotIn('docker.sock',str(args))
            self.assertNotIn('/vault',str(args))
            self.assertNotIn('/pki',str(args))
            if role!='gateway':
                self.assertIn('/native/'+role+',dst=/run/owner,readonly',str(args))

    def test_vpn_only_stops_before_lockdown(self):
        profile=self.root/'owner.conf'
        def prepare(*args):
            self.assertEqual(args[1],'prepare')
            profile.write_text('fixture')
        view=self.ui
        from contextlib import nullcontext
        view.busy.side_effect=lambda *_: nullcontext()
        view.choose.side_effect=['vpn','n']
        view.field.return_value='root'
        draft=self.root/'owner.infraboot'
        with patch.object(app,'ui',view), patch.object(app.sys.stdin,'isatty',return_value=True), \
             patch.object(app,'selected',return_value=(draft.read_bytes(),json.loads(draft.read_bytes()))), \
             patch.object(app,'credentials',return_value=('key','host','pin','8.8.8.8')), \
             patch.object(owner.bootstrap,'pin',return_value='pin'), patch.object(owner.bootstrap,'fingerprint'), \
             patch.object(app,'probe',return_value='prepared'), patch.object(app,'run',side_effect=prepare) as run, \
             patch.object(app,'preflight',side_effect=AssertionError), patch.object(app,'check_sources',side_effect=AssertionError):
            app.setup(self.root,draft)
        run.assert_called_once()
