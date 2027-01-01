"""Install the optional Cloudflare record broker on an Ubuntu owner using the pinned SSH connection."""
import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path('/etc/celestia-owner')
STATE = ROOT/'dns'
LIB = Path('/usr/local/lib/celestia-dns')
SECRETS = ROOT/'secrets/celestia'
SYSTEM = Path('/etc/systemd/system')
SOCKET = SECRETS/'dns.sock'
PRIMARY = 'cn-owner-celestia'
UNIT = 'celestia-owner-dns'
SOCKET_FILE = f"""[Unit]
Description=Celestia Cloudflare record socket
[Socket]
ListenStream={SOCKET}
SocketMode=0660
ExecStartPost=/usr/bin/chgrp -h +10001 {SOCKET}
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
"""
LEGACY_SOCKET = SOCKET_FILE.replace(f'ExecStartPost=/usr/bin/chgrp -h +10001 {SOCKET}', 'SocketGroup=10001')
SERVICE_FILE = f"""[Unit]
Description=Celestia Cloudflare record broker
After=network-online.target
[Service]
DynamicUser=yes
ExecStart=/usr/bin/python3 -IB {LIB}/owner_dns_broker.py
LoadCredential=token:{STATE}/token
LoadCredential=policy:{STATE}/policy
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
InaccessiblePaths=-/run/docker.sock -/run/containerd
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
UMask=0077
LimitCORE=0
MemoryMax=128M
StandardOutput=null
StandardError=null
"""


def check(value, error='Unexpected owner installation'):
    if not value:
        raise RuntimeError(error)


def secure(path):
    mode = path.lstat()
    check(path.resolve(strict=True) == path and mode.st_uid == 0 and not mode.st_mode & 0o022)


def run(*cmd):
    return subprocess.check_output(cmd, timeout=90, stderr=subprocess.DEVNULL).decode().strip()


def restart():
    run('docker', 'restart', PRIMARY)
    for _ in range(40):
        time.sleep(2)
        if run('docker', 'inspect', '--format', '{{.State.Health.Status}}', PRIMARY) == 'healthy':
            return
    raise RuntimeError('Primary health timeout')


