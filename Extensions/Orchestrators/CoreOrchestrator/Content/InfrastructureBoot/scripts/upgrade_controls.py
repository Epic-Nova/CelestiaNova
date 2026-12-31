"""Upgrade the stock Primary dashboard modules and load the installed Plan catalog."""
import argparse
import base64
import fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

NAME = 'cn-owner-celestia'
BASE = Path('/opt/infrastructureboot')
ORIGINAL = {
    'dashboard.py': ['1d00956f64fde937dcfdd1e3a659172a4c45e965c51186773d4dfc1f9bb28a76',
                         '3a658c43948ec7b9215ec68fda85c898a06f3bd1ee28b1b8e2a21dc50c4103a7','37f8f9175edb2fef814bf64e7b0c06f9c03ea3f57c6da1de6486e37442a971e5',
                     '898e053dec4158eca304a72f212a624d46aae0e015df3160805f0ed9124c17fb'],
    'dashboard_sites.py': ['8d15fc3a30e6bb630169b986677b50a8755b8ede9ec56555b80c6e2322aada03',
                           'c0bd7013f614b164c429a8093c32d029b85543edfdc92852722ff11367727363'],
    'dashboard_ops_worker.py': ['b91ff50a39ee258888c35f496493e565107c5693770c319e6db9e27571bc6f1e',
                                '362df852063254a0b45982413ba79dd024f2b3e7d10f2709f332e1686300c6fe'],
    # cb3f8da shipped with server builds. The inventory-only repair updated
    # dashboard.py independently, leaving this module at its original revision.
    'owner_dashboard.py': ['ad5e32179791eb9fc7595bbd5ac40c06f394c491ceabde4d01b466d84d202924',
                         'f36f5b83edd32ef2c777f5d17ca02068b734a4a1b2d7aa04cf50ebb3de41f4b3',
                           '3e400c3c079de36e11eadcb73cb951b2dce33a313526c26d0f36a1fe7fd70aa0'],
    'dashboard-menus.json': ['45bd1b475bc04ad3cab2c635815d2ef8b923ba29ebebcf0a9ed0c6e18866ec03'],
}


def replace(path, data, info):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        os.fchown(out.fileno(),info.st_uid,info.st_gid)
        os.fchmod(out.fileno(),stat.S_IMODE(info.st_mode))
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def patch_modules(payload, restore=False, uid=0):
    changes=[]
    for name, known in ORIGINAL.items():
        if restore and restore is not True and name not in restore:
            continue
        path=BASE/name
        info=path.lstat()
        if path.resolve(strict=True)!=path or info.st_uid!=uid or not stat.S_ISREG(info.st_mode):
            raise RuntimeError('Unexpected module location')
        old=path.read_bytes()
        new=base64.b64decode(payload[name], validate=True)
        backup=path.with_suffix(path.suffix+'.pre-'+hashlib.sha256(new).hexdigest()[:12])
        if restore:
            if old!=new or not backup.exists():
                continue
            new=backup.read_bytes()
            if hashlib.sha256(new).hexdigest() not in known:
                raise RuntimeError('Unknown rollback file')
        elif old==new:
            continue
        elif hashlib.sha256(old).hexdigest() not in known:
            raise RuntimeError(f'Unrecognized installed module {name} sha256={hashlib.sha256(old).hexdigest()}. No modules changed.')
        elif backup.exists() or backup.is_symlink():
            raise RuntimeError(f'Existing backup {backup.name}. No modules changed. Preserve the backup for review.')
        if name.endswith('.py'):
            compile(new,name,'exec')
        else:
            json.loads(new)
        changes.append((path,backup,info,new))
    saved=[]
    try:
        for path,backup,info,new in changes:
            if restore:
                os.replace(backup,path)
            else:
                os.link(path,backup)
                saved.append((path,backup))
                replace(path,new,info)
    except BaseException:
        for path,backup in reversed(saved):
            if path.samefile(backup):
                backup.unlink()
            else:
                os.replace(backup,path)
        raise
    print(json.dumps([p.name for p,_,_,_ in changes]))


def docker(*args, data=None):
    return subprocess.check_output(['docker',*args],input=data,timeout=90).decode().strip()


