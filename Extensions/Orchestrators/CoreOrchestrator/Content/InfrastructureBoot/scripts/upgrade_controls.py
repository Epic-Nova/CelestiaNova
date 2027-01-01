"""Upgrade the stock Primary dashboard modules and load the installed Plan catalog."""
import argparse
import base64
import fcntl
import hashlib
import inspect
import ipaddress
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
    'dashboard_traefik.py': [],
    'network_directory.py': [],
    'mesh_control.py': ['eb766ab3491e52bb003ed97441cb94bdabb907f2c4c8cda37e98ff7c875712ee'],
    'dashboard_servers.py': [],
    'dashboard_storage.py': [],
    'dashboard_dns.py': [],
    'server_registry.py': ['1efe11cce6f9b3909c5763539f2c5da37a55f6005b4572652094715ddce502f8',
                           'e9afe37f528ca6d81da1e2cca1682c9409faef066374b6af1603503d5ce01fdd'],
    'dashboard_ops.py': ['66375c2cb095849f6927b0e18e5cf5bbe1f926f85d584dedf12f3dd005071e48'],
    'dashboard-menus.schema.json': ['3e7949ddae435a0d02700313d67318b4f5776df3974c730ed29e4004b354146e',
                                    '1217a5c1746702ca6ec14d3221985e31df4ce22884610f717e51fb34a4313418',
                                    '8584ab3a89de980dbcba67ff1756952f5420e3150a251f438265352eebeaea3f'],
    'dashboard_keys.py': ['6ee5c288229c783093095e96cf15e31135049db7beac4fdc5c79ebc3a30e979e',
                          'd01284053fd2dfb0281235495487b7c8ef103ed043fd417e6bf27e8975effa0a',
                          '73e6095626a01184236bf21daba65d05d041abd20b60f7f57d77c859d4d3761d'],
    'dashboard.py': ['544458246cc4ebe07c777027f23d3e6bbc432dfa3b83cbb2f53d3f48096f471b',
                     'a24ccf8147a06a08990e6013f9aa5d2ffdd4a0d5e79c734654409af85cd35639',
                     '1f4193820d4c52a0b1ffdd1a1d0f3a9960b8483f7febfba12318f602ab8357e2',
                     '57fb882d94d019c6100fdc668ab80643d4c7dbf78d93ae926de1757bb60d2015',
                     'a7787f217e73832aae9d230b4d32655280cb2a9feace5270615175e723a21321',
                     'fc6d558980751d10c1e51e5a45045f89e5e40743e6068186d2029c03ab628a55','5b67ad2b7ca8af3005223762756bd6da4c57a4e666cd48c4be10756e1779f9e2','c8e80ae9860a1416005e3b3a683b691ecacb4e5c230f6fc09500aea5c5357193','1d00956f64fde937dcfdd1e3a659172a4c45e965c51186773d4dfc1f9bb28a76',
                         '3a658c43948ec7b9215ec68fda85c898a06f3bd1ee28b1b8e2a21dc50c4103a7','37f8f9175edb2fef814bf64e7b0c06f9c03ea3f57c6da1de6486e37442a971e5',
                     '898e053dec4158eca304a72f212a624d46aae0e015df3160805f0ed9124c17fb',
                     'caa8fed889152957cb08276dd9f977e73de9b7a5d88ee843e6be4fde83ce41d8',
                     '97d40ed2501fba68aaedee0b6e9d97ca178eb2900f9d4db9c3f28014c4dfc0b3',
                     '95c06baf699d795ab6116afdccfd522b7274215c79bc0dfff17e8e10a4da0547'],
    'dashboard_sites.py': ['6c32026868a6bb20156c2e4b1b9926d618cc5811823f1dac577a255b7949dd71',
                           '8d15fc3a30e6bb630169b986677b50a8755b8ede9ec56555b80c6e2322aada03',
                           'c0bd7013f614b164c429a8093c32d029b85543edfdc92852722ff11367727363',
                           'c24c97adb568d88fba1084b960f275a2df74c3f7764388c5649dacc9de9db0f9'],
    'dashboard_ops_worker.py': ['b91ff50a39ee258888c35f496493e565107c5693770c319e6db9e27571bc6f1e',
                                '362df852063254a0b45982413ba79dd024f2b3e7d10f2709f332e1686300c6fe'],
    # cb3f8da shipped with server builds. The inventory-only repair updated
    # dashboard.py independently, leaving this module at its original revision.
    'owner_dashboard.py': ['8b4294b0a62dd46748876814667b6b02f6a5016adb970bcc408d7d687600b0be',
                           '37e0319f59baf782901343a0368c68868c8dd3704a1c54cfd34a4b91ffe9c134',
                           '3d8d32c17bfc4aebd8ed972f53b1e70d8db4e057de2e3f0a8d41f437d74bac8f','474b02989915535b4506ce35aaf38404511e3fda067b9dd74606710a18420eb0','ad5e32179791eb9fc7595bbd5ac40c06f394c491ceabde4d01b466d84d202924',
                         'f36f5b83edd32ef2c777f5d17ca02068b734a4a1b2d7aa04cf50ebb3de41f4b3',
                           '3e400c3c079de36e11eadcb73cb951b2dce33a313526c26d0f36a1fe7fd70aa0',
                           'f461028845b15097a4bdaebf0c975fd2f646b14e09170eea85cc39f2eed2fbb3',
                           'e1f5971f0e5d7154ad49927cc0b572522c7f5feeef9ada616c89fec2e4a1f95a'],
    'dashboard-menus.json': ['690df6882e49dddea41dca72bcbc63d312c69096ce1e6d4295fc5d43c55ddcde',
                             '4b901bd9771ef2fb57495a1ac7a319dbda1a5fecd14ba1ceecb68244ac1668d8',
                     '7695adeb3fbb27b63746d9a362a8aaf3cf47a485411e2af8a75a6fc6462c9d3e',
                             '5a0e3e2d1481d87c0a34bf84043796aaf2676ecb4044a2757b1cc16b5e6ffb2a','d75028201cf148038a7d6bed6a947fe1bbd5fa1666a35e8b4c0a68783884d784','45bd1b475bc04ad3cab2c635815d2ef8b923ba29ebebcf0a9ed0c6e18866ec03',
                             '0f3e65c84a19281bc395d0e5534f7b3858375c2a5eb4c9a402279064daea75ff',
                             '4c6b9488faa206696167e37d59b8d5140b65ea9ef0effdf038e548263492c71b'],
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
        if not known and not os.path.lexists(path):
            if restore:
                continue
            new=base64.b64decode(payload[name], validate=True)
            compile(new,name,'exec')
            changes.append((path,None,None,new))
            continue
        info=path.lstat()
        if path.resolve(strict=True)!=path or info.st_uid!=uid or not stat.S_ISREG(info.st_mode):
            raise RuntimeError('Unexpected module location')
        old=path.read_bytes()
        new=base64.b64decode(payload[name], validate=True)
        backup=path.with_suffix(path.suffix+'.pre-'+hashlib.sha256(new).hexdigest()[:12])
        if restore and not known and old==new:
            changes.append((path,None,None,new))
            continue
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
            if backup is None:
                if restore:
                    path.unlink()
                else:
                    with path.open('xb') as f:
                        saved.append((path,None))
                        f.write(new)
                        os.fchmod(f.fileno(),0o644)
            elif restore:
                os.replace(backup,path)
            else:
                os.link(path,backup)
                saved.append((path,backup))
                replace(path,new,info)
    except BaseException:
        for path,backup in reversed(saved):
            if backup is None:
                path.unlink()
            elif path.samefile(backup):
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


