import contextlib
import io
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch, Mock

import enable_novaverse_mail as mail
import owner
import owner_novaverse as site
import owner_receiver as receiver
import owner_sources
import upgrade_auth as auth


class AuthUpdate(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.r=Mock(ROOT=self.root,put=receiver.put,settings_clients=receiver.settings_clients,networks=receiver.networks)
        self.portal='11111111-2222-4333-8444-555555555555'
        self.client='22222222-2222-4333-8444-555555555555'
        self.initial='APP_KEY=unchanged\nINFRA_PORTAL_NOVA_ID_CLIENT_ID_FILE=/run/auth/portal-client-id\nINFRA_PORTAL_NOVA_ID_CLIENT_SECRET_FILE=/run/auth/portal-client-secret\n'
        self.path=self.root/'env/auth-api.env'
        receiver.put(self.path,self.initial)
        receiver.put(self.root/'installed.json','before')
        self.image='sha256:'+'1'*64
        self.marker=dict(images={'auth-api':self.image},sources={})

    def test_clients_merged_and_never_shared(self):
        current=self.initial+auth.SETTINGS+'='+self.client+'\n'
        with patch.object(site,'private',return_value=self.portal):
            final=auth.configuration(self.r,current,None)
            self.assertEqual(site.variables(final)[auth.SETTINGS],self.client+','+self.portal)
            with self.assertRaises(RuntimeError):
                auth.configuration(self.r,current,self.client)
            final=auth.configuration(self.r,self.initial,self.client)
            self.assertEqual(auth.configuration(self.r,final,self.client),final)
            self.assertEqual(site.variables(final)[auth.SETTINGS],self.portal)
            self.assertEqual(site.variables(final)[site.INBOX],self.client)
            self.assertNotIn('secret=',final)
            with self.assertRaises(RuntimeError):
                auth.configuration(self.r,final+auth.SETTINGS+'=broken\n',self.client)

    def test_transfer_separates_auth_snapshot_from_python_and_keys(self):
        class Pipe(io.BytesIO):
            def close(self):
                self.sent=self.getvalue()
                super().close()
        def fetch(self,source,path):
            path.write_bytes(b'context')
            return '.celestia/Dockerfile'
        pipe=Pipe()
        process=Mock(stdin=pipe)
        process.wait.return_value=0
        with patch.object(owner,'private',return_value=b'{"identity":"/fake"}'), \
             patch.object(owner.bootstrap,'owner_connection',return_value=contextlib.nullcontext(['ssh'])), \
             patch.object(owner_sources.Snapshots,'fetch',fetch), \
             patch.object(auth,'probe'), \
             patch('subprocess.Popen',return_value=contextlib.nullcontext(process)) as popen:
            auth.send(self.root,True)
        cmd=shlex.split(popen.call_args.args[0][-1])[-1]
        compile(cmd,'ssh','exec')
        prefix=Path(receiver.__file__).read_bytes()
        self.assertTrue(pipe.sent.startswith(prefix))
        size=pipe.sent.index(b'{"images":')
        compile(pipe.sent[len(prefix):size],'auth','exec')
        req=receiver.receive(io.BytesIO(pipe.sent[size:]),self.root)
        self.assertTrue(site.stock('auth-api',req['sources']['auth-api']))
        self.assertEqual(req['env'],{'auth-api':''})
        launch=dict(owner_sources.recipes('@celestia/auth'))['run-auth.sh']
        self.assertLess(launch.index(b'= migrate ]'),launch.index(b'infra:install-auth'))
        self.assertIn(b'php artisan migrate --database=',launch)

    def test_failed_migration_restores_env_container_and_marker(self):
        old=dict(Id='a'*64,Image='sha256:'+'b'*64,Mounts=[])
        self.r.run.return_value=''
        self.r.launch.side_effect=RuntimeError('migration')
        with patch.object(auth,'inspect',return_value=old),self.assertRaisesRegex(RuntimeError,'migration'):
            auth.swap(self.r,'192.0.2.1',old,{'restart':'always'},self.marker,b'before',self.initial,self.initial+'CHANGE=1\n')
        self.assertTrue(self.r.launch.call_args.kwargs['migrate'])
        self.assertEqual(self.path.read_text(),self.initial)
        self.assertEqual((self.root/'installed.json').read_text(),'before')
        self.r.run.assert_any_call('docker','start',old['Id'])
        self.r.wait_service.assert_called_once()
        self.r.run.assert_any_call('docker','update','--restart','always',old['Id'])

    def test_mail_upload_never_embeds_the_password_in_args(self):
        password='mailbox-app-password'
        with patch.object(owner,'private',return_value=b'{"identity":"/fake"}'), \
             patch.object(owner.bootstrap,'owner_connection',return_value=contextlib.nullcontext(['ssh'])), \
             patch.object(mail.getpass,'getpass',return_value=password), \
             patch.object(mail.subprocess,'run',return_value=Mock(returncode=0)) as run:
            mail.send(self.root,'inbox@epicnova.net')
        self.assertNotIn(password,str(run.call_args.args))
        self.assertIn(password.encode(),run.call_args.kwargs['input'])
        compile(shlex.split(run.call_args.args[0][-1])[-1],'mail','exec')
        mail.probe(self.r,'approved',dict(password=password))
        self.assertNotIn(password,str(self.r.run.call_args.args))
        self.assertNotIn('->send(',mail.PROBE)
        self.assertIn('->start()',mail.PROBE)
        self.assertIn('inbox:deliver-mail',mail.SERVICE)

    def test_mail_config_rejects_admin_and_rolls_back_timer_failure(self):
        for address in ['admin@epicnova.net','name@other.example','mail@epicnova.net\n','../bad@epicnova.net']:
            with self.assertRaises(RuntimeError):
                mail.mailbox(address)
        folder=self.root/'novaverse'
        folder.mkdir(mode=0o700)
        def run(*cmd):
            if cmd[1]=='enable':
                raise RuntimeError('timer')
        self.r.run.side_effect=run
        config=mail.mailbox('inbox@epicnova.net')
        with patch.object(mail,'SYSTEM',self.root),patch.object(mail.os,'chown'),\
             patch.object(mail.subprocess,'run'),self.assertRaisesRegex(RuntimeError,'timer'):
            mail.commit(self.r,folder,'test',config,{})
        self.assertFalse(list(folder.iterdir()))
        self.assertFalse(list(self.root.glob(mail.UNIT+'.*')))

    def test_queue_reports_aggregate_counts_only(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.r.run.return_value='[1,2,3]'
            mail.queue_status(self.r,'website')
            self.r.run.return_value='["private",0,0]'
            with self.assertRaises(RuntimeError):
                mail.queue_status(self.r,'website')
        self.assertIn('Pending replies: 1 | Pending team notices: 2 | Retry limit reached: 3',output.getvalue())
        self.assertNotIn('private',output.getvalue())
        self.assertNotIn('send(',mail.QUEUE)
