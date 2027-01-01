"""Upgrade only the stock owner network portal, keeping its pin and settings private."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import tempfile

ROLE = 'network-portal'
NAME = 'cn-owner-' + ROLE
REPOSITORY = 'https://github.com/Epic-Nova/Nova-Web-Foundation.git'


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def stock(source):
    return (source['repository'] in (REPOSITORY, REPOSITORY.replace('https://github.com/', 'git@github.com:'))
            and source['context'] == '.' and source['dockerfile'] == '@celestia/portal'
            and source['port'] == '4321' and re.fullmatch('[a-f0-9]{40}', source['ref']))


def inspect(r, name):
    return json.loads(r.run('docker', 'inspect', '--type', 'container', name))[0]


def settings(container):
    config, host = container['Config'], container['HostConfig']
    values = {k: host.get(k) for k in ('NetworkMode', 'PortBindings', 'RestartPolicy', 'SecurityOpt',
              'Privileged', 'ReadonlyRootfs', 'CapAdd', 'CapDrop', 'ExtraHosts', 'Tmpfs', 'Memory',
              'NanoCpus', 'PidsLimit', 'Devices', 'Dns', 'LogConfig', 'UsernsMode', 'PidMode')}
    values['mounts'] = sorted((m['Source'], m['Destination'], m['RW']) for m in container['Mounts'])
    values['networks'] = {k: v['IPAddress'] for k, v in container['NetworkSettings']['Networks'].items()}
    values['user'] = config['User']
    values['env'] = sorted(config['Env'])
    return values


def probe(r):
    # Check the real same-origin route, including the proxy headers required by Astro.
    r.run('docker', 'exec', NAME, 'node', '-e', """
const {origin,host}=new URL(process.env.EPIC_NOVA_NOVA_ID_REDIRECT_URI);
require('node:http').get({host:'127.0.0.1',port:4321,path:'/network/api/nova-id/session',
 headers:{host,origin,'x-forwarded-proto':'https','x-requested-with':'XMLHttpRequest'}},
 res=>{res.resume();if(res.statusCode!==200)process.exitCode=1})
 .setTimeout(10000,function(){this.destroy(new Error('timeout'))});
