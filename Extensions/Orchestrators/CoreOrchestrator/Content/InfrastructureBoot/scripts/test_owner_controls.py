import base64
import contextlib
import hashlib
import json
import stat
import subprocess
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import owner
import owner_receiver
import upgrade_controls as module


class Controls(unittest.TestCase):
    def test_socket_group_without_host_account(self):
        import enable_dns, enable_vpn
        for name, body in [('manage',module.SOCKET_UNIT), ('dns',enable_dns.SOCKET_FILE),
                           ('vpn',enable_vpn.UNITS['celestia-vpn.socket'])]:
            self.assertNotIn('SocketGroup=',body)
            self.assertIn('SocketMode=0660',body)
            self.assertIn('ExecStartPost=/usr/bin/chgrp -h +10001 '
                          '/etc/celestia-owner/secrets/celestia/'+name+'.sock',body)
        self.assertIn('SocketGroup=10001',module.LEGACY_SOCKET)
        self.assertIn('SocketGroup=10001',enable_dns.LEGACY_SOCKET)

    def test_management_checks_socket_before_primary_restart(self):
        path=Mock()
        with patch.object(module.subprocess,'run'), contextlib.redirect_stderr(None):
            for uid,gid,mode in [(0,10001,stat.S_IFSOCK|0o660),(0,0,stat.S_IFSOCK|0o660),
                                 (10001,10001,stat.S_IFSOCK|0o660),(0,10001,stat.S_IFSOCK|0o666),
                                 (0,10001,stat.S_IFREG|0o660)]:
                path.lstat.return_value=SimpleNamespace(st_mode=mode,st_uid=uid,st_gid=gid)
                if (uid,gid,mode)==(0,10001,stat.S_IFSOCK|0o660):
                    module.start_management(path)
                else:
                    with self.assertRaisesRegex(RuntimeError,'0660'):
                        module.start_management(path)

    def test_failed_socket_reports_unit_before_cleanup(self):
        unit='celestia-owner-management.socket'
        with patch.object(module.subprocess,'run',side_effect=[
                subprocess.CalledProcessError(1,'systemctl'),None,subprocess.TimeoutExpired('journalctl',6)]) as run, \
                contextlib.redirect_stderr(None), self.assertRaisesRegex(RuntimeError,unit):
            module.start_management(Mock())
        calls=[call.args[0] for call in run.call_args_list]
        self.assertEqual(calls[0],['systemctl','enable','--now',unit])
        self.assertEqual(calls[1][:3],['systemctl','show',unit])
        self.assertEqual(calls[2][0],'journalctl')
        self.assertIn(unit,calls[2])

    def test_exact_payload_and_catalog(self):
        with patch.object(owner,'private',return_value=b'{"identity":"/fake"}'), \
             patch.object(owner.bootstrap,'owner_connection',return_value=contextlib.nullcontext(['ssh'])), \
             patch.object(module.subprocess,'run') as command:
            module.send(Path('/fake'))
        code=command.call_args.kwargs['input'].decode()
        compile(code,'remote','exec')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            marker=dict(initial_account='user', images={'novaverse':'sha256:'+'1'*64},sources={})
            (root/'installed.json').write_text(json.dumps(marker))
            cfg=root/'secrets/celestia/dashboard-owner.json'
            cfg.parent.mkdir(parents=True)
            raw=b'{"account":"user","zones":{}}'
            cfg.write_bytes(raw)
            cfg.chmod(0o600)
            with patch.object(module,'docker',side_effect=['healthy','[]','1']), \
                 patch.object(module,'public_catalog',owner_receiver.public_catalog,create=True), \
                 patch.object(module,'restart') as restart, patch.object(module.signal,'signal'):
                module.upgrade(root,{},'')
                self.assertIn('novaverse',json.loads(cfg.read_bytes())['catalog']['packages'])
                restart.assert_called_once()
            cfg.write_bytes(raw)
            with patch.object(module,'docker',side_effect=['healthy','[]','0']), \
                 patch.object(module,'public_catalog',owner_receiver.public_catalog,create=True), \
                 patch.object(module,'restart'), patch.object(module.signal,'signal'), self.assertRaises(RuntimeError):
                module.upgrade(root,{},'')
            self.assertEqual(cfg.read_bytes(),raw)

    def test_pinned_modules(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/'dashboard.py'
            path.write_bytes(b'old')
            known={path.name:[hashlib.sha256(b'old').hexdigest()]}
            payload={path.name:base64.b64encode(b'new').decode()}
            with patch.object(module,'BASE',path.parent),patch.object(module,'ORIGINAL',known), \
                    patch.object(module,'replace',lambda p,d,i:p.with_suffix('.next').write_bytes(d) and p.with_suffix('.next').replace(p)):
                def apply(data,restore=False):
                    module.patch_modules(data,restore,os.geteuid())
                apply(payload)
                self.assertEqual(path.read_bytes(),b'new')
                apply(payload,True)
                self.assertEqual(path.read_bytes(),b'old')
                path.write_bytes(b'custom')
                with self.assertRaises(RuntimeError):
                    apply(payload)

    def test_server_build_with_inventory_only_repair(self):
        import os
        import subprocess
        folder=Path(__file__).resolve().parents[1]/'deploy/celestia'
        revision='cb3f8da'
        if subprocess.run(['git','cat-file','-e',revision+'^{commit}'],cwd=folder,
                          stderr=subprocess.DEVNULL).returncode:
            self.skipTest('Historical owner build unavailable in shallow checkout')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            original={}
            payload={}
            for name in module.ORIGINAL:
                if name=='dashboard_dns.py':
                    payload[name]=base64.b64encode((folder/name).read_bytes()).decode()
                    continue
                ref='94e3267' if name=='dashboard.py' else revision
                original[name]=subprocess.check_output(['git','show',ref+':./'+name],cwd=folder)
                (root/name).write_bytes(original[name])
                payload[name]=base64.b64encode((folder/name).read_bytes()).decode()
            with patch.object(module,'BASE',root):
                def apply(restore=False):
                    module.patch_modules(payload,restore,os.geteuid())
                path=root/'owner_dashboard.py'
                backup=path.with_suffix('.py.pre-'+hashlib.sha256((folder/path.name).read_bytes()).hexdigest()[:12])
                backup.write_bytes(b'preserve')
                with self.assertRaisesRegex(RuntimeError,'Existing backup'):
                    apply()
                self.assertEqual(backup.read_bytes(),b'preserve')
                self.assertEqual((root/'dashboard.py').read_bytes(),original['dashboard.py'])
                backup.unlink()
                apply()
                apply()
                for name in original:
                    self.assertEqual((root/name).read_bytes(),(folder/name).read_bytes())
                apply(True)
                self.assertFalse((root/'dashboard_dns.py').exists())
                for name,data in original.items():
                    self.assertEqual((root/name).read_bytes(),data)
