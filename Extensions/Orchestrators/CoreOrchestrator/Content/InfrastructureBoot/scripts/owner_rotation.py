"""Single-owner Auth cutover. No API listeners run in the migration container."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

LIB = Path('/usr/local/lib/celestia-owner')
sys.path.insert(0, str(LIB))
import owner_management as host

STATE = Path('/var/lib/celestia-owner-rotation')
NAME = 'cn-owner-auth-api'
OFFLINE = 'cn-owner-auth-maintenance'
ROLE = 'auth-api'
ENV = host.ROOT/'env/auth-api.env'
NETWORKS = {'cn-data':'172.30.240.10','cn-app':'172.30.241.15'}
SPACE_FLOOR = 64 * 1024 * 1024
CID = re.compile('[0-9a-f]{64}')


class Blocked(Exception):
    pass


def require(ok):
    if not ok:
        raise Blocked('installation')


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        try:
            os.fchmod(out.fileno(),0o600)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name,path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    fd=os.open(path.parent,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(job, status, **changes):
    updated = dict(job, **changes, status=status)
    save(STATE/'job.json', json.dumps(updated).encode())
    job.update(updated)


def check_space(vault):
    # This is a minimum allowance for container and recovery metadata. The
    # operator must budget separately for InnoDB undo and the backup.
    docker_root = Path(docker('info', '--format', '{{.DockerRootDir}}'))
    require(docker_root.is_absolute())
    for directory in (STATE, ENV.parent, vault, docker_root, Path('/var/lib/mysql')):
        space = os.statvfs(directory)
        if space.f_bavail * space.f_frsize < SPACE_FLOOR or (space.f_files and space.f_favail < 32):
            raise Blocked('disk')


def docker(*args):
    return subprocess.check_output(['/usr/bin/docker',*args],stderr=subprocess.DEVNULL,
                                   timeout=60,env={'PATH':'/usr/bin:/bin'}).decode().strip()


def inspect(cid):
    row=json.loads(docker('inspect','--type=container',cid))[0]
    require(CID.fullmatch(row['Id']))
    return row


def pinned(row, job):
    require(row['Image']==job['image'] and row['Config']['Entrypoint']==['/usr/local/bin/auth-entrypoint']
            and not row['Config'].get('Cmd') and not row['HostConfig']['Privileged']
            and row['Config']['WorkingDir']=='/srv/auth')
    require(row['HostConfig']['NetworkMode']=='cn-data')
    connections=row['NetworkSettings']['Networks']
    require(set(connections)==set(NETWORKS))
    for name, address in NETWORKS.items():
        require(connections[name]['IPAMConfig']['IPv4Address']==address)
    require(row['HostConfig'].get('SecurityOpt') in (['no-new-privileges'],['no-new-privileges:true']))
    require(not row['HostConfig'].get('PortBindings') and not row['HostConfig'].get('CapAdd'))
    require(all(not m.get('RW') and m['Type']=='bind' and m['Source'].startswith(str(host.ROOT)+'/')
                for m in row['Mounts'] if m['Type']!='tmpfs'))
    require('CELESTIA_AUTH_REPLICA=1' in row['Config']['Env'])
    require(not any(s.startswith('APP_PREVIOUS_KEYS=') and s!='APP_PREVIOUS_KEYS=' for s in row['Config']['Env']))


def env_key(lines, choices, replacement):
    values=[line for line in lines if line.startswith('APP_KEY=')]
    require(len(values)==1 and values[0][8:] in choices)
    return ['APP_KEY='+replacement if line==values[0] else line for line in lines]


def launch(original, job, key, maintenance):
    # Rebuild a known replica with the original immutable image and private mounts.
    # An offline replica runs entrypoint initialization but never starts supervisord.
    conf=original['HostConfig']
    values=env_key(original['Config']['Env'],[job['original_key']],key)
    require(all('\n' not in line and '\r' not in line for line in values))
    args=['create','--name',OFFLINE if maintenance else NAME,'--security-opt','no-new-privileges',
          '--label','celestia.keyrotation='+job['id'],'--network','cn-data','--ip',NETWORKS['cn-data'],
          '--network-alias',ROLE,'--restart','no','--tmpfs','/run/auth:rw,noexec,nosuid,nodev,mode=0700']
    for value in conf.get('ExtraHosts') or []:
        args.extend(['--add-host',value])
    for m in original['Mounts']:
        if m['Type']=='bind':
            args.extend(['--mount','type=bind,src='+m['Source']+',dst='+m['Destination']+',readonly'])
    if maintenance:
        args.extend(['--mount','type=bind,src='+str(LIB/'maintenance.sh')+',dst=/usr/local/bin/run-auth,readonly'])
    if conf['CpuShares']:
        args.extend(['--cpu-shares',str(conf['CpuShares'])])
    with tempfile.NamedTemporaryFile(dir=STATE) as env:
        env.write(('\n'.join(values)+'\n').encode())
        env.flush()
        cid=docker(*args,'--env-file',env.name,job['image'])
    require(CID.fullmatch(cid))
    docker('network','connect','--ip',NETWORKS['cn-app'],'--alias',ROLE,'cn-app',cid)
    created=inspect(cid)
    require(sorted(created['Config']['Env'])==sorted(values) and created['Image']==job['image'])
    # A writable API must only start after its exact ID is durable in the journal.
    if maintenance:
        docker('start',cid)
        ready(cid, maintenance=True)
    else:
        pinned(created, job)
        require(not created['State']['Running'] and created['Name'] == '/'+NAME
                and created['Config']['Labels'].get('celestia.keyrotation') == job['id'])
    return cid


def ready(cid, maintenance=False):
    for _ in range(60):
        try:
            if maintenance:
                docker('exec','--user','www-data',cid,'test','-f','/run/auth/rotation-ready')
            else:
                docker('exec',cid,'php','-r',
                       '$s=@fsockopen("127.0.0.1",8080,$n,$m,1);if(!$s)exit(1);'
                       'fwrite($s,"GET /api/v1/discovery/endpoints?page=1&per_page=1 HTTP/1.0\\r\\nHost: localhost\\r\\n\\r\\n");'
                       'exit(str_contains(fgets($s)," 200 ")?0:1);')
            return
        except subprocess.CalledProcessError:
            time.sleep(1)
    raise Blocked('startup')


def remove_owned(job):
    ids=docker('ps','-aq','--no-trunc','--filter','label=celestia.keyrotation='+job['id']).splitlines()
    for cid in ids:
        require(CID.fullmatch(cid) and cid!=job['old_id'])
        row=inspect(cid)
        require(row['Name'] in ('/'+OFFLINE,'/'+NAME) and row['Image']==job['image'])
        if row['State']['Running']:
            docker('stop',cid)
        docker('rm',cid)


def rotate(mode,cid,old,new):
    require(CID.fullmatch(cid))
    result=subprocess.run([str(LIB/'rotate-auth-key'),mode,cid],input=(old+'\n'+new+'\n').encode(),
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=420)
    reply=result.stdout.decode('ascii').strip()
    if result.returncode:
        code=re.fullmatch(r'BLOCKED ([a-z_]{1,32})',reply)
        raise Blocked(code[1] if code else 'protocol')
    count=re.fullmatch(r'OK ([0-9]{1,16})',reply)
    require(count)
    return int(count[1])


def material(job):
    main, binding, versions, candidate=host.vault(ROLE)
    require(job['alias'] in versions and job['alias']!='current')
    backup=main.with_suffix('.retired-'+job['id'])
    if not os.path.lexists(backup):
        require(candidate==job['alias'] and versions['current']==job['old'])
        host.private_write(backup,host.credential(main))
    old=host.credential(backup).decode()
    new=host.credential(main.with_suffix('.version-'+job['alias'])).decode()
    require(hashlib.sha256(old.encode()).hexdigest()[:16]==job['old'])
    require(old!=new and versions[job['alias']]==job['new'] and host.credential(main).decode() in (old,new))
    return main,binding,old,new


def configure(main, old, new, chosen):
    require(ENV.resolve(strict=True)==ENV and stat.S_IMODE(ENV.stat().st_mode)==0o600 and ENV.stat().st_uid==host.ROOT_UID)
    lines=env_key(ENV.read_text().splitlines(),[old,new],chosen)
    save(ENV, ('\n'.join(lines)+'\n').encode())
    host.private_write(main,chosen.encode(),replace=True)


def activate(job, original, main, binding, new):
    # Once this phase is recorded, Auth may have accepted traffic. Retry only
    # the pinned replacement and bookkeeping, never the migration or rollback.
    cid = job['activating']
    require(CID.fullmatch(cid) and cid != job['old_id'] and not original['State']['Running'])
    require(original['Name'] == '/'+NAME+'-previous-'+job['id'])
    replica = inspect(cid)
    pinned(replica, job)
    require(replica['Id'] == cid and replica['Name'] == '/'+NAME
            and replica['Config']['Labels'].get('celestia.keyrotation') == job['id'])
    require(host.credential(main).decode() == new)
    require(ENV.resolve(strict=True) == ENV and stat.S_IMODE(ENV.stat().st_mode) == 0o600
            and ENV.stat().st_uid == host.ROOT_UID)
    env_key(ENV.read_text().splitlines(), [new], new)
    env_key(replica['Config']['Env'], [new], new)
    require(docker('ps','-q','--no-trunc','--filter','ancestor='+job['image']) in ('', cid))
    if not replica['State']['Running']:
        docker('start', cid)
    ready(cid)
    docker('update','--restart',job['restart'],cid)
    host.private_write(binding,b'',replace=True)
    record(job,'Completed',maintenance=False,enabled=False)


def restore(job, original, count=None):
    if original['Name']=='/'+NAME+'-previous-'+job['id']:
        docker('rename',job['old_id'],NAME)
    else:
        require(original['Name']=='/'+NAME)
    record(job,'Restarting previous Auth',restoring=True,count=count)
    docker('update','--restart',job['restart'],job['old_id'])
    if not original['State']['Running']:
        docker('start',job['old_id'])
    ready(job['old_id'])
    record(job,'Rolled back',maintenance=False,enabled=False)


def transition(job,mode):
    marker=json.loads((host.ROOT/'installed.json').read_bytes())
    require(CID.fullmatch(job['old_id']) and re.fullmatch('[a-f0-9]{32}',job['id']) and job['restart'] in host.RESTART)
    original=inspect(job['old_id'])
    require(marker['images'][ROLE]==job['image'] and CID.fullmatch(job['old_id']))
    pinned(original,job)
    main,binding,versions,candidate=host.vault(ROLE)
    old=host.credential(main).decode()
    if mode in ('inspect','migrate'):
        require(candidate==job['alias'] and candidate and versions['current']==job['old']
                and versions[candidate]==job['new'] and job['until']>=time.time())
        new=host.credential(main.with_suffix('.version-'+candidate)).decode()
        require(old!=new and original['Name']=='/'+NAME and original['State']['Running'])
        env_key(original['Config']['Env'],[old],new)
        require(ENV.resolve(strict=True)==ENV and stat.S_IMODE(ENV.stat().st_mode)==0o600 and ENV.stat().st_uid==host.ROOT_UID)
        env_key(ENV.read_text().splitlines(),[old],new)
        require(docker('ps','-q','--no-trunc','--filter','ancestor='+job['image'])==job['old_id'])
        count=rotate('preflight',job['old_id'],old,new)
        check_space(main.parent)
        if mode=='inspect':
            record(job,'Checked',count=count,checked=int(time.time()))
            return
        record(job,'Maintenance',maintenance=True)
    require(job.get('maintenance') is True)
    if job.get('restoring') or (mode=='rollback' and not job.get('writing')):
        require(mode=='rollback' and versions['current']==job['old'])
        require(ENV.resolve(strict=True)==ENV and stat.S_IMODE(ENV.stat().st_mode)==0o600 and ENV.stat().st_uid==host.ROOT_UID)
        env_key(original['Config']['Env'], [old], old)
        env_key(ENV.read_text().splitlines(), [old], old)
        remove_owned(job)
        restore(job,original,job.get('count'))
        return
    main,binding,old,new=material(job)
    env_key(original['Config']['Env'],[old],new)
    if job.get('activating'):
        require(mode=='resume')
        activate(job,original,main,binding,new)
        return
    # This value stays in memory and never enters the journal.
    launch_config=dict(job,original_key=old)
    previous=NAME+'-previous-'+job['id']
    require(original['Name'] in ('/'+NAME,'/'+previous))
    docker('update','--restart','no',job['old_id'])
    if original['State']['Running']:
        docker('stop',job['old_id'])
    if original['Name']=='/'+NAME:
        docker('rename',job['old_id'],previous)
    remove_owned(job)
    require(not docker('ps','-q','--filter','ancestor='+job['image']))
    cid=launch(original,launch_config,old,True)
    if not job.get('writing'):
        # Drain the race between the online check and stopping the old writers.
        # A late challenge must allow the unchanged original to restart directly.
        rotate('preflight',cid,old,new)
        check_space(main.parent)
    record(job,'Re-encrypting' if mode!='rollback' else 'Rolling back',writing=True)
    count=rotate(mode,cid,old,new)
    remove_owned(job)
    if mode=='rollback':
        configure(main,old,new,old)
        restore(job,inspect(job['old_id']),count)
        return
    configure(main,old,new,new)
    record(job,'Verifying',count=count)
    # Verify under the target environment before accepting new requests or jobs.
    cid=launch(original,launch_config,new,True)
    require(rotate('verify',cid,old,new)==count)
    remove_owned(job)
    cid=launch(original,launch_config,new,False)
    record(job,'Starting new Auth',activating=cid)
    activate(job,inspect(job['old_id']),main,binding,new)


def run(mode=None):
    with (host.ROOT/'.deployment.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        job=host.journal()
        if mode:
            require(mode in ('resume','rollback') and job.get('maintenance') is True)
            require(not job.get('activating') or mode=='resume')
            require(not job.get('restoring') or mode=='rollback')
        else:
            require(job['status']=='Queued' and job['enabled'] is True)
            mode=job['mode']
            require(mode in ('inspect','migrate'))
        try:
            transition(job,mode)
        except Exception as exc:
            code=str(exc) if isinstance(exc,Blocked) else 'host'
            if job.get('maintenance') and mode=='migrate' and not job.get('activating'):
                try:
                    transition(job,'rollback')
                    record(job,'Rolled back · '+code)
                    return
                except Exception as recovery_error:
                    code = str(recovery_error) if isinstance(recovery_error, Blocked) else 'host'
            if job.get('maintenance'):
                action = 'resume' if job.get('activating') else 'rollback' if job.get('restoring') else ''
                status = 'Recovery required' + (' · ' + action if action else '')
            else:
                status = 'Blocked'
            record(job,status+' · '+code)
            raise SystemExit(1) from None


if __name__=='__main__':
    os.umask(0o077)
    run(sys.argv[1] if len(sys.argv)==2 else None)
