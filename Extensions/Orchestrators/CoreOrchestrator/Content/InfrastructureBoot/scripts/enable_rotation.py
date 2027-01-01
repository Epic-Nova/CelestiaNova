"""Install or recover the single-host Auth APP_KEY rotation worker over the owner VPN."""
import argparse
import base64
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

LIB=Path('/usr/local/lib/celestia-owner')
STATE=Path('/var/lib/celestia-owner-rotation')
UNIT=Path('/etc/systemd/system/celestia-auth-rotation.service')
SERVICE="""[Unit]
Description=Celestia Auth key rotation
After=docker.service
Requires=docker.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB /usr/local/lib/celestia-owner/owner_rotation.py
TimeoutStartSec=30min
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
LimitCORE=0
RestrictAddressFamilies=AF_UNIX
ReadWritePaths=/etc/celestia-owner/native/vault /etc/celestia-owner/.deployment.lock /etc/celestia-owner/env /var/lib/celestia-owner-rotation
StandardOutput=null
StandardError=null
"""
OFFLINE=b'#!/bin/sh\nset -eu\ntouch /run/auth/rotation-ready\nexec sleep 86400\n'


def check(ok,reason):
    if not ok:
        raise RuntimeError(reason)


def trusted(path):
    info=path.lstat()
    check(path.resolve(strict=True)==path and info.st_uid==0 and not info.st_mode & 0o022,
          'Unsafe path: '+path.name)


def install(payload, rust, worker):
    trusted(LIB)
    trusted(LIB/'owner_management.py')
    check(hashlib.sha256((LIB/'owner_management.py').read_bytes()).hexdigest()==worker,
          'Run upgrade_controls.py --management first')
    root=Path('/etc/celestia-owner')
    with (root/'.deployment.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.path.insert(0,str(LIB))
        import owner_management as host
        check(host.inspect({'auth-api'}).get('auth-api',{}).get('status')=='running','Expected running Auth API')
        if not Path('/usr/bin/rustc').is_file():
            check(rust,'Install rustc on the server or use --install-rust')
            subprocess.run(['/usr/bin/apt-get','install','-y','--no-install-recommends','rustc'],
                           env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','DEBIAN_FRONTEND':'noninteractive'},check=True)
        files={LIB/name:base64.b64decode(value,validate=True) for name,value in payload.items()}
        files[LIB/'maintenance.sh']=OFFLINE
        files[UNIT]=SERVICE.encode()
        compile(files[LIB/'owner_rotation.py'],'owner_rotation.py','exec')
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'rotate-auth-key.rs'
            src.write_bytes(files[LIB/src.name])
            subprocess.run(['/usr/bin/rustc','--edition','2021','-O',src,'-o',src.with_suffix('')],check=True)
            files[LIB/'rotate-auth-key']=src.with_suffix('').read_bytes()
        STATE.mkdir(exist_ok=True,mode=0o700)
        trusted(STATE)
        check(stat.S_IMODE(STATE.stat().st_mode)==0o700,'Check private rotation directory')
        if (STATE/'job.json').exists():
            check(not host.journal().get('maintenance'),'Recover interrupted maintenance first')
        for path,value in files.items():
            trusted(path.parent)
            if os.path.lexists(path):
                trusted(path)
                check(path.is_file() and path.read_bytes()==value,'Unexpected installed worker file: '+path.name)
        for path,value in files.items():
            if not path.exists():
                with path.open('xb') as f:
                    f.write(value)
                    os.fchmod(f.fileno(),0o755 if path.name in ('maintenance.sh','rotate-auth-key') else 0o644)
        subprocess.run(['/usr/bin/systemctl','daemon-reload'],check=True)
        if not (STATE/'job.json').exists():
            host.save_job(dict(enabled=False,status='Off'))
        print('Rotation worker installed. In Advanced, open KeyForge and select auth-api.')


def remote(mode, payload, rust, worker):
    os.umask(0o077)
    if mode=='install':
        return install(payload,rust,worker)
    trusted(LIB)
    trusted(LIB/'owner_management.py')
    sys.path.insert(0,str(LIB))
    import owner_management as host
    if mode in ('resume','rollback'):
        trusted(LIB/'owner_rotation.py')
        subprocess.run(['/usr/bin/python3','-IB',LIB/'owner_rotation.py',mode],check=True)
    job=host.journal()
    print('Auth key rotation',job['status'],'· records',job.get('count','–'))


def sources():
    import owner_sources
    here=Path(__file__).resolve().parent
    example=json.loads((here.parent/'examples/ubuntu22-owner.infraboot').read_bytes())
    source=next(n['source'] for n in example['nodes'] if n['id']=='auth-api')
    sha=source['ref']
    check(re.fullmatch('[a-f0-9]{40}',sha) and source['repository']=='https://github.com/Epic-Nova/Auth-API.git',
          'Check the bundled Auth API pin')
    coordinator=here.parents[3]/'Database/MariaDBOrchestrator/Content/InfrastructureBoot/rotate-auth-key.rs'
    files={p.name:p.read_bytes() for p in (here/'owner_rotation.py',coordinator)}
    with tempfile.TemporaryDirectory() as tmp:
        owner_sources.git('init','-q',directory=tmp)
        owner_sources.git('fetch','-q','--depth=1',source['repository'],sha,directory=tmp)
        for rel in ['app/Services/Authentication/ApplicationKeyRotation.php','scripts/rotate-app-key.php']:
            files[Path(rel).name]=owner_sources.git('show',sha+':'+rel,directory=tmp)
    return {key:base64.b64encode(val).decode() for key,val in files.items()}


def send(args):
    import owner
    root=args.workspace.expanduser().resolve()
    cfg=json.loads(owner.private(root,'owner.json'))
    pin=root/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity=Path(cfg['identity']).expanduser()
    check(identity.is_absolute(),'Check owner identity')
    worker=hashlib.sha256(Path(__file__).with_name('owner_management.py').read_bytes()).hexdigest()
    payload=sources() if args.mode=='install' else {}
    program=Path(__file__).read_text().split('\ndef sources(')[0]
    program+='\nremote'+repr((args.mode,payload,args.install_rust,worker))
    with owner.bootstrap.owner_connection(identity,pin) as ssh:
        subprocess.run([*ssh,'sudo -n /usr/bin/python3 -IB -'],input=program.encode(),
                       env=owner.bootstrap.fido_env(),check=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    parser.add_argument('--install-rust',action='store_true',help='Install Ubuntu rustc if missing')
    modes=parser.add_mutually_exclusive_group()
    for name in ('status','resume','rollback'):
        modes.add_argument('--'+name,dest='mode',action='store_const',const=name)
    parser.set_defaults(mode='install')
    send(parser.parse_args())
