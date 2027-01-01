import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import enable_services
import owner_services as builder
import service_runtime as runtime


class ServiceImages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for key, val in [('UID',os.geteuid()), ('ROOT',self.root), ('OWNER',self.root/'installed.json'),
                         ('LIB',Path(__file__).resolve().parent)]:
            stub = patch.object(builder,key,val)
            stub.start()
            self.addCleanup(stub.stop)
        builder.save(builder.OWNER, dict(initial_account='owner'))
        for folder in ('queue','packages','work'):
            (self.root/folder).mkdir()
        self.extension = 'novagameserverservice'
        self.release = self.root/'releases'/self.extension
        self.manifest = self.release/'SHA256SUMS'
        self.tree = {'bin/CelestiaNova':b'fixture', 'Binaries/libNovaCore-Production.so':b'core'}
        names = ['KeyForge', 'ContentForge', 'NovaGameServerService']
        for index, name in enumerate(names):
            meta = dict(id=name.lower(),name=name,file='lib'+name+'.so',
                        dependencies=[names[index-1].lower()] if index else [])
            directory = 'Services/NovaServices' if index == 2 else 'Core'
            self.tree['Extensions/'+directory+'/'+name+'/'+name+'.json'] = json.dumps(meta).encode()
            self.tree['Binaries/lib'+name+'-Production.so'] = name.encode()
        shipping = dict(schema_version=1, extensions=[n.lower() for n in names],
                        requested=[self.extension,'contentforge','keyforge'])
        self.tree[builder.RELEASE] = json.dumps(shipping).encode()
        lines = []
        for name, data in self.tree.items():
            path = self.release/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            lines.append(builder.file_digest(path)+'  ./'+name)
        (self.release/'bin/CelestiaNova').chmod(0o755)
        self.manifest.write_text('\n'.join(lines)+'\n')
        self.binary = 'contentforge://game/bin/server'
        self.key = 'keyforge://games/match-token'
        self.spec = dict(network='internal', release=builder.file_digest(self.manifest),
                         base='approved/python@sha256:'+'1'*64, packages={'game':self.archive()},
                         binaries=[self.binary], env={'MATCH_TOKEN':[self.key], 'MAP':['contentforge://game/map']})
        self.fields = dict(name='game-1', packages='game', binary=self.binary,
                           args='["--map","contentforge://game/map"]', env=json.dumps({'MATCH_TOKEN':self.key}))
        self.approve()

    def archive(self, name='bin/server', kind=tarfile.REGTYPE, mode=0o755):
        tmp = self.root/'game.tgz'
        with tarfile.open(tmp,'w:gz') as tar:
            for path, filetype in [(name, kind), ('map', tarfile.REGTYPE)]:
                member = tarfile.TarInfo(path)
                member.type = filetype
                member.mode = mode
                member.linkname = '/etc/shadow' if filetype == tarfile.SYMTYPE else ''
                member.size = 3 if filetype == tarfile.REGTYPE else 0
                tar.addfile(member, io.BytesIO(b'abc'))
        filename = builder.file_digest(tmp)+'.tgz'
        tmp.replace(self.root/'packages'/filename)
        return filename

    def approve(self):
        builder.save(self.root/'catalog.json', enable_services.approve({self.extension:self.spec}))

    def submit(self):
        row, = builder.view('owner')
        with patch.object(builder.subprocess,'run') as command:
            receipt = builder.apply('owner', row['id'], 'build.image', self.fields)
        self.assertIn('celestia-local/game-1:',receipt)
        self.assertEqual(command.call_args.args[0],['/usr/bin/systemctl','start','--no-block',builder.UNIT])
        return row

    def test_owner_opt_in_and_policy_revision(self):
        with self.assertRaises(ValueError):
            builder.view('other')
        first, = builder.view('owner')
        self.spec['network'] = 'second'
        self.approve()
        row, = builder.view('owner')
        self.assertEqual((row['network'],row['section'],row['name']),('second','services','NovaGameServerService'))
        self.assertEqual([field['id'] for field in row['actions'][0]['fields']],['name','binary','args','env','packages'])
        with self.assertRaises(ValueError):
            builder.apply('owner',first['id'],'build.image',self.fields)
        (self.root/'catalog.json').unlink()
        self.assertEqual(builder.view('owner'), [])

    def test_approval_is_specific_to_the_ring(self):
        for network in ([], ['second','second'], ['first','unlisted']):
            with self.assertRaises(ValueError):
                builder.options(dict(self.spec,network=network))
        self.spec['network']=['internal','first','second','third']
        self.approve()
        rows=builder.view('owner')
        self.assertEqual([r['network'] for r in rows],self.spec['network'])
        self.assertEqual(len({r['id'] for r in rows}),4)
        with patch.object(builder.subprocess,'run'):
            builder.apply('owner',rows[3]['id'],'build.image',self.fields)
        self.assertEqual(builder.current()['network'],'third')
        with patch.object(builder,'build',return_value='sha256:'+'1'*64):
            builder.worker()
        status=[r['attributes'][-1]['value'] for r in builder.view('owner')]
        self.assertEqual(status[:3],['Ready']*3)
        self.assertIn('Built',status[3])

    def test_only_approved_public_inputs(self):
        for changed in [dict(name='../image'), dict(binary='/bin/sh'), dict(binary='contentforge://other/path'),
                        dict(env='{"MATCH_TOKEN":"raw secret"}'), dict(env='{"LD_PRELOAD":"contentforge://game/map"}'),
                        dict(env='{"A":"1","A":"2"}'), dict(packages='none'), dict(packages='game,game'),
                        dict(packages='game,other'), dict(args='["contentforge://game/../bad"]'),
                        dict(args='["$(cmd)"]'), dict(args='["/etc/passwd"]'), dict(args='[1]'), dict(dockerfile='bad')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                builder.plan(self.spec,dict(self.fields,**changed))

    def test_extension_only_runtime_protects_the_selected_service(self):
        spec = dict(self.spec,binaries=['Built-in'],packages={},env={})
        fields = dict(name='core-service',binary='Built-in',packages='none',args='[]',env='{}')
        self.assertEqual(builder.plan(spec,fields)['packages'], [])
        for arg in ('--load-extension', '--run-once', '--stop-file', '--status-file'):
            with self.assertRaises(ValueError):
                builder.plan(spec,dict(fields,args=json.dumps([arg])))

    def test_worker_rechecks_the_policy_before_docker(self):
        self.submit()
        self.spec['network'] = 'second'
        self.approve()
        with patch.object(builder.subprocess,'run') as proc, self.assertRaises(ValueError):
            builder.worker()
        proc.assert_not_called()
        self.assertEqual(builder.current()['state'],'Failed')

    def test_queue_build_context_and_receipt(self):
        previous = self.submit()
        self.assertEqual(builder.view('owner')[0]['actions'], [])
        with self.assertRaises(ValueError):
            builder.apply('owner',previous['id'],'build.image',self.fields)

        def docker(cmd, **kwargs):
            self.assertEqual(cmd[:2],['/usr/bin/docker','build'])
            self.assertIn('--network=none',cmd)
            self.assertEqual(set(kwargs['env']), {'PATH','HOME','DOCKER_CONFIG'})
            self.assertNotIn(self.key,str(cmd))
            root = Path(cmd[-1])
            self.assertEqual({p.name for p in root.iterdir()},
                             {'Dockerfile','packages','release','service.json','runtime.py'})
            self.assertEqual((root/'packages/game/map').read_bytes(),b'abc')
            settings = json.loads((root/'service.json').read_text())
            self.assertEqual(settings['binary'],'/opt/contentforge/game/bin/server')
            self.assertEqual(settings['packages'],self.spec['packages'])
            self.assertEqual(settings['release'],self.spec['release'])
            self.assertEqual(settings['args'],['--map','/opt/contentforge/game/map'])
            self.assertEqual(settings['env'],{'MATCH_TOKEN':self.key})
            self.assertIn('USER 10001:10001',(root/'Dockerfile').read_text())
            self.assertTrue((root/'release/Binaries/libKeyForge-Production.so').is_file())
            Path(cmd[cmd.index('--iidfile')+1]).write_text('sha256:'+'a'*64)
        with patch.object(builder.subprocess,'run',side_effect=docker) as proc:
            builder.worker()
        self.assertEqual(proc.call_count,1)
        self.assertNotIn('fields',builder.current())
        self.assertIn('Built · celestia-local/game-1:',builder.view('owner')[0]['attributes'][-1]['value'])
        self.assertEqual(list((self.root/'work').iterdir()), [])

    def test_rejects_modified_release_or_package(self):
        self.submit()
        (self.release/'Binaries/libKeyForge-Production.so').write_bytes(b'changed')
        with patch.object(builder.subprocess,'run') as proc, self.assertRaises(ValueError):
            builder.worker()
        proc.assert_not_called()
        self.assertEqual(builder.current()['state'],'Failed')
        (self.release/'Binaries/libKeyForge-Production.so').write_bytes(b'KeyForge')
        self.submit()
        (self.root/'packages'/self.spec['packages']['game']).write_bytes(b'invalid')
        with patch.object(builder.subprocess,'run') as proc, self.assertRaises(ValueError):
            builder.worker()
        proc.assert_not_called()

    def test_rejects_archive_links_traversal_and_nonexecutables(self):
        for kwargs in [dict(name='../bad'),dict(name='/absolute'),dict(kind=tarfile.SYMTYPE),dict(mode=0o644)]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.spec['packages']['game'] = self.archive(**kwargs)
                self.approve()

    def test_missing_dependency_rejected_even_when_manifest_is_pinned(self):
        self.manifest.write_text('\n'.join(line for line in self.manifest.read_text().splitlines()
                                            if 'libContentForge-Production.so' not in line))
        self.spec['release'] = builder.file_digest(self.manifest)
        with self.assertRaises(ValueError):
            self.approve()

    def test_keyforge_credentials_only_at_runtime(self):
        with patch.object(runtime,'CREDENTIALS',self.root):
            secret = self.root/'keyforge_games-match-token'
            secret.write_bytes(b'fixture\n')
            secret.chmod(0o400)
            self.assertEqual(runtime.value(self.key),'fixture')
            secret.chmod(0o444)
            with self.assertRaises(ValueError):
                runtime.value(self.key)
            self.assertNotIn('fixture', json.dumps(builder.view('owner')))

    def test_runtime_waits_for_celestia_then_passes_argv_without_shell(self):
        nova = self.root/'CelestiaNova'
        nova.write_text("""#!/usr/bin/python3
import json,sys,time
path=sys.argv[sys.argv.index('--status-file')+1]
with open(path,'w') as stream:
    json.dump({'managed':{'running':True,'requested':[sys.argv[3]]}},stream)
time.sleep(5)
""")
        nova.chmod(0o755)
        server = self.root/'server'
        server.write_text("""#!/usr/bin/python3
import os,sys,pathlib
assert os.environ['CELESTIA_SERVICE_BINARY']==sys.argv[0]
assert os.environ['CELESTIA_SERVICE_NAME']=='my-service'
root = pathlib.Path(os.environ['CELESTIA_RUNTIME_ROOT'])
assert root.is_dir()
assert pathlib.Path(os.environ['CELESTIA_LOG_DIRECTORY']) == root/'logs'
pathlib.Path('received').write_text(repr(sys.argv[1:]))
""")
        server.chmod(0o755)
        settings = dict(extension=self.extension,name='my-service',binary=str(server),args=['--name','A B'],env={})
        with patch.object(runtime,'NOVA',str(nova)), patch.object(runtime.signal,'signal'):
            self.assertEqual(runtime.run(settings),0)
        self.assertEqual((self.root/'received').read_text(),repr(settings['args']))


if __name__ == '__main__':
    unittest.main()