def restart():
    docker('restart', NAME)
    for _ in range(45):
        time.sleep(2)
        if docker('inspect','--format','{{.State.Health.Status}}',NAME)=='healthy':
            return
    raise RuntimeError('Primary health timeout')


def upgrade(root, payload, program):
    path=root/'secrets/celestia/dashboard-owner.json'
    info=path.lstat()
    if path.resolve(strict=True)!=path or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600:
        raise RuntimeError('Check private dashboard configuration')
    raw=path.read_bytes()
    cfg=json.loads(raw)
    marker=json.loads((root/'installed.json').read_bytes())
    if (marker.get('initial_account')!=cfg['account'] or
        docker('inspect','--format','{{.State.Health.Status}}',NAME)!='healthy'):
        raise RuntimeError('Check installation identity and Primary health')
    cfg['catalog']=public_catalog(marker)
    nginx=root/'nginx.conf'
    if nginx.exists() and 'ssl_certificate /etc/celestia-owner/secrets/edge/mail-admin.crt;' in nginx.read_text():
        cfg['catalog']['mail_admin']=True
    cfg['packages']=marker['images']
    if set(cfg['catalog']['packages'])!=set(cfg['packages']):
        raise RuntimeError('Invalid package metadata')
    # Never infer a different public delegation from DNS during an upgrade.
    zone=cfg['zones'].get('epicnova.net',{})
    pair=zone.get('nameservers',[])
    if (zone.get('network')=='first' and len(pair)==2 and 'cloudflare_nameservers' not in zone
            and all(re.fullmatch(r'[a-z0-9-]+\.ns\.cloudflare\.com',n) for n in pair)):
        zone.update(cloudflare_nameservers=pair,nameservers=['mirai.epicnova.net'])
    def update(restore):
        command=program+"\npatch_modules("+repr(payload)+","+repr(restore)+")"
        return json.loads(docker('exec','-i','-u','0',NAME,'python3','-IB','-',data=command.encode()))
    signal.signal(signal.SIGHUP,signal.SIG_IGN)
    changes=update(False)
    try:
        if path.read_bytes()!=raw:
            raise RuntimeError('Owner configuration changed')
        if changes or cfg!=json.loads(raw):
            replace(path,json.dumps(cfg).encode(),info)
            print('Restarting the Primary. Existing websites remain online.',flush=True)
            restart()
        count=docker('exec', NAME,'python3','-IBc',
                     "import json; d=json.load(open('/state/dashboard/dashboard.json')); "
                     "print(len(d['catalog']['packages']))")
        if int(count)!=len(cfg['packages']):
            raise RuntimeError('Catalog mismatch')
        print('Primary healthy. Installed package count:',count)
    except BaseException:
        print('Restoring previous controls.',file=sys.stderr)
        if path.read_bytes()==json.dumps(cfg).encode():
            replace(path,raw,info)
        if changes:
            update(changes)
        restart()
        raise


def send(workspace):
    import owner
    import owner_receiver
    cfg=json.loads(owner.private(workspace,'owner.json'))
    pin=workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity=Path(cfg['identity']).expanduser()
    if not identity.is_absolute():
        raise ValueError('Check owner identity')
    folder=Path(__file__).resolve().parents[1]/'deploy/celestia'
    payload={name:base64.b64encode((folder/name).read_bytes()).decode() for name in ORIGINAL}
    program=Path(__file__).read_text().split('\ndef send(')[0]
    remote=program+'\n'+inspect.getsource(owner_receiver.public_catalog)+"""
root=Path('/etc/celestia-owner')
with (root/'.deployment.lock').open('a') as lock, (root/'.dns-policy.lock').open('a') as dns:
    for f in (lock,dns):
        fcntl.flock(f,fcntl.LOCK_EX | fcntl.LOCK_NB)
    upgrade(root, """+repr(payload)+","+repr(program)+")"
    with owner.bootstrap.owner_connection(identity,pin) as ssh:
        subprocess.run([*ssh,'sudo -n /usr/bin/python3 -IB -'],input=remote.encode(),
                       env=owner.bootstrap.fido_env(),check=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    send(parser.parse_args().workspace.expanduser().resolve())
