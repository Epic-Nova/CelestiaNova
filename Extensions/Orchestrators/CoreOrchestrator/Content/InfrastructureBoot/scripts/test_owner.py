import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import owner
import owner_receiver as receiver
import owner_sources as sources
from test_owner_providers import provider_fixture

BASE=Path(__file__).resolve().parents[1]


def plan():
    return json.loads((BASE/'examples/ubuntu22-owner.infraboot').read_text())


class TestOwner(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        mask=os.umask(0o077)
        self.addCleanup(os.umask,mask)

    def test_workspace_does_not_override_edits_or_send_partial_plan(self):
        owner.init(self.root)
        env=self.root/'env/novaverse.env'
        env.write_text('APP_KEY=isolated\n')
        owner.init(self.root)
        self.assertEqual(env.read_text(),'APP_KEY=isolated\n')
        self.assertEqual(env.stat().st_mode&0o777,0o600)
        self.assertNotIn('isolated',(self.root/'owner.infraboot').read_text())
        result=subprocess.run(['node',BASE/'scripts/control.mjs',self.root,'apply',self.root/'owner.infraboot','owner'],capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn(b'Complete the plan first',result.stderr)
        self.assertNotIn(b'isolated',result.stderr)
        with self.assertRaises(ValueError):
            owner.collect(self.root,plan())

    def test_private_dotenv(self):
        bad=self.root/'bad.env'
        bad.write_text('PASSWORD=example\n')
        bad.chmod(0o644)
        with self.assertRaises(ValueError):
            owner.private(self.root,'bad.env')
        bad.chmod(0o600)
        (self.root/'evil').symlink_to(bad)
        with self.assertRaises(ValueError):
            owner.private(self.root,'evil')
        for raw in [b'MALFORMED\n',b'REPEATED=1\nREPEATED=2',b'APP_DEBUG=1',b'PASSWORD=',b'INHERIT']:
            with self.assertRaises(ValueError):
                owner.environment(raw,'fixture')
        self.assertEqual(owner.environment(b'VALUE=$(noop)','fixture'),'VALUE=$(noop)')

    def test_laravel_keyforge_projection_never_rotates_on_retry(self):
        with self.assertRaises(ValueError):
            owner.environment(b'APP_KEY=bad','novaverse',vault_key=True)
        vault=self.root/'native/vault'
        vault.mkdir(mode=0o700,parents=True)
        env=self.root/'env/novaverse.env'
        env.parent.mkdir()
        target=vault/'keyforge_content-novaverse-owner-app-key'
        assignment=dict(ref='keyforge://novaverse/APP_KEY',policy='existing')
        req=dict(native_roles=True,app_keys={'novaverse':assignment},
                 env={'novaverse':owner.environment(b'APP_KEY=\n','novaverse',vault_key=True)},
                 sources={'novaverse':{'dockerfile':'@celestia/laravel'}})
        with patch.object(receiver,'ROOT',self.root), patch.object(receiver,'KEYFORGE_UID',os.geteuid()), \
                patch.object(os,'fchown'):
            with self.assertRaises(RuntimeError):
                receiver.resolve_app_keys(req)
            self.assertFalse(target.exists() or env.exists())
            assignment['policy']='create'
            receiver.resolve_app_keys(req)
            key=target.read_bytes()
            self.assertEqual(len(key),51)
            self.assertEqual(len(base64.b64decode(key[7:],validate=True)),32)
            self.assertEqual(target.stat().st_mode & 0o777,0o600)
            self.assertEqual(env.read_bytes(),b'APP_KEY='+key+b'\n')
            self.assertNotIn(key.decode(),json.dumps(req))
            for policy in ('existing','create'):
                assignment['policy']=policy
                receiver.resolve_app_keys(req)
                self.assertEqual(target.read_bytes(),key)
            req['env']['novaverse']='APP_KEY=conflict\n'
            with self.assertRaisesRegex(RuntimeError,'Conflicting'):
                receiver.resolve_app_keys(req)
            self.assertEqual(target.read_bytes(),key)
            self.assertEqual(env.read_bytes(),b'APP_KEY='+key+b'\n')
            req['env']['novaverse']='APP_KEY=\n'
            target.chmod(0o644)
            with self.assertRaises(RuntimeError):
                receiver.resolve_app_keys(req)
            target.unlink()
            target.symlink_to(env)
            with self.assertRaises(OSError):
                receiver.resolve_app_keys(req)
            self.assertEqual(env.read_bytes(),b'APP_KEY='+key+b'\n')

    def test_runtime_settings_reach_the_container_only(self):
        req=dict(attempt='test',sources={},runtime={'redis':dict(cpu_shares=256,restart='always')})
        calls=[]
        def run(*cmd,**kwargs):
            calls.append(cmd)
            return '0'
        with patch.object(receiver,'ROOT',self.root),patch.object(receiver,'run',side_effect=run), \
                patch.object(receiver,'wait_service'):
            receiver.launch('redis','immutable','192.0.2.1',req)
            create=next(c for c in calls if c[:2]==('docker','create'))
            self.assertEqual(create[create.index('--cpu-shares')+1],'256')
            self.assertEqual(create[create.index('--restart')+1],'always')
            req['runtime']['redis']['cpu_shares']=True
            with self.assertRaises(RuntimeError):
                receiver.launch('redis','immutable','192.0.2.1',req)

    def test_no_secret_or_substitution_in_build_context(self):
        repo=self.root/'repo'
        repo.mkdir()
        def git(*args):
            return sources.git(*args,directory=repo)
        git('init','-q')
        for f in ['.env','.env.production','.npmrc','auth.json','server.key','Dockerfile','public.html']:
            (repo/f).write_text('example')
        git('add','-f','.')
        git('-c','user.name=User','-c','user.email=git@example.test','commit','-qm','site')
        rev=git('rev-parse','HEAD').decode().strip()
        (repo/'.git/FETCH_HEAD').write_text(rev+'\n')
        src=dict(context='.',ref=rev,dockerfile='Dockerfile')
        out=self.root/'build.tar'
        sources.context(repo,src,out)
        with tarfile.open(out) as tf:
            self.assertEqual(set(tf.getnames()),{'Dockerfile','public.html'})
        with self.assertRaises(ValueError):
            sources.context(repo,dict(src,ref='0'*40),out)
        auth=dict(sources.recipes('@celestia/auth'))
        self.assertTrue(auth['run-auth.sh'].rstrip().endswith(b'exit 0'))
        self.assertIn(b'CELESTIA_AUTH_REPLICA',auth['run-auth.sh'])
        self.assertNotIn(b'--from=auth_runtime',auth['Dockerfile'])
        self.assertIn(b'COPY .celestia/entrypoint.sh',auth['Dockerfile'])

    def test_portal_schema_imports_checked_after_filtering(self):
        repo = self.root/'portal'
        src = repo/sources.PORTAL_SRC
        (src/'scripts').mkdir(parents=True)
        (src/'schemas').mkdir()
        def git(*args):
            return sources.git(*args, directory=repo)
        git('init','-q')
        (repo/'auth.json').write_text('private')
        for name in ('auth.json','auth-workspace.json'):
            (src/'schemas'/name).write_text('{}')
            (src/'scripts/entry.ts').write_text(f'import view from "../schemas/{name}";')
            git('add','-f','.')
            git('-c','user.name=User','-c','user.email=git@example.test','commit','-qm',name)
            rev = git('rev-parse','HEAD').decode().strip()
            (repo/'.git/FETCH_HEAD').write_text(rev+'\n')
            spec = dict(context='.',ref=rev,dockerfile='@celestia/portal')
            out = self.root/(name+'.tar.gz')
            if name == 'auth.json':
                with self.assertRaises(sources.BuildInputError):
                    sources.context(repo,spec,out)
            else:
                sources.context(repo,spec,out)
                with tarfile.open(out) as tf:
                    self.assertIn(sources.PORTAL_SRC+'schemas/'+name,tf.getnames())
                    self.assertFalse(any(Path(p).name=='auth.json' for p in tf.getnames()))

    def test_portal_https_build(self):
        req=dict(images={},archives={'network-portal':{'recipe':'.celestia/Dockerfile'}},
                 sources={'network-portal':{'domain':'dashboard.example.org'}})
        with patch.object(receiver,'build_image') as image:
            receiver.build(req,self.root)
            self.assertEqual(image.call_args.args[-1],['--build-arg','PORTAL_HOST=dashboard.example.org'])
            req['sources']['network-portal']['domain']='*.example.org'
            with self.assertRaises(RuntimeError):
                receiver.build(req,self.root)
            image.assert_called_once()

    def test_bindings_and_private_dashboard(self):
        docs={n['id']:n['source'] for n in plan()['nodes'] if 'source' in n}
        for name,value in docs.items():
            value['domain']=value['domain'] or name+'.example.test'
            value['port']=value['port'] or '8080'
        cfg=receiver.proxy_config({'sources':docs},'192.0.2.34')
        for header in ('Host','Port'):
            self.assertIn('proxy_set_header X-Forwarded-'+header+' "";',cfg)
        for block in cfg.split('server {'):
            if 'network-portal.' in block or docs['network-portal']['domain'] in block:
                self.assertIn('listen 10.77.240.1:443',block)
                self.assertNotIn('192.0.2.34',block)
        self.assertEqual(cfg.count('proxy_pass http://172.30.242.10:4321;'),1)
        self.assertIn('allow 10.77.240.2;',cfg)
        self.assertIn('allow 172.30.242.10;',cfg)
        self.assertIn('proxy_ssl_verify on;',cfg)
        self.assertIn('proxy_ssl_protocols TLSv1.3;\nproxy_ssl_server_name on;',cfg)
        self.assertIn('proxy_pass https://172.30.240.17:443;',cfg)
        self.assertEqual(receiver.networks('network-portal'),[('portal','172.30.242.10')])

    def test_full_manifest_with_nonce_credentials(self):
        owner.init(self.root)
        provider_fixture(self.root)
        p=plan()
        for node in p["nodes"]:
            if node["id"] in {"portfolio-web","portfolio-api","studio-web"}:
                node["source"]["enabled"]=False
            if node["id"]=="everything-gorgeous-api":
                node["source"]["domain"]="api.example.test"
        owner.validate(self.root,p,True)
        settings=json.loads((self.root/'owner.json').read_text())
        settings["images"]={n:"registry.test/"+n+"@sha256:"+"a"*64 for n in owner.CORE}
        settings["identity"]="/home/owner/.ssh/sk"
        (self.root/'owner.json').write_text(json.dumps(settings))
        for path in (self.root/'env').glob('*.env'):
            path.write_text(path.read_text().replace('APP_KEY=\n','APP_KEY=synthetic\n').replace('REDIS_PASSWORD=\n','REDIS_PASSWORD=test-only\n'))
        for target in ('gateway','network-portal','novaverse','document-center','everything-gorgeous-api'):
            for ext in ('.crt','.key'):
                (self.root/'secrets/edge'/(target+ext)).write_text('local-only')
        # The shared runtime provisions signing and mesh material on the host.
        shared = dict(settings['images'])
        shared.update(dict.fromkeys(owner.NATIVE,shared['celestia']))
        (self.root/'owner.json').write_text(json.dumps(dict(settings,images=shared)))
        _,_,native = owner.collect(self.root,p)
        self.assertTrue(native['native_roles'])
        self.assertIn('INFRA_KEYFORGE_AUTHORITY_URL=https://keyforge.internal:8070',native['env']['auth-api'])
        self.assertNotIn('auth-api/infra_auth_jwk',native['files'])
        self.assertNotIn('gateway/client-key.pem',native['files'])
        selected=json.loads(json.dumps(p))
        nodes={n['id']:n for n in selected['nodes']}
        nodes['novaverse'].update(configuration_depth='advanced',app_key_ref='keyforge://novaverse/APP_KEY',
                                  app_key_policy='create')
        nodes['gateway'].update(configuration_depth='advanced',runtime={'cpu_shares':2048})
        nodes['redis']['configuration_depth']='minimal'
        old=self.root/'env/novaverse.env'
        old.write_text('APP_KEY=\n')
        owner.validate(self.root,selected,True)
        _,_,active=owner.collect(self.root,selected)
        self.assertEqual(active['configuration_depths']['mariadb'],'auto')
        self.assertEqual(active['configuration_depths']['gateway'],'advanced')
        self.assertEqual(active['runtime']['redis'],dict(cpu_shares=256,restart='unless-stopped'))
        self.assertEqual(active['runtime']['gateway']['cpu_shares'],2048)
        self.assertEqual(active['app_keys']['novaverse'],dict(ref='keyforge://novaverse/APP_KEY',policy='create'))
        self.assertEqual(active['env']['novaverse'],'APP_KEY=\n')
        old.write_text('APP_KEY=synthetic\n')
        (self.root/'owner.json').write_text(json.dumps(settings))
        for name in owner.AUTH_FILES:
            (self.root/'secrets/auth-api'/name).write_text('test-only')
        (self.root/'secrets/auth-api/infra_workload_verifier').write_text("a"*43)
        (self.root/'secrets/auth-api/infra_portal_client_id').write_text("00000000-0000-0000-0000-000000000001")
        for field in ('client-key.pem','client.pem','ca.pem'):
            (self.root/'secrets/gateway'/field).write_text("test-only")
        with self.assertRaisesRegex(ValueError,'portal client secret'):
            owner.collect(self.root,p)
        (self.root/'secrets/auth-api/infra_portal_client_secret').write_text('p'*43)
        _,_,settings=owner.collect(self.root,p)
        self.assertEqual(len(settings['sources']),5)
        self.assertEqual(settings['files']['network-portal/client-secret'],settings['files']['auth-api/infra_portal_client_secret'])
        self.assertNotIn('synthetic',json.dumps(p))
        self.assertEqual(receiver.networks('celestia')[-1][1],'172.30.241.13')
        compile(owner.owner_databases.install_payload(),'<setup>','exec')

        # A Finder-created file is neither a credential nor a reason to block
        # a deployment. A regular credential with this mode would be rejected.
        folder = self.root/'secrets/auth-api'
        metadata = folder/'.DS_Store'
        metadata.write_bytes(b'local Finder data')
        metadata.chmod(0o644)
        with patch.object(owner, 'private', wraps=owner.private) as read:
            self.assertEqual(owner.collect(self.root, p)[2], settings)
        self.assertFalse(any(Path(call.args[1]).name == metadata.name for call in read.call_args_list))
        metadata.unlink()
        for name in ('.DS_Store.extra', '.ds_store', '.env'):
            hidden = folder/name
            hidden.write_text('fixture')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Only named secret files'):
                owner.collect(self.root, p)
            hidden.unlink()
        metadata.symlink_to(folder/'infra_auth_jwk')
        with self.assertRaisesRegex(ValueError, 'Only named secret files'):
            owner.collect(self.root, p)

    def test_wire_data_detects_corruption(self):
        raw=b'git'
        one={'length':len(raw),'digest':hashlib.sha256(raw).hexdigest()}
        req={'archives':{'studio-web':one},'sources':{'studio-web':{}},'env':{'studio-web':''},'images':{}}
        header=json.dumps(req).encode()+b'\n'
        for data in [b'gi',b'got',raw+b'!']:
            with tempfile.TemporaryDirectory() as work,self.assertRaises(RuntimeError):
                receiver.receive(io.BytesIO(header+data),Path(work))
        self.assertEqual(receiver.receive(io.BytesIO(header+raw),self.root),req)

    def test_docker_roles_and_private_mounts(self):
        req={'attempt':'test','sources':{'auth-api':{'port':'8080','domain':'auth.example.test'},
                                        'network-portal':{'port':'4321','domain':'admin.example.test'}}}
        with patch.object(receiver,'ROOT',self.root),patch.object(receiver,'wait_service'),patch.object(receiver,'run',return_value='0') as run:
            for name,migration in [('auth-api',True),('auth-api',False),('network-portal',False),('stalwart',False),('coredns',False)]:
                run.reset_mock()
                receiver.launch(name,'test','192.0.2.34',req,migration)
                cmd=next(c.args for c in run.call_args_list if c.args[:2]==('docker','create'))
                self.assertNotIn('--privileged',cmd)
                if name in ('network-portal','auth-api'):
                    self.assertNotIn('-p',cmd)
                if name=='network-portal':
                    self.assertIn('cn-portal',cmd)
                    self.assertNotIn('cn-data',cmd)
                if name=='auth-api':
                    self.assertIn('172.30.240.10',cmd)
                    self.assertIn('auth.example.test:172.30.240.17',cmd)
                    self.assertIn(str(self.root/'secrets/provider-input')+':/run/provider-input:ro',cmd)
                    self.assertEqual('-migration.env' in ' '.join(cmd),migration)
                    self.assertIn('CELESTIA_AUTH_REPLICA='+('0' if migration else '1'),cmd)
                if name=='stalwart':
                    self.assertNotIn('192.0.2.34:443:443/tcp',cmd)
                if name=='coredns':
                    self.assertIn('192.0.2.34:53:53/udp',cmd)


if __name__=='__main__':
    unittest.main()
