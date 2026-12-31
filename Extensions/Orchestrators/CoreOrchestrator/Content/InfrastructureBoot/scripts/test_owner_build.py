"""Server build path tests. Set OWNER_GIT_TEST=1 to fetch the pinned provider source."""
import io
import json
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import tarfile

import owner
import owner_build
import owner_images
import owner_launcher
import owner_receiver as receiver
import owner_sources


class BuildOnHost(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.umask,os.umask(0o077))
        self.root=Path(tmp.name).resolve()
        owner.init(self.root)
        self.spec=dict(celestia='b'*40,providers=owner_build.PROVIDER_REV)

    def test_owner_prefetch_before_native_build(self):
        recipe=(Path(__file__).resolve().parents[1]/'deploy/owner/owner.Dockerfile').read_bytes()
        prepared=owner_build.owner_builder(recipe)
        self.assertIn(b'cargo fetch --locked --target',prepared)
        self.assertLess(prepared.index(b'cargo fetch'),prepared.index(b'build-native-role.sh'))
        with self.assertRaises(ValueError):
            owner_build.owner_builder(b'FROM scratch')

    def test_missing_offline_crate_diagnostic(self):
        proc=Mock(returncode=1,stdout=b'',stderr=b'error: no matching package named `hyper` found')
        with patch.object(receiver.subprocess,'run',return_value=proc), patch.object(receiver,'failure') as report:
            with self.assertRaises(RuntimeError):
                receiver.run('docker','build')
            report.assert_called_once_with(('docker','build'),1,'cargo-offline')

    def test_pax_build_context_is_repeatable_and_detectable_on_stdin(self):
        for name in ('one','two'):
            with owner_sources.docker_context(self.root/name) as archive:
                item=tarfile.TarInfo('metadata')
                item.pax_headers={'comment':'a'*40}
                archive.addfile(item)
                owner_build.entry(archive,'Host/Dockerfile',b'FROM scratch\n')
        data=(self.root/'one').read_bytes()
        self.assertEqual(data[:3],bytes.fromhex('1f8b08'))
        self.assertEqual(data,(self.root/'two').read_bytes())
        with tarfile.open(self.root/'one') as archive:
            self.assertEqual(archive.extractfile('Host/Dockerfile').read(),b'FROM scratch\n')

    def test_select_build_without_digest_input(self):
        ui=Mock()
        ui.choose.return_value='build'
        with patch.object(owner_build,'revision',return_value=self.spec['celestia']), patch.object(owner_build,'check'):
            self.assertTrue(owner_images.review(ui,self.root,owner_launcher.save_settings))
        ui.field.assert_not_called()
        config=json.loads((self.root/'owner.json').read_bytes())
        self.assertEqual(config['server_build'],self.spec)
        self.assertFalse(any(config['images'].values()))

    def test_transport(self):
        images=dict.fromkeys(owner.CORE,'')
        streams={role:role.encode() for role in owner_build.ROLES}
        builds={k:dict(length=len(v),digest=hashlib.sha256(v).hexdigest()) for k,v in streams.items()}
        request=dict(images=images,sources={},env=images,native_roles=True,server_build=self.spec,archives={},builds=builds)
        data=json.dumps(request).encode()+b'\n'+b''.join(streams.values())
        with self.assertRaisesRegex(RuntimeError,'changed'):
            receiver.receive(io.BytesIO(data[:-1]+b'!'),self.root)
        other=self.root/'inputs'
        other.mkdir()
        receiver.receive(io.BytesIO(data),other)
        def run(*cmd,**kwargs):
            if cmd[:2]==('docker','build'):
                b=kwargs['stdin'].read()
                Path(cmd[cmd.index('--iidfile')+1]).write_text('sha256:'+hashlib.sha256(b).hexdigest())
                return ''
            self.assertEqual(cmd[:3],('docker','image','inspect'))
            return json.dumps(dict(Entrypoint=['/start'],Healthcheck=dict(Test=['CMD','/probe'])))
        with patch.object(receiver,'ROOT',self.root), patch.object(receiver,'run',side_effect=run):
            actual=receiver.build(request,other)
        self.assertEqual(set(actual),set(owner.CORE))
        self.assertEqual(len(set(actual.values())),6)
        self.assertEqual(len({actual[k] for k in owner.NATIVE}),1)

    def test_private_zones_and_credentials(self):
        (self.root/'native/vault').mkdir(parents=True)
        req=dict(env={'auth-api':'REDIS_PASSWORD='+'a'*43},sources={'auth-api':{'domain':'auth.api.epicnova.net'}},
                 dashboard_zones={'internal.example.net':{'network':'internal'},'example.net':{'network':'first'}})
        with patch.object(receiver,'ROOT',self.root),patch.object(os,'chown'):
            receiver.generated_services(req)
            before=(self.root/'secrets/coredns/redis-password').read_bytes()
            receiver.generated_services(req)
            self.assertTrue(before==(self.root/'secrets/coredns/redis-password').read_bytes())
        conf=(self.root/'secrets/coredns/Corefile').read_text()
        self.assertNotIn('internal.example.net',conf)
        self.assertIn('nova_postgres example.net',conf)
        self.assertNotIn(before.decode(),conf)

    @unittest.skipUnless(os.getenv('OWNER_GIT_TEST')=='1','requires provider Git checkout access')
    def test_actual_committed_inputs(self):
        spec=dict(celestia=owner_build.revision(),providers=owner_build.PROVIDER_REV)
        plan=json.loads((self.root/'owner.infraboot').read_bytes())
        (self.root/"env/portfolio-api.env").write_bytes(b"")
        owner_build.prepare(self.root,plan,owner.private)
        self.assertTrue((self.root/"env/portfolio-api.env").read_bytes().startswith(b"APP_KEY=base64:"))
        self.assertEqual(len(owner.owner_providers.release(self.root,owner.private)[3]),2)
        config=json.loads((self.root/'owner.json').read_bytes())
        config.update(identity='/tmp/test-sk',server_build=spec)
        (self.root/'owner.json').write_text(json.dumps(config))
        for node in plan['nodes']:
            if node['id']=='studio-web':
                node['source']['enabled']=False
            if node['id'] in ('everything-gorgeous-api','portfolio-api','portfolio-web'):
                node['source']['domain']=node['id']+'.example.test'
        _,_,req=owner.collect(self.root,plan)
        labels={'gateway','network-portal','novaverse','document-center',
                'everything-gorgeous-api','portfolio-api','portfolio-web'}
        self.assertEqual(set(receiver.edge_plan(req)),labels)
        mounts=' '.join(receiver.trust_args(req))
        self.assertEqual(mounts.count('readonly'),2)
        self.assertIn('NODE_EXTRA_CA_CERTS=',mounts)
        self.assertIn('SSL_CERT_FILE=',mounts)
        self.assertNotIn('.key',mounts)
        with self.assertRaisesRegex(Exception,'Invalid KeyForge TLS assignment'):
            receiver.edge_plan(dict(req,internal_tls={'gateway':'other.example.test'}))
        edge=self.root/'secrets/edge'
        edge.mkdir(exist_ok=True)
        (edge/'gateway.crt').write_text('supplied')
        with self.assertRaisesRegex(ValueError,'edge/gateway.key'):
            owner.collect(self.root,plan)
        (edge/'gateway.key').write_text('supplied')
        self.assertEqual(set(receiver.edge_plan(owner.collect(self.root,plan)[2])),labels-{'gateway'})
        builds=owner_build.contexts(spec,self.root,owner_sources.Snapshots(self.root))
        for role in builds:
            with (self.root/('build-'+role)).open('rb') as stream:
                self.assertEqual(stream.read(3),bytes.fromhex('1f8b08'),role)
            with tarfile.open(self.root/('build-'+role)) as archive:
                name='Host/Dockerfile' if role=='provider-host' else 'Dockerfile'
                self.assertIn(b'FROM ',archive.extractfile(name).read())
                self.assertFalse(any(Path(m.name).name.startswith('.env') or m.name.endswith('.key') for m in archive))
                if role=='owner':
                    recipe=archive.extractfile(name).read()
                    gateway='Extensions/Services/Infrastructure/NovaGatewayService/Source/Rust/'
                    self.assertIn(gateway+'Cargo.lock',archive.getnames())
                    self.assertIn(b'--manifest-path '+gateway.encode()+b'Cargo.toml',recipe)
                    self.assertEqual(recipe.count(b'cargo fetch --locked'),1)
                    self.assertLess(recipe.index(b'COPY . .'),recipe.index(b'cargo fetch'))
                    self.assertLess(recipe.index(b'cargo fetch'),recipe.index(b'RUN mkdir /work'))
                    self.assertIn('owner_runtime.py',archive.getnames())
                    self.assertIn('Extensions/Core/KeyForge/Source/CertificateStore.cpp',archive.getnames())
