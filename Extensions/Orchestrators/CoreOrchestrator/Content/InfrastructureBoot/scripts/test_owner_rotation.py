import base64
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch, call
import owner_management as host
import owner_rotation as worker


class Rotation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.state=self.root/'state'
        self.state.mkdir(mode=0o700)
        self.env=self.root/'auth.env'
        for target, attr, value in [(host,'ROOT',self.root),(host,'ROOT_UID',os.geteuid()),(host,'UID',os.geteuid()),
                                    (host,'STATE',self.state),(worker,'STATE',self.state),(worker,'ENV',self.env)]:
            self.patch(target,attr,value)
        self.cid='c'*64
        self.image='sha256:'+'1'*64
        self.old='base64:'+base64.b64encode(os.urandom(32)).decode()
        self.env.write_text('APP_KEY='+self.old+'\nKEEP=this\n')
        self.env.chmod(0o600)
        (self.root/'native/vault').mkdir(mode=0o700,parents=True)
        (self.root/'installed.json').write_text(json.dumps(dict(initial_account='owner',images={'auth-api':self.image},
            sources={'auth-api':{'dockerfile':'@celestia/auth'}})))
        self.info=dict(cid=self.cid,image=self.image,status='running',weight=1024,health='healthy',restart='always')
        self.patch(host,'inspect',return_value={'auth-api':self.info})
        self.patch(host,'docker',return_value='APP_KEY='+self.old)
        self.enqueue=self.patch(host.subprocess,'run')
        self.original=dict(Id=self.cid, Name='/'+worker.NAME, State={'Running':True}, Image=self.image,
            Config=dict(Entrypoint=['/usr/local/bin/auth-entrypoint'],WorkingDir='/srv/auth',Env=['APP_KEY='+self.old,'CELESTIA_AUTH_REPLICA=1']),
            HostConfig=dict(NetworkMode='cn-data',Privileged=False,SecurityOpt=['no-new-privileges'],CpuShares=1024),
            Mounts=[],NetworkSettings={'Networks':{net:{'IPAMConfig':{'IPv4Address':ip}} for net,ip in worker.NETWORKS.items()}})
        self.space = self.patch(worker.os, 'statvfs', return_value=SimpleNamespace(
            f_bavail=1000000, f_frsize=4096, f_files=100000, f_favail=99999))
        self.target = 'd'*64
        self.containers = {self.cid: self.original}
        self.patch(worker, 'inspect', side_effect=lambda cid: copy.deepcopy(self.containers[cid]))
        def docker(*args):
            if args[0]=='info':
                return '/var/lib/docker'
            if args[0]=='ps' and '--no-trunc' in args:
                return '\n'.join(cid for cid,row in self.containers.items() if row['State']['Running'])
            if args[0]=='rename': self.original.update(Name='/'+args[-1])
            if args[0] in ('stop','start'):
                if args[0]=='start' and args[1]==self.target:
                    self.assertEqual(host.journal()['activating'], self.target)
                self.containers[args[1]]['State']['Running']=args[0]=='start'
            return ''
        self.docker=self.patch(worker,'docker',side_effect=docker)
        self.rotate=self.patch(worker,'rotate',return_value=3)
        def launch(original, job, key, maintenance):
            if maintenance:
                return 'f'*64
            target = copy.deepcopy(self.original)
            target.update(Id=self.target, Name='/'+worker.NAME, State={'Running':False})
            target['Config'].update(Env=['APP_KEY='+key,'CELESTIA_AUTH_REPLICA=1'],
                                    Labels={'celestia.keyrotation':job['id']})
            self.containers[self.target] = target
            return self.target
        self.create = worker.launch
        self.launch=self.patch(worker,'launch',side_effect=launch)
        self.patch(worker,'remove_owned')
        host.save_job(dict(enabled=False,status='Off'))
        self.act('forge.adopt')
        self.act('forge.create',alias='green')
        self.act('forge.assign',alias='green')

    def patch(self, target, key, *args, **kwargs):
        item=patch.object(target,key,*args,**kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def view(self):
        return host.handle(dict(account='owner'))['auth-api']

    def act(self,name,**fields):
        return host.handle(dict(account='owner', role='auth-api',action=name,fields=fields,
                                until=time.time()+23,revision=self.view()['revision']))

    def ready(self):
        self.act('rotation.policy',enabled='On')
        self.act('rotation.inspect')
        self.assertTrue(self.view()['rotation']['busy'])
        self.enqueue.assert_called_once()
        worker.run()
        self.assertTrue(self.view()['rotation']['ready'])
        self.assertFalse(self.launch.called)

    def test_require_enabled_backup_recent_check_and_same_release(self):
        with self.assertRaises(ValueError): self.act('rotation.inspect')
        self.ready()
        with self.assertRaises(ValueError): self.act('rotation.run',backup='Off')
        self.info['cid']='e'*64
        with self.assertRaises(ValueError): self.act('rotation.run',backup='On')
        self.info['cid']=self.cid
        host.save_job(dict(host.journal(),checked=int(time.time())-901))
        with self.assertRaises(ValueError): self.act('rotation.run',backup='On')
        self.act('rotation.policy',enabled='Off')
        with self.assertRaises(ValueError): self.act('rotation.run',backup='On')

    def test_cutover_and_no_secret_in_journal(self):
        self.ready()
        self.act('rotation.run',backup='On')
        with self.assertRaises(ValueError): self.act('forge.assign',alias='current')
        worker.run()
        self.assertEqual(self.view()['rotation'],dict(enabled=False,busy=False,ready=False,status='Completed',count=3))
        key,_,ids,alias=host.vault(worker.ROLE)
        self.assertEqual(alias,'')
        self.assertEqual(ids['green'],ids['current'])
        self.assertNotEqual(key.read_text(),self.old)
        self.assertEqual(self.env.read_text(),'APP_KEY='+key.read_text()+'\nKEEP=this\n')
        self.assertEqual([x.args[0] for x in self.rotate.call_args_list],['preflight','preflight','preflight','migrate','verify'])
        self.assertEqual([x.args[-1] for x in self.launch.call_args_list],[True,True,False])
        self.assertNotIn('base64:',(self.state/'job.json').read_text()+str(self.enqueue.mock_calls)+str(self.view()))
        with self.assertRaises(worker.Blocked): worker.run('rollback')

    def test_blocker_prevents_maintenance(self):
        self.ready()
        self.act('rotation.run',backup='On')
        self.rotate.side_effect=worker.Blocked('login_challenge')
        with self.assertRaises(SystemExit): worker.run()
        self.assertEqual(host.journal()['status'],'Blocked · login_challenge')
        self.launch.assert_not_called()
        self.assertTrue(self.original['State']['Running'])

    def test_startup_fault_before_writes_restores_original(self):
        self.ready()
        self.act('rotation.run',backup='On')
        self.launch.side_effect=worker.Blocked('startup')
        worker.run()
        self.assertEqual(host.journal()['status'],'Rolled back · startup')
        self.assertTrue(self.original['State']['Running'])
        self.assertEqual(self.original['Name'],'/'+worker.NAME)
        self.assertEqual(self.rotate.call_count,2)

    def test_failed_offline_verify_reencrypts_back_before_start(self):
        self.ready()
        self.act('rotation.run',backup='On')
        self.rotate.side_effect=[3,3,3,worker.Blocked('verification'),3]
        worker.run()
        self.assertEqual(self.rotate.call_args.args[0],'rollback')
        self.assertTrue(self.original['State']['Running'])
        self.assertEqual(self.env.read_text(),'APP_KEY='+self.old+'\nKEEP=this\n')
        self.assertEqual(host.vault(worker.ROLE)[0].read_text(),self.old)
        self.assertFalse(host.journal()['maintenance'])

    def test_recovery_detects_swapped_backup(self):
        self.ready()
        self.act('rotation.run',backup='On')
        self.rotate.side_effect=[3,3,worker.Blocked('transport'),worker.Blocked('transport')]
        with self.assertRaises(SystemExit): worker.run()
        job=host.journal()
        self.assertTrue(job['maintenance'])
        path=host.vault(worker.ROLE)[0].with_suffix('.retired-'+job['id'])
        path.write_text('base64:'+base64.b64encode(os.urandom(32)).decode())
        with self.assertRaises(SystemExit): worker.run('resume')
        self.assertFalse(self.original['State']['Running'])
        path.write_text(self.old)
        self.rotate.side_effect=None
        worker.run('resume')
        self.assertEqual(host.journal()['status'],'Completed')

    def test_unsupported_layout(self):
        self.original['HostConfig']['Privileged']=True
        self.act('rotation.policy',enabled='On')
        self.act('rotation.inspect')
        with self.assertRaises(SystemExit): worker.run()
        self.rotate.assert_not_called()

    def test_late_challenge_after_auth_stops_restores_without_reencrypting(self):
        self.ready()
        self.act('rotation.run', backup='On')
        self.rotate.side_effect = [3, worker.Blocked('login_challenge')]
        worker.run()
        self.assertEqual(host.journal()['status'], 'Rolled back · login_challenge')
        self.assertTrue(self.original['State']['Running'])
        self.assertEqual([x.args[0] for x in self.rotate.call_args_list], ['preflight']*3)
        self.assertEqual(self.rotate.call_args.args[1], 'f'*64)
        self.assertTrue(any(x.args[:3] == ('exec', self.cid, 'php') for x in self.docker.call_args_list))

    def test_insufficient_space_before_maintenance_keeps_original_running(self):
        self.ready()
        self.act('rotation.run', backup='On')
        self.space.return_value.f_bavail = 10
        with self.assertRaises(SystemExit):
            worker.run()
        self.assertEqual(host.journal()['status'], 'Blocked · disk')
        self.assertTrue(self.original['State']['Running'])
        self.launch.assert_not_called()
        self.assertNotIn(call('stop', self.cid), self.docker.call_args_list)

    def test_missing_inodes_after_stopping_auth_restarts_original(self):
        self.ready()
        self.act('rotation.run', backup='On')
        healthy = self.space.return_value
        full = copy.copy(healthy)
        full.f_favail = 0
        self.space.side_effect = [healthy]*5 + [full]
        worker.run()
        self.assertEqual(host.journal()['status'], 'Rolled back · disk')
        self.assertTrue(self.original['State']['Running'])
        self.assertFalse(host.journal().get('writing'))

    def test_durable_journal_controls_in_memory_recovery(self):
        state = dict(status='Starting new Auth', maintenance=True)
        with patch.object(worker, 'save', side_effect=OSError('full')), self.assertRaises(OSError):
            worker.record(state, 'Completed', maintenance=False)
        self.assertEqual(state, dict(status='Starting new Auth', maintenance=True))

    def test_interrupted_activation_never_rewrites_live_data_on_resume(self):
        self.ready()
        self.act('rotation.run', backup='On')
        save = worker.save
        def fail_final_write(path, data):
            if path == self.state/'job.json' and json.loads(data)['status'] == 'Completed':
                raise OSError('disk')
            save(path, data)
        with patch.object(worker, 'save', side_effect=fail_final_write), self.assertRaises(SystemExit):
            worker.run()
        job = host.journal()
        self.assertEqual(job['status'], 'Recovery required · resume · host')
        self.assertTrue(job['maintenance'])
        self.assertFalse(self.original['State']['Running'])
        self.assertTrue(self.containers[self.target]['State']['Running'])
        self.assertNotIn('rollback', [x.args[0] for x in self.rotate.call_args_list])
        self.rotate.reset_mock()
        self.launch.reset_mock()
        self.docker.reset_mock()
        with self.assertRaises(worker.Blocked):
            worker.run('rollback')
        worker.run('resume')
        self.rotate.assert_not_called()
        self.launch.assert_not_called()
        self.assertFalse(any(x.args[0] in ('start','stop') for x in self.docker.call_args_list))
        self.assertEqual(host.journal()['status'], 'Completed')

    def test_resume_pins_created_replica_before_retrying_start(self):
        self.ready()
        self.act('rotation.run', backup='On')
        docker = self.docker.side_effect
        def fail_start(*args):
            if args == ('start', self.target):
                raise OSError
            return docker(*args)
        self.docker.side_effect = fail_start
        with self.assertRaises(SystemExit):
            worker.run()
        self.docker.side_effect = docker
        self.assertFalse(self.containers[self.target]['State']['Running'])
        labels = self.containers[self.target]['Config']['Labels']
        key = 'celestia.keyrotation'
        labels[key] = 'unrelated'
        self.rotate.reset_mock()
        with self.assertRaises(SystemExit):
            worker.run('resume')
        self.assertFalse(self.containers[self.target]['State']['Running'])
        labels[key] = host.journal()['id']
        worker.run('resume')
        self.assertTrue(self.containers[self.target]['State']['Running'])
        self.assertEqual(host.journal()['status'], 'Completed')
        self.rotate.assert_not_called()

    def test_failed_rollback_probe_requires_another_probe_without_database_writes(self):
        self.ready()
        self.act('rotation.run', backup='On')
        self.rotate.side_effect = [3,3,3,worker.Blocked('verification'),3]
        with patch.object(worker,'ready',side_effect=worker.Blocked('startup')), self.assertRaises(SystemExit):
            worker.run()
        self.assertTrue(self.original['State']['Running'])
        self.assertTrue(host.journal()['maintenance'])
        self.assertTrue(host.journal()['restoring'])
        self.assertEqual('Recovery required · rollback · startup', host.journal()['status'])
        self.rotate.reset_mock()
        with self.assertRaises(worker.Blocked):
            worker.run('resume')
        worker.run('rollback')
        self.rotate.assert_not_called()
        self.assertEqual(host.journal()['status'], 'Rolled back')
        self.assertFalse(host.journal()['maintenance'])

    def test_live_launch_prepares_but_never_starts_before_journal_barrier(self):
        new = 'base64:'+base64.b64encode(os.urandom(32)).decode()
        job = dict(original_key=self.old, id='a'*32, image=self.image)
        def create(*args):
            if args[0] == 'create':
                env = Path(args[args.index('--env-file')+1])
                self.assertEqual(env.stat().st_mode & 0o777, 0o600)
                self.assertIn('APP_KEY='+new, env.read_text().splitlines())
                return self.launch.side_effect(self.original, job, new, False)
            self.assertEqual(args[:2], ('network', 'connect'))
        self.docker.side_effect = create
        self.assertEqual(self.create(self.original, job, new, False), self.target)
        self.assertFalse(self.containers[self.target]['State']['Running'])
        self.assertNotIn('base64:', str(self.docker.call_args_list))
        self.assertFalse(any(row.args[0]=='start' for row in self.docker.call_args_list))
