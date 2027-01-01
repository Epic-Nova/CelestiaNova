import base64
import contextlib
import hashlib
import json
import os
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

    def test_storage_verification_is_bound_to_owner_and_installed_images(self):
        image='sha256:'+'1'*64
        marker=dict(sources={},images={'package-service':image})
        def fresh():
            return dict(public_ip='192.0.2.31',packages=dict(marker['images']),catalog=owner_receiver.public_catalog(marker))
        receipt=dict(public_ip='192.0.2.31',version=1,checked_at=int(module.time.time()))
        for bad in (dict(receipt,checked_at=0),dict(receipt,public_ip='192.0.2.32'),dict(receipt,token='refuse')):
            with self.assertRaises(RuntimeError):
                module.storage_inventory(fresh(),None,bad)
        cfg=fresh()
        def inspect(*cmd):
            if cmd[-1]=='cn-owner-package-service':
                return image+' true healthy private'
            name=cmd[-1].removeprefix('cn-storage-').removesuffix('-1')
            ports='published' if name=='storage-vpn' else 'private'
            return image+' true healthy '+ports+' cn-storage '+name
        with patch.object(module,'docker',side_effect=inspect):
            module.storage_inventory(cfg,None,receipt)
            previous=cfg['catalog']['storage_overlay']
            policies=cfg['catalog']['service_access']
            self.assertEqual(policies['package-service']['public_urls'],[])
            self.assertEqual(policies['cdn']['api_access'],'vpn')
            self.assertEqual(policies['storage-api']['api_access'],'public')
            self.assertEqual(len(cfg['packages']),3)
            second=fresh()
            module.storage_inventory(second,previous)
            self.assertEqual(second,cfg)
        with patch.object(module,'docker',return_value=image+' true healthy published cn-storage storage-api'):
            clean=fresh()
            module.storage_inventory(clean,previous)
            self.assertEqual(clean,fresh())
            with self.assertRaises(RuntimeError):
                module.storage_inventory(clean,None,receipt)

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

    def test_management_payload_and_upgrade_from_pre_mail_worker(self):
        scripts = Path(__file__).resolve().parent
        worker = {name:base64.b64encode((scripts/name).read_bytes()).decode()
                  for name in ('owner_management.py', 'owner_mail.py')}
        with patch.object(owner,'private',return_value=b'{"identity":"/fake"}'), \
                patch.object(owner.bootstrap,'owner_connection',return_value=contextlib.nullcontext(['ssh'])), \
                patch.object(module.subprocess,'run') as command:
            module.send(Path('/fake'), management=True)
        code = command.call_args.kwargs['input'].decode()
        compile(code, 'remote', 'exec')
        self.assertIn(repr(worker), code)
        revision = 'f654de1'
        if subprocess.run(['git','cat-file','-e',revision+'^{commit}'],cwd=scripts,
                          stderr=subprocess.DEVNULL).returncode:
            self.skipTest('Historical owner build unavailable in shallow checkout')
        old = subprocess.check_output(['git', 'show', revision+':./owner_management.py'], cwd=scripts)
        for name in ('dashboard.py','owner_dashboard.py','dashboard-menus.json','dashboard-menus.schema.json'):
            data = subprocess.check_output(['git','show',revision+':./'+name],cwd=scripts.parent/'deploy/celestia')
            self.assertIn(hashlib.sha256(data).hexdigest(), module.ORIGINAL[name])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            vault = root/'native/vault'
            vault.mkdir(parents=True, mode=0o700)
            lib = root/'usr/local/lib/celestia-owner'
            lib.parent.mkdir(parents=True)
            (root/'etc/systemd/system').mkdir(parents=True)
            cfg = root/'secrets/celestia/dashboard-owner.json'
            cfg.parent.mkdir(parents=True)
            raw = b'{"account":"owner","zones":{}}'
            cfg.write_bytes(raw)
            cfg.chmod(0o600)
            marker = dict(initial_account='owner', images={'stalwart':'sha256:'+'1'*64},sources={})
            (root/'installed.json').write_text(json.dumps(marker))
            original_stat = Path.stat
            def host_stat(path, *args, **kwargs):
                result = list(original_stat(path, *args, **kwargs))
                result[4] = 10001 if path == vault else 0
                return os.stat_result(result)
            with patch.object(module, 'Path', lambda absolute: root/absolute.lstrip('/')), \
                    patch.object(Path, 'stat', host_stat), patch.object(os, 'fchown'), \
                    patch.object(module, 'start_management'), patch.object(module.subprocess, 'run') as systemctl, \
                    patch.object(module, 'public_catalog', owner_receiver.public_catalog, create=True), \
                    patch.object(module, 'docker') as docker, patch.object(module.signal, 'signal'), \
                    patch.object(module, 'restart'):
                created = []
                module.install_management(root, worker, created, {})
                self.assertEqual(len(created), 4)
                self.assertEqual((lib/'owner_mail.py').read_bytes(), base64.b64decode(worker['owner_mail.py']))
                (lib/'owner_management.py').write_bytes(old)
                (lib/'owner_mail.py').unlink()
                # A failed verification must keep the original socket running.
                docker.side_effect = ['healthy','[]','0']
                with self.assertRaisesRegex(RuntimeError,'Catalog mismatch'):
                    module.upgrade(root, {}, '', worker)
                self.assertEqual(cfg.read_bytes(), raw)
                self.assertFalse((lib/'owner_mail.py').exists())
                self.assertEqual((lib/'owner_management.py').read_bytes(), old)
                self.assertFalse(any('disable' in c.args[0] for c in systemctl.call_args_list))
                docker.side_effect = ['healthy','[]','1','1 0']
                module.upgrade(root, {}, '', worker)
                self.assertIs(json.loads(cfg.read_bytes())['mail_controls'], True)
                for name in worker:
                    self.assertEqual((lib/name).read_bytes(), base64.b64decode(worker[name]))
                module.install_management(root, worker, [], {})
                (lib/'owner_mail.py').write_bytes(b'custom')
                with self.assertRaisesRegex(RuntimeError,'Unexpected management file'):
                    module.install_management(root, worker, [], {})

    def test_owner_can_extend_zones_without_reassigning_an_existing_ring(self):
        import owner
        base = dict(network='first', nameservers=['ns.example.net'], addresses=['203.0.113.1'])
        cfg = {'zones': {'example.net':base}}
        additions = {ring+'.example.org':dict(base,network=ring,addresses=['10.20.30.1'])
                     for ring in ('internal','second','third')}
        with patch.object(module,'validate_zones',owner.validate_zones,create=True):
            module.add_zones(cfg, additions)
            module.add_zones(cfg, additions)
            self.assertEqual(len(cfg['zones']), 4)
            self.assertEqual(cfg['zones']['example.net'],base)
            for policy in ({'example.net':dict(base,network='third')},
                           {'another.example.org':dict(base,network='internal',addresses=['8.8.8.8'])},
                           {'bad name':base}):
                with self.assertRaises(ValueError):
                    module.add_zones(cfg,policy)
            self.assertEqual(len(cfg['zones']), 4)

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
                if not module.ORIGINAL[name]:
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
                for name in ('dashboard_dns.py','dashboard_servers.py','dashboard_storage.py'):
                    self.assertFalse((root/name).exists())
                for name,data in original.items():
                    self.assertEqual((root/name).read_bytes(),data)