""", timeout=20)


def swap(r, public, old, image, marker, original):
    installed = r.ROOT/'installed.json'
    check(installed.read_bytes() == original and inspect(r, NAME)['Id'] == old['Id'],
          'The installation changed during the build.')
    attempt = secrets.token_hex(16)
    previous = NAME+'-previous-'+attempt
    host = old['HostConfig']
    runtime = dict(cpu_shares=host.get('CpuShares') or 1024,
                   restart=(host.get('RestartPolicy') or {}).get('Name','unless-stopped'))
    check(runtime['restart'] in ('always','unless-stopped') and 128 <= runtime['cpu_shares'] <= 8192,
          'Review the portal runtime settings.')
    req = dict(sources=marker['sources'], attempt=attempt, runtime={ROLE: runtime},
               native_roles=any(m['Destination'] == '/etc/ssl/certs/ca-certificates.crt' for m in old['Mounts']))
    print('Restarting the portal. Other services remain running.', flush=True)
    r.run('docker', 'rename', old['Id'], previous)
    try:
        r.run('docker','update','--restart','no',old['Id'])
        r.run('docker', 'stop', old['Id'])
        r.launch(ROLE, image, public, req)
        fresh = inspect(r, NAME)
        check(fresh['Image'] == image and settings(fresh) == settings(old), 'Portal settings changed.')
        probe(r)
        check(installed.read_bytes() == original, 'Installation marker changed.')
        r.put(installed, json.dumps(marker, indent=2))
    except BaseException:
        # Never remove a replacement by name alone. It must carry our unique deployment label.
        ids = r.run('docker', 'ps', '-aq', '--no-trunc', '--filter', 'label=celestia.bootstrap='+attempt,
                    '--filter', 'name=^/'+NAME+'$')
        if ids:
            check(re.fullmatch('[0-9a-f]{64}', ids), 'Review replacement container manually.')
            r.run('docker', 'rm', '-f', ids)
        r.run('docker', 'rename', old['Id'], NAME)
        r.run('docker','update','--restart',runtime['restart'],old['Id'])
        r.run('docker', 'start', old['Id'])
        r.wait_service(NAME, ROLE, req)
        print('Previous portal restored.', file=sys.stderr)
        raise
    print('Portal upgraded. Previous stopped container retained as', previous)


def remote(r):
    import fcntl
    os.umask(0o077)
    public = r.host()
    check(r.ROOT.resolve(strict=True) == r.ROOT and r.ROOT.stat().st_uid == 0
          and not r.ROOT.stat().st_mode & 0o077, 'Unsafe owner directory.')
    with (r.ROOT/'.deployment.lock').open('a') as lock, tempfile.TemporaryDirectory() as folder:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(folder)
        incoming = r.receive(sys.stdin.buffer, work)
        check(set(incoming['sources']) == {ROLE} and incoming['archives'][ROLE]['recipe'] == '.celestia/Dockerfile',
              'Expected only a portal snapshot.')
        original = (r.ROOT/'installed.json').read_bytes()
        marker = json.loads(original)
        source = marker['sources'][ROLE]
        update = incoming['sources'][ROLE]
        check(stock(source) and stock(update) and r.edge_hostname(source['domain']), 'Custom portal source or host.')
        old = inspect(r, NAME)
        check(old['State']['Running'] and old['Image'] == marker['images'][ROLE]
              and old['Config']['User'] == 'node' and old['Config']['Labels'].get('celestia.bootstrap')
              and settings(old)['networks'] == {'cn-portal': '172.30.242.10'}, 'Unexpected installed portal.')
        source['ref'] = update['ref']
        incoming['sources'][ROLE] = source
        image = r.build(incoming, work)[ROLE]
        check(r.run('docker', 'image', 'inspect', '--format', '{{.Config.User}}', image) == 'node',
              'Unexpected portal user.')
        if old['Image'] == image:
            probe(r)
            r.put(r.ROOT/'installed.json', json.dumps(marker, indent=2))
            print('Portal already current.')
            return
        marker['images'][ROLE] = image
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        swap(r, public, old, image, marker, original)


def connection(workspace, package=None):
    """Reuse only the already verified owner identity for one guided installation."""
    import owner
    if package is not None:
        return package.connection(workspace)
    cfg = json.loads(owner.private(workspace, 'owner.json'))
    identity = Path(cfg['identity']).expanduser()
    check(identity.is_absolute(), 'Check the owner identity path.')
    pin = workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    return owner.bootstrap.owner_connection(identity,pin)


def send(workspace, *, package=None):
    here = Path(__file__).resolve().parent
    example = json.loads((here.parent/'examples/ubuntu22-owner.infraboot').read_bytes())
    source = next(n['source'] for n in example['nodes'] if n['id'] == ROLE)
    check(stock(source), 'Check the bundled portal pin.')
    upload(workspace, ROLE, source, Path(__file__).read_bytes(), 'Portal', package=package)


def upload(workspace, role, source, helper, title, checkout=None, *, package=None):
    '''Transfer a single pinned build and its local upgrade logic over owner SSH.'''
    import owner
    import owner_sources
    import owner_receiver
    if package is None:
        print('Fetching reviewed', title, 'revision', source['ref'], flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp)/role
        if package is None:
            snapshots = owner_sources.Snapshots(Path(tmp))
            recipe = snapshots.local(source, archive, checkout) if checkout else snapshots.fetch(source, archive)
        else:
            check(checkout is None, 'A release bundle cannot use a local checkout.')
            recipe = package.archive(role, source, archive)
        checksum = hashlib.sha256()
        with archive.open('rb') as stream:
            for block in iter(lambda: stream.read(1024*1024), b''):
                checksum.update(block)
        meta = dict(recipe=recipe, length=archive.stat().st_size, digest=checksum.hexdigest())
        request = dict(images={}, env={role:''}, sources={role:source}, archives={role:meta})
        code = Path(owner_receiver.__file__).read_bytes()
        command = ("sudo -n /usr/bin/python3 -I -c 'import sys,types; r=types.ModuleType(\"receiver\");"
                   f"sys.modules[r.__name__]=r;exec(sys.stdin.buffer.read({len(code)}),r.__dict__);"
                   f"exec(sys.stdin.buffer.read({len(helper)}),{{\"__name__\":\"upgrade\",\"receiver\":r}})'")
        with connection(workspace,package) as ssh, subprocess.Popen(
                [*ssh,command],stdin=subprocess.PIPE,env=owner.bootstrap.fido_env(), **(package.output if package else {})) as process:
            with process.stdin as target, archive.open('rb') as stream:
                target.write(code)
                target.write(helper)
                target.write(json.dumps(request).encode()+b'\n')
                for block in iter(lambda:stream.read(1024*1024),b''):
                    target.write(block)
            check(process.wait()==0, title+' upgrade did not complete. Check the last server message.')


if __name__ == 'upgrade':
    try:
        remote(receiver)
    except Exception as exc:
        sys.exit(str(exc) if isinstance(exc, RuntimeError) else 'Portal update stopped: '+type(exc).__name__)
elif __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    try:
        send(parser.parse_args().workspace.expanduser().resolve())
    except RuntimeError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit('Check Git access, WireGuard and the owner workspace. '+type(exc).__name__)
