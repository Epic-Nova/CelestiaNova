import copy
import contextlib
import io
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import Mock, patch

import owner
import owner_receiver
import owner_sources
import upgrade_portal as upgrade


class PortalUpgrade(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.marker = self.root/'installed.json'
        self.marker.write_bytes(b'old')
        self.image = 'sha256:'+'c'*64
        self.old = dict(Id='a'*64, Image='sha256:'+'b'*64, Mounts=[], HostConfig={},
                        Config=dict(User='node',Env=['PORT=4321']),
                        NetworkSettings=dict(Networks={'cn-portal':dict(IPAddress='172.30.242.10')}))
        self.new = copy.deepcopy(self.old)
        self.new['Image'] = self.image
        self.receiver = Mock(ROOT=self.root, put=owner_receiver.put)
        self.receiver.run.side_effect = lambda *args, **kw: 'd'*64 if args[1]=='ps' else ''

    def swap(self):
        with patch.object(upgrade,'inspect',side_effect=[self.old,self.new]):
            upgrade.swap(self.receiver,'192.0.2.1',self.old,self.image,{'sources':{}},b'old')

    def test_isolated_swap(self):
        self.swap()
        self.assertEqual(json.loads(self.marker.read_bytes()),{'sources':{}})
        self.assertEqual(self.receiver.launch.call_args.args[0], 'network-portal')
        self.assertEqual(self.receiver.run.call_args.args[1:3],('exec','cn-owner-network-portal'))

    def test_rollback_on_config_drift(self):
        self.new['Config']['Env'] = ['PORT=1234']
        with self.assertRaises(RuntimeError):
            self.swap()
        self.assertEqual(self.marker.read_bytes(),b'old')
        self.receiver.run.assert_any_call('docker','rm','-f','d'*64)
        self.receiver.run.assert_any_call('docker','start',self.old['Id'])
        self.receiver.wait_service.assert_called_once()

    def test_changed_installation_refused(self):
        self.marker.write_bytes(b'other')
        with self.assertRaises(RuntimeError):
            self.swap()
        self.receiver.run.assert_not_called()

    def test_pinned_payload(self):
        class Pipe(io.BytesIO):
            def close(self):
                self.sent = self.getvalue()
                super().close()

        def fetch(self,source,path):
            path.write_bytes(b'context')
            return '.celestia/Dockerfile'

        pipe = Pipe()
        process = Mock(stdin=pipe)
        process.wait.return_value = 0
        with patch.object(owner,'private',return_value=b'{"identity":"/fake"}'), \
             patch.object(owner.bootstrap,'owner_connection',return_value=contextlib.nullcontext(['ssh'])), \
             patch.object(owner_sources.Snapshots,'fetch',fetch), \
             patch.object(upgrade.subprocess,'Popen',return_value=contextlib.nullcontext(process)) as popen:
            upgrade.send(self.root)
        command = shlex.split(popen.call_args.args[0][-1])
        self.assertEqual(command[:5], ['sudo','-n','/usr/bin/python3','-I','-c'])
        compile(command[-1], 'ssh-command', 'exec')
        prefix = Path(owner_receiver.__file__).read_bytes()+Path(upgrade.__file__).read_bytes()
        self.assertTrue(pipe.sent.startswith(prefix))
        req = owner_receiver.receive(io.BytesIO(pipe.sent[len(prefix):]),self.root)
        self.assertEqual(list(req['sources']),['network-portal'])
        self.assertTrue(upgrade.stock(req['sources']['network-portal']))
        self.assertEqual((self.root/'network-portal').read_bytes(),b'context')