# Jammy systemd 249 resolves SocketGroup through NSS even for a numeric GID.
# Assign the container GID after bind on every activation without a host group.
SOCKET_UNIT = """[Unit]
Description=Celestia owner service controls
[Socket]
ListenStream=/etc/celestia-owner/secrets/celestia/manage.sock
Accept=yes
SocketMode=0660
ExecStartPost=/usr/bin/chgrp -h +10001 /etc/celestia-owner/secrets/celestia/manage.sock
RemoveOnStop=yes
MaxConnections=16
[Install]
WantedBy=sockets.target
"""
LEGACY_SOCKET = SOCKET_UNIT.replace('ExecStartPost=/usr/bin/chgrp -h +10001 /etc/celestia-owner/secrets/celestia/manage.sock', 'SocketGroup=10001')
SERVICE_UNIT = """[Unit]
Description=Celestia owner service request
[Service]
ExecStart=/usr/bin/python3 -IB /usr/local/lib/celestia-owner/owner_management.py
StandardInput=socket
StandardOutput=null
StandardError=null
RuntimeMaxSec=12
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX
ReadWritePaths=/etc/celestia-owner/native/vault /etc/celestia-owner/.deployment.lock -/var/lib/celestia-owner-rotation -/var/lib/celestia-owner-builds/queue
"""