def put(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def grants(cfg, marker, zones, read_only):
    account = str(uuid.UUID(marker['initial_account']))
    check(account == cfg['account'] and 0 < len(zones) <= 32)
    policy = dict(schema_version=1, provider='cloudflare', account=account, zones={})
    portal = marker['sources']['network-portal']['domain'].lower().removesuffix('.')
    check(portal)
    rules = cfg['zones']
    check(all(name == name.lower().removesuffix('.') for name in rules))
    for selection in zones:
        zone, _, zone_id = selection.partition('=')
        check(zone in rules and zone not in policy['zones'] and re.fullmatch('[a-f0-9]{32}', zone_id),
              'Review the zone names, IDs and explicit dashboard grants')
        rule = rules[zone]
        pair = rule.get('cloudflare_nameservers', rule['nameservers'])
        check(rule['network'] in ('first', 'second', 'third') and len(pair) == 2
              and all(re.fullmatch(r'[a-z0-9-]+\.ns\.cloudflare\.com', n) for n in pair),
              'Approve the Cloudflare nameserver pair for this public zone first')
        exclude = [name for name in set(rules) | {portal} if name.endswith('.' + zone)]
        check(portal != zone and not zone.endswith('.' + portal))
        commands = [] if read_only else ['dns.record.add', 'dns.record.edit', 'dns.record.remove']
        policy['zones'][zone] = dict(id=zone_id, network=rule['network'], commands=commands,
                                     nameservers=sorted(pair), subdomains=rule.get('subdomains', False),
                                     exclude=sorted(exclude))
    return policy


def install(packet):
    os.umask(0o077)
    secure(ROOT)
    secure(ROOT/'installed.json')
    marker = json.loads((ROOT/'installed.json').read_bytes())
    config = SECRETS/'dashboard-owner.json'
    check(config.resolve(strict=True) == config and stat.S_IMODE(config.stat().st_mode) == 0o600)
    initial = config.read_bytes()
    if packet.get('upgrade'):
        # Keep the existing token on the host. Never reconstruct grants from user input.
        for path in (STATE, STATE/'policy', STATE/'token'):
            secure(path)
            check(stat.S_IMODE(path.stat().st_mode) == (0o700 if path == STATE else 0o600))
        policy = json.loads((STATE/'policy').read_bytes())
        zones = [name + '=' + grant['id'] for name, grant in policy['zones'].items()]
        read_only = all(not grant['commands'] for grant in policy['zones'].values())
        check(grants(json.loads(initial), marker, zones, read_only) == policy,
              'Zone permissions changed. Review access before replacing the policy.')
        packet['token'] = (STATE/'token').read_text()
        packet['replace'] = True
        packet['read_only'] = read_only
    else:
        policy = grants(json.loads(initial), marker, packet['zones'], packet['read_only'])
    check(run('docker', 'inspect', '--format', '{{.Image}}', PRIMARY) == marker['images']['celestia'])
    check(run('docker', 'exec', PRIMARY, 'id', '-u') == '10001' and run('docker', 'exec', PRIMARY, 'id', '-g') == '10001')
    check(run('docker', 'exec', PRIMARY, 'python3', '-IBc',
              "import sys; sys.path.insert(0,'/opt/infrastructureboot'); import dashboard, dashboard_dns; "
              "print('dns.record.add' in dashboard.menu_definitions()['dns']['commands'])") == 'True',
          'Run upgrade_controls.py first')
    # Validate zone identity, active delegation, DNS read permission and dashboard
    # bounds before touching installed files. No trial writes or dummy records.
    worker = {'__name__': 'dns_preflight'}
    exec(compile(packet['worker'], 'broker', 'exec'), worker)
    api = worker['Cloudflare'](packet['token'])
    try:
        broker = worker['Broker'](json.loads(packet['schema']), policy, api)
        broker.handle(dict(op='view', account=policy['account'], networks=['first', 'second', 'third']))
    except Exception:
        raise RuntimeError('Check Cloudflare token, active zone IDs and approved nameserver pairs') from None
    finally:
        api.connection.close()
    for path, mode in [(LIB, 0o755), (STATE, 0o700)]:
        secure(path.parent)
        if not path.exists():
            path.mkdir()
            path.chmod(mode)
        secure(path)
        check(stat.S_IMODE(path.stat().st_mode) == mode)
    files = {
        LIB/'owner_dns_broker.py': packet['worker'].encode(),
        LIB/'owner_dns_records.json': packet['schema'].encode(),
        SYSTEM/(UNIT + '.socket'): SOCKET_FILE.encode(),
        SYSTEM/(UNIT + '.service'): SERVICE_FILE.encode(),
        STATE/'policy': json.dumps(policy).encode(),
        STATE/'token': packet['token'].encode(),
    }
    previous = {}
    for path in files:
        secure(path.parent)
        if os.path.lexists(path):
            secure(path)
            check(path.is_file() and path.stat().st_nlink == 1)
            previous[path] = path.read_bytes()
    if previous:
        check(packet['replace'] and set(previous) == set(files)
              and previous[SYSTEM/(UNIT + '.socket')] in (SOCKET_FILE.encode(), LEGACY_SOCKET.encode())
              and previous[SYSTEM/(UNIT + '.service')] == SERVICE_FILE.encode(),
              'Check the existing broker installation. Use --replace for a full policy and token replacement.')
        check(SOCKET.is_socket() and not SOCKET.is_symlink() and SOCKET.stat().st_uid == 0)
    else:
        check(not os.path.lexists(SOCKET))
    check(config.read_bytes() == initial)
    try:
        if previous:
            run('systemctl', 'stop', UNIT + '.socket', UNIT + '.service')
        for path, data in files.items():
            if not (packet.get('upgrade') and path.parent == STATE):
                put(path, data, 0o600 if path.parent == STATE else 0o644)
        run('systemctl', 'daemon-reload')
        run('systemctl', 'enable', '--now', UNIT + '.socket')
        check(SOCKET.is_socket() and SOCKET.stat().st_gid == 10001 and SOCKET.stat().st_uid == 0)
        if not previous:
            restart()
        probe = ("import sys,json; sys.path.insert(0,'/opt/infrastructureboot'); import dashboard_dns as dns; "
                 "d=json.load(open('/state/dashboard/dashboard.json')); a=next(iter(d['operators'])); "
                 "rows=dns.view(d['operators'][a], a); print(sum(r['kind']=='Cloudflare zone' for r in rows))")
        check(int(run('docker', 'exec', PRIMARY, 'python3', '-IBc', probe)) == len(policy['zones']),
              'Broker probe failed')
        print('Cloudflare DNS available for', ', '.join(policy['zones']), '· read only' if packet['read_only'] else '· edits enabled')
    except BaseException:
        subprocess.run(['systemctl', 'disable', '--now', UNIT + '.socket'], check=False)
        subprocess.run(['systemctl', 'stop', UNIT + '.service'], check=False)
        for path in files:
            if path in previous:
                put(path, previous[path], 0o600 if path.parent == STATE else 0o644)
            else:
                path.unlink(missing_ok=True)
        run('systemctl', 'daemon-reload')
        if previous:
            run('systemctl', 'enable', '--now', UNIT + '.socket')
        else:
            restart()
        raise


def remote(packet):
    with (ROOT/'.deployment.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install(packet)


def main():
    import owner
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    parser.add_argument('--zone', action='append', metavar='DOMAIN=ZONE_ID')
    parser.add_argument('--read-only', action='store_true', help='List records without allowing mutations')
    parser.add_argument('--replace', action='store_true', help='Replace the entire broker grant list and API token')
    parser.add_argument('--upgrade', action='store_true', help='Update an installed broker using the unchanged server policy and credentials')
    args = parser.parse_args()
    if (args.upgrade and (args.zone or args.replace or args.read_only)) or (not args.upgrade and not args.zone):
        parser.error('Choose --upgrade alone or supply the complete --zone list')
    base = args.workspace.expanduser().resolve()
    cfg = json.loads(owner.private(base, 'owner.json'))
    pin = base/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity = Path(cfg['identity']).expanduser()
    check(sys.stdin.isatty() and identity.is_absolute(), 'Use a terminal and a pinned owner identity')
    here = Path(__file__).parent
    with owner.bootstrap.owner_connection(identity, pin) as ssh:
        token = '' if args.upgrade else getpass.getpass('Cloudflare zone-scoped API token (hidden): ').strip()
        check(args.upgrade or re.fullmatch('[a-zA-Z0-9_-]{20,128}', token), 'Invalid token format')
        packet = dict(upgrade=args.upgrade, zones=args.zone, read_only=args.read_only, replace=args.replace,
                      program=Path(__file__).read_text().split('\ndef main(')[0],
                      worker=(here/'owner_dns_broker.py').read_text(),
                      schema=(here/'owner_dns_records.json').read_text(), token=token)
        loader = 'import sys,json; packet=json.load(sys.stdin); exec(packet.pop("program")); remote(packet)'
        subprocess.run([*ssh, 'sudo -n /usr/bin/python3 -IBc ' + shlex.quote(loader)], check=True,
                       input=json.dumps(packet).encode(), env=owner.bootstrap.fido_env())


if __name__ == '__main__':
    main()
