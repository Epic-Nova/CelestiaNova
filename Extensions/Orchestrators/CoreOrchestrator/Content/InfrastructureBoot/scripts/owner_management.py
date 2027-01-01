"""Owner-only service controls. Socket-activated on the host, never in the portal."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path('/etc/celestia-owner')
MAIL_MODULE = Path('/usr/local/lib/celestia-owner/owner_mail.py')
UID = 10001
RESTART = ('unless-stopped', 'always')
ALIAS = re.compile('[a-z][a-z0-9-]{0,30}')
FORMAT = ('{{.Name}} {{.Id}} {{.Image}} {{.Config.Image}} {{.State.Status}} {{with index .State "Health"}}{{.Status}}'
          '{{else}}unknown{{end}} {{.HostConfig.CpuShares}} {{.HostConfig.RestartPolicy.Name}}')


def check(ok):
    if not ok:
        raise ValueError('Invalid request or installed state')


def docker(*args):
    return subprocess.check_output(['/usr/bin/docker', *args], timeout=3, stderr=subprocess.DEVNULL,
                                   env={'PATH': '/usr/bin:/bin'}).decode().strip()


def inspect(roles):
    # A missing container must not hide working controls for its neighbours.
    names = docker('ps', '-a', '--format', '{{.Names}}', '--filter', 'name=^/cn-owner-').splitlines()
    targets = ['cn-owner-' + role for role in roles if 'cn-owner-' + role in names]
    rows = {}
    if targets:
        supports_weight = docker("info", "--format", "{{.CPUShares}}") == "true"
        for line in docker('inspect', '--type=container', '--format', FORMAT, *targets).splitlines():
            name, cid, image, reference, status, health, weight, restart = line.split()
            check(name[1:] in targets and re.fullmatch('[a-f0-9]{64}', cid))
            rows[name[len('/cn-owner-'):]] = dict(cid=cid, image=image, reference=reference, status=status, health=health,
                                                   weight=int(weight), supports_weight=supports_weight, restart=restart)
    return rows


def credential(path):
    info = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
          and info.st_uid == UID and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == 51)
    value = path.read_bytes()
    check(value.startswith(b'base64:') and len(base64.b64decode(value[7:], validate=True)) == 32)
    return value


def private_write(path, data, *, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), 0o600)
            os.fchown(out.fileno(), UID, UID)
            os.fsync(out.fileno())
            if replace:
                os.replace(out.name, path)
            else:
                os.link(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
        # Persist creation/replacement and temporary link removal before the
        # rotation worker can advance its journal.
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def vault(role):
    folder = ROOT/'native/vault'
    check(folder.resolve(strict=True) == folder and folder.stat().st_uid == UID
          and stat.S_IMODE(folder.stat().st_mode) == 0o700)
    main = folder/('keyforge_content-' + role + '-owner-app-key')
    # A rotation is staged separately. Never silently replace the key of a running app.
    prefix = main.name + '.version-'
    versions = {p.name[len(prefix):]: p for p in folder.glob(prefix + '*')}
    check(len(versions) <= 24 and all(ALIAS.fullmatch(a) and a != 'current' for a in versions))
    binding = main.with_suffix('.next')
    candidate = ''
    if os.path.lexists(binding):
        meta = binding.lstat()
        check(binding.resolve(strict=True) == binding and stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
              and meta.st_uid == UID and stat.S_IMODE(meta.st_mode) == 0o600 and meta.st_size <= 31)
        candidate = binding.read_text('ascii')
        check(not candidate or candidate in versions)
    if main.exists():
        versions['current'] = main
    # Public IDs disambiguate versions without returning their values.
    ids = {a: hashlib.sha256(credential(path)).hexdigest()[:16] for a, path in sorted(versions.items())}
    return main, binding, ids, candidate


STATE = Path('/var/lib/celestia-owner-rotation')
ROOT_UID = 0


def journal():
    check(STATE.resolve(strict=True)==STATE and STATE.stat().st_uid==ROOT_UID
          and stat.S_IMODE(STATE.stat().st_mode)==0o700)
    path=STATE/'job.json'
    check(path.resolve(strict=True)==path and path.stat().st_uid==ROOT_UID
          and stat.S_IMODE(path.stat().st_mode)==0o600 and path.stat().st_size<=4096)
    return json.loads(path.read_bytes())


def save_job(job):
    with tempfile.NamedTemporaryFile(dir=STATE, delete=False) as out:
        try:
            out.write(json.dumps(job).encode())
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name,STATE/'job.json')
        finally:
            Path(out.name).unlink(missing_ok=True)
    fd=os.open(STATE,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def rotation_summary(info, versions, alias):
    job=journal()
    enabled=job['enabled']
    busy=job.get('maintenance') is True or (job['status']=='Queued' and job['until']>=time.time())
    ready=(enabled and job['status']=='Checked' and 0<=time.time()-job['checked']<=900
           and job['old_id']==info['cid'] and job['image']==info['image']
           and job['alias']==alias and job['old']==versions.get('current') and job['new']==versions.get(alias))
    status=job['status']
    if (status=='Checked' and not ready) or (status=='Queued' and not busy):
        status='Check again'
    return dict(enabled=enabled, busy=busy, ready=ready, status=status, count=job.get('count'))


def request_rotation(role,info,current,action,fields):
    check(role=='auth-api' and 'rotation' in current and not current['rotation']['busy'])
    if action=='rotation.policy':
        check(set(fields)=={'enabled'} and fields['enabled'] in ('Off','On'))
        save_job(dict(enabled=fields['enabled']=='On', status=fields['enabled']))
        return 'Auth rotation is '+fields['enabled'].lower()+'. The running key is unchanged.'
    versions=current['versions']
    alias=current['candidate']
    check(current['rotation']['enabled'] and alias and versions[alias]!=versions['current']
          and info['restart'] in RESTART and info['status']=='running')
    check((action=='rotation.inspect' and fields=={}) or
          (action=='rotation.run' and fields=={'backup':'On'} and current['rotation']['ready']))
    mode='inspect' if action=='rotation.inspect' else 'migrate'
    job=dict(id=secrets.token_hex(16), old_id=info['cid'], image=info['image'], alias=alias,
             old=versions['current'], new=versions[alias], restart=info['restart'], mode=mode,
             status='Queued',enabled=True,until=int(time.time())+60)
    save_job(job)
    try:
        subprocess.run(['/usr/bin/systemctl','start','--no-block','celestia-auth-rotation.service'],
                       timeout=4, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        save_job(dict(enabled=False,status='Worker unavailable'))
        raise
    if mode=='inspect':
        return 'Queued Auth key check. Refresh KeyForge to see the result.'
    return 'Queued Auth key rotation. Sign in again once Auth is back online.'


def inventory(marker, containers):
    result = {}
    for role, info in sorted(containers.items()):
        pin = marker['images'][role]
        if pin != (info['image'] if pin.startswith('sha256:') else info['reference']):
            continue
        data = dict(info, depth=marker.get('configuration_depths', {}).get(role,'auto'))
        if marker['sources'].get(role, {}).get('dockerfile') in ('@celestia/laravel', '@celestia/auth'):
            try:
                _, _, data['versions'], data['candidate'] = vault(role)
                if role=='auth-api' and STATE.is_dir():
                    data['rotation']=rotation_summary(info,data['versions'],data['candidate'])
            except (OSError, ValueError):
                data.pop('versions',None)
                data['invalid_binding'] = True
        data['revision'] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        result[role] = {k: v for k, v in data.items() if k not in ('cid', 'image', 'reference')}
        if re.fullmatch(r'sha256:[a-f0-9]{64}', info['image']):
            result[role]['image_id'] = info['image']
    return result


def apply(role, info, current, action, fields):
    if role=='auth-api' and STATE.is_dir():
        check('rotation' in current and not current['rotation']['busy'])
    if action.startswith('rotation.'):
        return request_rotation(role,info,current,action,fields)
    if action == 'service.resources':
        cpu = info.get('supports_weight', False)
        check(set(fields) == ({'weight', 'restart'} if cpu else {'restart'}) and fields['restart'] in RESTART)
        args = []
        if cpu:
            check(re.fullmatch(r'[0-9]{1,5}', fields['weight']) and 128 <= int(fields['weight']) <= 8192)
            args = ['--cpu-shares', fields['weight']]
        docker('update', *args, '--restart', fields['restart'], info['cid'])
        return 'Updated container policy for ' + role
    check('versions' in current)
    main, binding, versions, candidate = vault(role)
    if action == 'forge.adopt':
        check(not fields and 'current' not in versions)
        # Import only the existing running key, never any other environment entries.
        template = '{{range .Config.Env}}{{if eq (index (split . "=") 0) "APP_KEY"}}{{println .}}{{end}}{{end}}'
        raw = docker('inspect', '--type=container', '--format', template, info['cid'])
        check(re.fullmatch(r'APP_KEY=base64:[A-Za-z0-9+/]{43}=', raw))
        value = raw[8:].encode()
        check(len(base64.b64decode(value[7:], validate=True)) == 32)
        private_write(main, value)
        return 'Current APP_KEY saved in KeyForge for ' + role
    check(set(fields) == {'alias'})
    alias = fields['alias']
    check(ALIAS.fullmatch(alias))
    if action == 'forge.create':
        check(alias not in versions and alias != 'current' and len(versions.keys() - {'current'}) < 24)
        private_write(main.with_suffix('.version-' + alias), b'base64:' + base64.b64encode(secrets.token_bytes(32)))
        return 'Created ' + alias + ' for ' + role + '. Assign it to stage a change.'
    check(action == 'forge.assign' and alias in versions and 'current' in versions)
    private_write(binding, b'' if alias == 'current' else alias.encode(), replace=True)
    return ('Kept the current APP_KEY.' if alias == 'current' else
            'Staged ' + alias + ' for ' + role + '. The running key is unchanged. Plan a separate rotation.')


def mail_request(marker, request):
    policy = ROOT/'secrets/celestia/dashboard-owner.json'
    check(policy.resolve(strict=True) == policy and policy.is_file() and stat.S_IMODE(policy.stat().st_mode) == 0o600)
    cfg = json.loads(policy.read_bytes())
    check('stalwart' in marker['images'] and cfg['account'] == marker['initial_account']
          and cfg.get('mail_controls') is True)
    view = request == {'account': request['account'], 'mail': 'view'}
    if not view:
        check(set(request) == {'account', 'mail', 'domain', 'revision', 'action', 'fields', 'until'}
              and request['mail'] == 'apply' and time.time() < request['until'] <= time.time()+31
              and re.fullmatch('[a-f0-9]{64}', request['revision']) and isinstance(request['fields'], dict))
        inputs = {'mail.domain-create': set(), 'mail.user-create': {'name'}, 'mail.user-password': {'user'}}
        check(set(request['fields']) == inputs.get(request['action']))
    for path in (MAIL_MODULE.parent, MAIL_MODULE):
        info = path.lstat()
        check(path.resolve(strict=True) == path and info.st_uid == 0 and not info.st_mode & 0o022)
    check(MAIL_MODULE.is_file())
    sys.path.insert(0, str(MAIL_MODULE.parent))
    import owner_mail
    if view:
        return owner_mail.inventory(marker)
    return owner_mail.apply(marker, request['domain'], request['revision'], request['action'],
                            request['fields'], request['until'])


def handle(request):
    marker = json.loads((ROOT/'installed.json').read_bytes())
    check(request['account'] == marker['initial_account'] and request['account'])
    if 'mail' in request:
        return mail_request(marker, request)
    if 'services' in request or 'rid' in request:
        view = request == {'account':request['account'], 'services':'view'}
        path = Path('/usr/local/lib/celestia-owner/owner_services.py')
        if view and not path.exists():
            return []
        check(path.resolve(strict=True)==path and path.stat().st_uid==0 and not path.stat().st_mode & 0o022)
        sys.path.insert(0,str(path.parent))
        import owner_services
        if view:
            return owner_services.view(request['account'])
        check(set(request)=={'account','rid','action','fields','until'} and time.time()<request['until']<=time.time()+31
              and request['rid'].startswith('build:')
              and request['action']==('placement.apply' if request['rid'].startswith('build:place:') else 'build.image'))
        return owner_services.apply(request['account'],request['rid'],request['action'],request['fields'])
    roles = set(marker['images'])
    check(0 < len(roles) <= 64 and all(re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', name) for name in roles))
    if set(request) == {'account'}:
        return inventory(marker, inspect(roles))
    check(set(request) == {'account', 'role', 'action', 'fields', 'revision', 'until'})
    role = request['role']
    check(role in roles)
    containers = inspect([role])
    current = inventory(marker, containers)[role]
    check(current['revision'] == request['revision'] and time.time() < request['until'] <= time.time()+31)
    return apply(role, containers[role], current, request['action'], request['fields'])


def serve(conn):
    conn.settimeout(4)
    _, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    check(uid == UID)
    raw = conn.makefile('rb').readline(16385)
    check(len(raw) <= 16384 and raw.endswith(b'\n'))
    request = json.loads(raw)
    if set(request) in ({'account'}, {'account','services'}, {'account','mail'}):
        result = handle(request)
    else:
        with (ROOT/'.deployment.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = handle(request)
    conn.sendall(json.dumps(result).encode() + b'\n')


if __name__ == '__main__':
    os.umask(0o077)
    with socket.socket(fileno=0) as client:
        try:
            serve(client)
        except Exception:
            # Host errors must never forward environment values or Docker output.
            client.sendall(b'null\n')