def start_management(path):
    unit = 'celestia-owner-management.socket'
    since = int(time.time()) - 1
    try:
        subprocess.run(['systemctl','enable','--now',unit],check=True)
        info = path.lstat()
        if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0 or info.st_gid != 10001
                or stat.S_IMODE(info.st_mode) != 0o660):
            raise RuntimeError('Expected manage.sock owned by root:10001 with mode 0660')
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        # Capture evidence before the rollback removes the unit and reloads systemd.
        print('Management socket failed. Server diagnostics before rollback:',file=sys.stderr,flush=True)
        for command in (
            ['systemctl','show',unit,'-p','LoadState,ActiveState,SubState,Result,Listen'],
            ['journalctl','--no-pager','-o','cat','--since','@'+str(since),'-u',unit,'-n','16'],
        ):
            try:
                subprocess.run(command,stdout=sys.stderr,timeout=6,check=False)
            except (OSError, subprocess.TimeoutExpired):
                print(command[0]+' unavailable',file=sys.stderr)
        raise RuntimeError('Cannot start '+unit+' ('+str(error)+')') from None


def install_management(root, worker, created, replaced):
    vault=root/'native/vault'
    if (vault.resolve(strict=True)!=vault or vault.stat().st_uid!=10001
            or not vault.is_dir() or stat.S_IMODE(vault.stat().st_mode)!=0o700):
        raise RuntimeError('Check the native owner vault before enabling management')
    folder = Path('/usr/local/lib/celestia-owner')
    folder.mkdir(mode=0o755, exist_ok=True)
    socket_path = root/'secrets/celestia/manage.sock'
    if (socket_path.exists() or socket_path.is_symlink()) and (
            socket_path.resolve() != socket_path or not socket_path.is_socket() or socket_path.stat().st_uid):
        raise RuntimeError('Unexpected management socket')
    unit = 'celestia-owner-management'
    files = {Path('/etc/systemd/system/'+unit+'.socket'): SOCKET_UNIT.encode(),
             Path('/etc/systemd/system/'+unit+'@.service'): SERVICE_UNIT.encode()}
    for name in ('owner_management.py', 'owner_mail.py'):
        source = base64.b64decode(worker[name], validate=True)
        compile(source, name, 'exec')
        files[folder/name] = source
    for path, data in files.items():
        parent=path.parent.stat()
        if path.parent.resolve()!=path.parent or parent.st_uid or parent.st_mode & 0o022:
            raise RuntimeError('Unsafe management installation directory')
        if path.exists() or path.is_symlink():
            if (path.is_symlink() or not path.is_file() or path.stat().st_uid or
                    path.stat().st_nlink!=1 or path.stat().st_mode & 0o022):
                raise RuntimeError('Unexpected management file: '+path.name)
            old = path.read_bytes()
            if old == data:
                continue
            if (path.name == 'owner_management.py' and hashlib.sha256(old).hexdigest() in (
                    '90bc1b3e9aa50e5755dcd3eea05a48d0b4ac15f3c98257230e52058de53676a9',
                    '5f12b80989bdd4cb2c7949c0dd7507b9cb95188a8b07b76098ae71759354b9f0',
                    '515832f9f2d84ecdf5abe1c39bd0296afbbb2e31f0fe3c03ccb78d36460e780d')
                    or path.name == unit+'.socket' and old == LEGACY_SOCKET.encode()):
                replaced[path] = (old, path.stat(), data)
            else:
                raise RuntimeError('Unexpected management file: '+path.name)
    existing=[p for p in files if p.exists()]
    # Older management installations have both units and the worker but no mail module.
    if existing and set(files) - set(existing) - {folder/'owner_mail.py'}:
        raise RuntimeError('Partial management installation. Review the existing service first.')
    if not existing and socket_path.exists():
        raise RuntimeError('Unrecognized management socket')
    for path, data in files.items():
        if path not in existing:
            with path.open('xb') as out:
                created.append(path)
                out.write(data)
                os.fchmod(out.fileno(),0o644)
    if existing:
        for path, (old, info, data) in replaced.items():
            if path.read_bytes() != old:
                raise RuntimeError('Management installation changed')
            replace(path, data, info)
        if any(p.suffix == '.socket' for p in replaced):
            subprocess.run(['systemctl','daemon-reload'],check=True)
            subprocess.run(['systemctl','restart',unit+'.socket'],check=True)
        start_management(socket_path)
        return
    subprocess.run(['systemctl','daemon-reload'],check=True)
    start_management(socket_path)


def validate_storage_receipt(receipt):
    if (not isinstance(receipt,dict) or set(receipt)!={'version','public_ip','checked_at'}
            or type(receipt['version']) is not int or receipt['version']!=1
            or type(receipt['checked_at']) is not int or not -30<=time.time()-receipt['checked_at']<=900
            or not isinstance(receipt['public_ip'],str) or not re.fullmatch(r'[0-9.]{7,15}',receipt['public_ip'])):
        raise RuntimeError('Run the storage verification again and use its fresh receipt.')


def storage_container(name, service=None):
    """Collect no environment variables, mounts, image history or labels beyond Compose identity."""
    document=docker('inspect','--type','container','--format',
        '{{.Image}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} '
        '{{if .HostConfig.PortBindings}}published{{else}}private{{end}} '
        '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}', name)
    row=document.split()
    if (len(row)<4 or not re.fullmatch('sha256:[0-9a-f]{64}',row[0]) or row[1]!='true' or row[2] not in ('healthy','none')
            or row[3]!=('published' if service=='storage-vpn' else 'private')
            or (service and row[4:]!=['cn-storage',service])):
        raise RuntimeError('Check the running storage deployment and private port bindings.')
    return row[0]


def storage_inventory(cfg, previous, receipt=None):
    """Link the tested overlay to this inventory, without changing the owner installation marker."""
    if receipt is not None:
        validate_storage_receipt(receipt)
        if receipt['public_ip']!=cfg.get('public_ip'):
            raise RuntimeError('The verified ingress is not this owner host.')
    elif not previous:
        return
    try:
        # Receipt is an operator's local check result. Verify live identities independently on the host.
        pins={role:storage_container('cn-storage-'+role+'-1',role) for role in
              ('storage-api','cdn','storage-vpn','storage-access','storage-uplink')}
        pins['package-service']=storage_container('cn-owner-package-service')
        if (cfg['packages'].get('package-service','').rsplit('@',1)[-1]!=pins['package-service']
                or any(role in cfg['packages'] for role in ('storage-api','cdn'))):
            raise RuntimeError('The storage layout no longer matches the original package service.')
        if receipt is None and (not isinstance(previous,dict) or previous.get('pins')!=pins
                                or previous.get('public_ip')!=cfg.get('public_ip')):
            raise RuntimeError('Storage deployment changed.')
    except (RuntimeError,subprocess.SubprocessError):
        if receipt is not None:
            raise
        print('Storage access returned to planned. Verify the current deployment before registering it again.')
        return
    catalog=cfg['catalog']
    catalog['storage_overlay']=dict(pins=pins,**receipt) if receipt is not None else previous
    policies=catalog['service_access']={}
    for role,host in [('storage-api','storage.api.epicnova.net'),('cdn','cdn.epicnova.net'),('package-service',None)]:
        if role!='package-service':
            cfg['packages'][role]=pins[role]
            catalog['packages'][role]=dict(digest=pins[role])
            catalog['containers'][role]='cn-storage-'+role+'-1'
        policies[role]=dict(state='configured',tested=True,vpn_profile='storage',vpn_scope='Shared',
                            vpn_ip='10.77.242.1',vpn_urls=[],public_urls=['https://'+host] if host else [],
                            api_access='public' if role=='storage-api' else 'vpn',
                            delivery_access='public' if role=='cdn' else 'none')


def add_zones(cfg, additions):
    # A signed-in UI can create projects inside a zone. Only an explicit owner
    # SSH operation may expand the list of zones trusted by the site worker.
    validate_zones(additions)
    existing = cfg['zones']
    merged = dict(existing)
    for name, zone in additions.items():
        if name in existing:
            if zone != existing[name]:
                raise ValueError('Existing zone policy differs for '+name+'. Review it separately.')
            continue
        if any(name.endswith('.'+parent) and rule.get('subdomains',False)
               and rule['network'] != zone['network'] for parent,rule in existing.items()):
            raise ValueError('Review the existing parent zone before reassigning its subdomains.')
        if zone['network']=='internal' and any(
                not ipaddress.ip_address(address).is_private or ipaddress.ip_address(address).is_loopback
                for address in zone['addresses']):
            raise ValueError('Use private addresses for an internal site.')
        merged[name]=zone
    validate_zones(merged)
    cfg['zones']=merged
    print('Hosting zones checked:', ', '.join(sorted(additions)),flush=True)


def upgrade(root, payload, program, worker=None, receipt=None, zones=None):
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
    previous=cfg.get('catalog',{}).get('storage_overlay')
    cfg['catalog']=public_catalog(marker)
    nginx=root/'nginx.conf'
    if nginx.exists() and 'ssl_certificate /etc/celestia-owner/secrets/edge/mail-admin.crt;' in nginx.read_text():
        cfg['catalog']['mail_admin']=True
    cfg['packages']=dict(marker['images'])
    if set(cfg['catalog']['packages'])!=set(cfg['packages']):
        raise RuntimeError('Invalid package metadata')
    storage_inventory(cfg,previous,receipt)
    # Never infer a different public delegation from DNS during an upgrade.
    zone=cfg['zones'].get('epicnova.net',{})
    pair=zone.get('nameservers',[])
    if (zone.get('network')=='first' and len(pair)==2 and 'cloudflare_nameservers' not in zone
            and all(re.fullmatch(r'[a-z0-9-]+\.ns\.cloudflare\.com',n) for n in pair)):
        zone.update(cloudflare_nameservers=pair,nameservers=['mirai.epicnova.net'])
    if zones is not None:
        add_zones(cfg,zones)
    def update(restore):
        command=program+"\npatch_modules("+repr(payload)+","+repr(restore)+")"
        return json.loads(docker('exec','-i','-u','0',NAME,'python3','-IB','-',data=command.encode()))
    signal.signal(signal.SIGHUP,signal.SIG_IGN)
    changes=update(False)
    created=[]
    replaced={}
    try:
        if worker:
            install_management(root, worker, created, replaced)
            cfg['mail_controls'] = 'stalwart' in cfg['packages']
        if path.read_bytes()!=raw:
            raise RuntimeError('Owner configuration changed')
        if changes or worker or cfg!=json.loads(raw):
            replace(path,json.dumps(cfg).encode(),info)
            print('Restarting the Primary. Existing websites remain online.',flush=True)
            restart()
        count=docker('exec', NAME,'python3','-IBc',
                     "import json; d=json.load(open('/state/dashboard/dashboard.json')); "
                     "print(len(d['catalog']['packages']))")
        if int(count)!=len(cfg['packages']):
            raise RuntimeError('Catalog mismatch')
        if worker:
            probe = docker('exec', NAME,'python3','-IBc',
                     "import sys,json; sys.path.insert(0,'/opt/infrastructureboot'); import dashboard; "
                     "d=json.load(open('/state/dashboard/dashboard.json')); account=next(iter(d['operators'])); "
                     "access=d['operators'][account]; assert access['management']; "
                     "assert access.get('mail', False) == ('stalwart' in d['packages']); rows=dashboard.management(account); "
                     "print(len(rows),sum('versions' in row for row in rows.values()))")
            count_services, keysets=map(int,probe.split())
            if not count_services:
                raise RuntimeError('No matching installed containers')
            print('Service controls verified:',count_services,'containers,',keysets,'Laravel key sets')
        print('Primary healthy. Installed package count:',count)
    except BaseException:
        print('Restoring previous controls.',file=sys.stderr)
        for p,(old,prior,updated) in replaced.items():
            if p.is_file() and not p.is_symlink() and p.read_bytes()==updated:
                replace(p,old,prior)
        if any(p.suffix == '.socket' for p in replaced):
            subprocess.run(['systemctl','daemon-reload'],check=False)
            subprocess.run(['systemctl','restart','celestia-owner-management.socket'],check=False)
        if created:
            if any(p.suffix == '.socket' for p in created):
                subprocess.run(['systemctl','disable','--now','celestia-owner-management.socket'], check=False)
            for created_file in reversed(created):
                created_file.unlink(missing_ok=True)
            subprocess.run(['systemctl','daemon-reload'],check=False)
        if path.read_bytes()==json.dumps(cfg).encode():
            replace(path,raw,info)
        if changes:
            update(changes)
        restart()
        raise


def send(workspace, management=False, receipt=None, add_hosting_zones=False, *, package=None):
    import owner
    import owner_receiver
    import upgrade_portal
    if receipt is not None:
        validate_storage_receipt(receipt)
    cfg=json.loads(owner.private(workspace,'owner.json'))
    zones=None
    if add_hosting_zones:
        zones=cfg.get('dashboard_zones')
        owner.validate_zones(zones)
        print('Adding approved hosting zones from owner.json:', ', '.join(sorted(zones)),flush=True)
    folder=Path(__file__).resolve().parents[1]/'deploy/celestia'
    def encoded(path):
        data=path.read_bytes() if package is None else package.module(path)
        return base64.b64encode(data).decode()
    payload={name:encoded(folder/name) for name in ORIGINAL}
    worker={name:encoded(Path(__file__).with_name(name))
            for name in ('owner_management.py', 'owner_mail.py')} if management else None
    program=Path(__file__).read_text().split('\ndef send(')[0]
    remote=program+'\n'+inspect.getsource(owner.validate_zones)+'\n'+inspect.getsource(owner_receiver.public_catalog)+"""
root=Path('/etc/celestia-owner')
with (root/'.deployment.lock').open('a') as lock, (root/'.dns-policy.lock').open('a') as dns:
    for f in (lock,dns):
        fcntl.flock(f,fcntl.LOCK_EX | fcntl.LOCK_NB)
    upgrade(root, """+repr(payload)+","+repr(program)+","+repr(worker)+","+repr(receipt)+","+repr(zones)+")"
    with upgrade_portal.connection(workspace,package) as ssh:
        subprocess.run([*ssh,'sudo -n /usr/bin/python3 -IB -'],input=remote.encode(),
                       env=owner.bootstrap.fido_env(), **(package.output if package else {}),check=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',nargs='?',type=Path,default=Path.home()/'.celestia-owner')
    parser.add_argument('--management',action='store_true',help='Install owner-only Docker, KeyForge and Stalwart controls')
    parser.add_argument('--add-hosting-zones',action='store_true',help='Add approved dashboard_zones from owner.json, retaining existing policies')
    parser.add_argument('--storage-receipt',type=Path,help='Link the checked cn-storage overlay to the dashboard')
    args=parser.parse_args()
    receipt=None
    if args.storage_receipt:
        path=args.storage_receipt.expanduser()
        if path.is_symlink() or not path.is_file() or path.stat().st_size>512:
            parser.error('Choose the small JSON receipt from storage_access.py check.')
        receipt=json.loads(path.read_bytes())
        validate_storage_receipt(receipt)
    try:
        send(args.workspace.expanduser().resolve(), args.management, receipt, args.add_hosting_zones)
    except subprocess.CalledProcessError as error:
        sys.exit(f'Controls upgrade failed (exit {error.returncode}). Check the server messages above.')
