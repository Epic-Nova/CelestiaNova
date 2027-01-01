"""Install the optional, dashboard-only WireGuard listener on a stock Ubuntu owner host."""
import argparse
import contextlib
import fcntl
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path('/etc/celestia-owner')
APP = ROOT/'vpn'
SECRETS = ROOT/'secrets/celestia'
AUTH = APP/'owner_vpn_auth.php'
DATA = Path('/var/lib/celestia-vpn')
CONF = Path('/etc/wireguard/wg-cn-vpn.conf')
SYSTEM = Path('/etc/systemd/system')
WG = 'wg-quick@wg-cn-vpn.service'
PRIMARY = 'cn-owner-celestia'
OLD_HELPERS = ('f69c42506cd39b1e0a0d926d8830fb0a85ce6d42b68e3f7e8c487d25221cf7c8',
               '5236d67c3b41003f13224b423ebd85588ff7c92cc52962c8bcc9355693202b7e',
               '2b5679f4b86042a3517bebb2a60f2fe3b27af7b9cd1f6f0d0fbf050544b61f8a',
               '92d558483ac75009d81a88e0498d2fbb250d2c8cce51f7ad8b14115093d545fd')
OLD_WORKERS = {'owner_vpn.py': '6525f3cd7f862c3dd9249540c5373eff7a2e4c93307fbade33439cbc18329cb0',
               'owner_vpn_auth.php': '723deb5a94dfcc9b6f5d460d40db6837a0b73ec147dc840384a82c7f05159896'}
PRE_PICKUP = {'owner_vpn.py': '3e755d1d09de1647a9550beffe165e367d0b37c45678549053536b9305ff99c8',
              'owner_vpn_auth.php': 'd584de0761df782c2fbfb3718f5d110d63c987b423a69a3b286017cc92f36dc0',
              'celestia-vpn.socket': '2900abb731b4691b5f1920b3d50eef576c5568cba735722ee3f5a5b7a78ba606'}
PHP = ['docker', 'exec', '-i', '--user', 'www-data', '--workdir', '/srv/auth', 'cn-owner-auth-api', 'php']
UNITS = {
    'celestia-vpn-auth.socket': """[Socket]
ListenStream=/run/celestia-vpn-auth.sock
SocketMode=0600
Accept=yes
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
""",
    'celestia-vpn-auth@.service': f"""[Unit]
After=docker.service
[Service]
StandardInput=socket
StandardOutput=socket
StandardError=null
RuntimeMaxSec=3
ProtectSystem=strict
ProtectHome=yes
NoNewPrivileges=yes
PrivateTmp=yes
RestrictAddressFamilies=AF_UNIX
ExecStart=/usr/bin/python3 -IB {APP}/owner_vpn.py --authorize
""",
    'celestia-vpn.socket': f"""[Socket]
ListenSequentialPacket={SECRETS}/vpn.sock
ListenSequentialPacket=/run/celestia-vpn-pickup.sock
SocketMode=0660
ExecStartPost=/usr/bin/chgrp -h +10001 {SECRETS}/vpn.sock
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
""",
    'celestia-vpn.service': f"""[Unit]
Requires={WG} celestia-vpn-auth.socket
After={WG} celestia-vpn-auth.socket
[Service]
ExecStart=/usr/bin/python3 -IB {APP}/owner_vpn.py --serve
CapabilityBoundingSet=CAP_NET_ADMIN
RestrictAddressFamilies=AF_NETLINK AF_UNIX AF_INET AF_INET6
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths={DATA}
InaccessiblePaths=/etc/wireguard /etc/celestia-owner/secrets -/run/docker.sock -/run/containerd
NoNewPrivileges=yes
LimitCORE=0
UMask=0077
""",
}


def check(condition, message='Unexpected owner installation. Check the VPN documentation.'):
    if not condition:
        raise RuntimeError(message)


def run(*args, data='', timeout=25):
    result = subprocess.run(args, text=True, capture_output=True, input=data, timeout=timeout)
    check(result.returncode == 0, 'VPN setup failed in ' + Path(args[0]).name)
    return result.stdout.strip()


def put(path, data, mode=0o600, uid=0):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as out:
        try:
            os.fchown(out.fileno(), uid, uid)
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def proxy(text, domain):
    check(re.fullmatch('[a-z0-9.-]+', domain))
    start = 'server {\nlisten 10.77.240.1:443 ssl;\nserver_name ' + domain + ';\n'
    acl = '\nallow 10.77.240.2;\ndeny all;\nlocation = / { return 302 /network/control/; }'
    check(text.count(start) == 1, 'Expected one VPN dashboard listener')
    head, _, rest = text.partition(start)
    block, stop, tail = rest.partition('\n}\n')
    check(stop and block.count(acl) == 1 and 'proxy_pass http://172.30.242.10:' in block)
    return head + start + block.replace(acl, '\nallow 10.77.241.0/24;' + acl) + stop + tail


def preflight():
    check(not run('ss', '-Hlnu', 'sport', '=', '51821'), 'UDP 51821 already in use')
    subnet = ipaddress.ip_network('10.77.241.0/24')
    for interface in json.loads(run('ip', '-j', '-4', 'address', 'show')):
        check(interface['ifname'] != 'wg-cn-vpn')
        for addr in interface['addr_info']:
            check(not subnet.overlaps(ipaddress.ip_network((addr['local'], addr['prefixlen']), strict=False)))
    for route in json.loads(run('ip', '-j', '-4', 'route', 'show', 'table', 'all')):
        if route.get('dst', 'default') != 'default':
            check(not subnet.overlaps(ipaddress.ip_network(route['dst'], strict=False)), 'VPN route conflict')


def probe(account, *, configured=True):
    # Verify both socket services before exposing the new dashboard action.
    try:
        for unit in (WG, 'celestia-vpn-auth.socket', 'celestia-vpn.socket'):
            run('systemctl', 'is-active', '--quiet', unit)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(4)
            conn.connect('/run/celestia-vpn-auth.sock')
            conn.sendall(json.dumps(dict(command='vpn.check', account=account)).encode())
            conn.shutdown(socket.SHUT_WR)
            with conn.makefile('rb') as reply:
                status = reply.read(8)
    except (RuntimeError, OSError):
        raise RuntimeError('VPN worker unavailable. Check the WireGuard interface and both VPN sockets.') from None
    check(status != b'DENIED', 'Access denied. Verify the initial owner account and live network administrator role.')
    check(status in (b'OK', b'ENROLL'), 'Check the VPN Auth worker, Nova ID login providers and Auth API version.')
    listener = SECRETS/'vpn.sock'
    check(listener.is_socket() and listener.resolve(strict=True) == listener
          and listener.stat().st_uid == 0 and listener.stat().st_gid == 10001
          and stat.S_IMODE(listener.stat().st_mode) == 0o660,
          'VPN worker socket unavailable. Expected vpn.sock owned by root:10001 with mode 0660.')
    # Verify the actual mount and generated dashboard grant. This request
    # compares live peers against the ledger without reconciling or writing.
    code = f"""
import sys
sys.path.insert(0,'/opt/infrastructureboot')
from dashboard_keys import _vpn_request
from server_registry import private_json
try:
    if {configured!r}:
        grant = private_json('/state/dashboard/dashboard.json')['operators'].get({account!r}, {{}})
        if grant.get('vpn') is not True or 'internal' not in grant.get('networks', []):
            raise PermissionError
    result = _vpn_request({account!r}, command='vpn.status')
    print('ready' if result.get('assignment') is True else 'incompatible')
except PermissionError:
    print('denied')
"""
    try:
        response = run('docker', 'exec', PRIMARY, 'python3', '-IBc', code)
    except RuntimeError:
        raise RuntimeError('VPN worker unavailable. Check the Primary socket, ledger and live WireGuard peers.') from None
    check(response != 'denied', 'Access denied. Check the Primary VPN grant and issuing account in the host policy.')
    check(response == 'ready', 'Upgrade the VPN worker with python3 enable_vpn.py.')
    if configured and status == b'ENROLL':
        print('No single verified owner authenticator. Review Nova ID settings and enrollment in OWNER-VPN.md.')


def existing(account, worker, verifier, check_only):
    """Upgrade known modules in place, keeping the server key, peers and ACL."""
    for folder in (APP, DATA):
        check(folder.resolve(strict=True) == folder and folder.is_dir() and folder.stat().st_uid == 0
              and not folder.stat().st_mode & 0o077, 'Review the private VPN directories.')
    changes = {}
    for path, new in [(APP/'owner_vpn.py', worker), (AUTH, verifier),
                      *((SYSTEM/name, unit) for name, unit in UNITS.items())]:
        info = path.lstat()
        check(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_uid == 0
              and info.st_nlink == 1 and not info.st_mode & 0o022, 'Unsafe VPN worker or service file.')
        old = path.read_text()
        if old == new:
            continue
        legacy = (path.name == 'celestia-vpn.socket' and old == new.replace(
            'ListenSequentialPacket=/run/celestia-vpn-pickup.sock\n', '').replace(
            'ExecStartPost=/usr/bin/chgrp -h +10001 ' + str(SECRETS/'vpn.sock'), 'SocketGroup=10001'))
        check(legacy or hashlib.sha256(old.encode()).hexdigest() in (OLD_WORKERS.get(path.name), PRE_PICKUP.get(path.name)),
              'Unrecognized VPN module or unit. Preserve the installation for review.')
        changes[path] = (old, new, stat.S_IMODE(info.st_mode))
    if not changes:
        probe(account)
        print('VPN worker ready. Owner access and account assignment verified.')
        return
    check(not check_only, 'Existing VPN worker needs an upgrade. Run python3 enable_vpn.py.')
    run(*PHP, '-l', data=verifier)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    # An accepted auth instance exits within three seconds. Stop only the
    # request worker during the swap. Existing WireGuard peers stay online.
    def swap(index):
        run('systemctl', 'stop', 'celestia-vpn.socket', 'celestia-vpn.service')
        for path, versions in changes.items():
            put(path, versions[index], versions[2])
        run('systemctl', 'daemon-reload')
        run('systemctl', 'start', 'celestia-vpn.socket', 'celestia-vpn.service')
    try:
        swap(1)
        probe(account)
    except BaseException:
        swap(0)
        raise
    print('VPN worker upgraded. Existing devices and WireGuard keys retained.')


def restart():
    run('docker', 'restart', PRIMARY, timeout=90)
    for _ in range(40):
        time.sleep(2)
        if run('docker', 'inspect', '--format', '{{.State.Health.Status}}', PRIMARY) == 'healthy':
            return
    raise RuntimeError('Primary health timeout')


def install(helper, worker, verifier, check_only=False):
    os.umask(0o077)
    brief = json.loads((ROOT/'installed.json').read_bytes())
    account = str(uuid.UUID(brief['initial_account']))
    check(json.loads((SECRETS/'dashboard-owner.json').read_bytes())['account'] == account)
    for name in ('celestia', 'auth-api'):
        check(run('docker', 'inspect', '--format', '{{.Image}}', 'cn-owner-' + name) == brief['images'][name])
    check(run('docker', 'exec', PRIMARY, 'id', '-u') == '10001'
          and run('docker', 'exec', PRIMARY, 'id', '-g') == '10001')
    # Never re-pin unverified live rules or replace a customized bootstrap helper.
    boot = {'__name__': 'bootstrap'}
    exec(compile(helper, 'bootstrap', 'exec'), boot)
    paths = [boot[k] for k in ('HELPER', 'RULES', 'STATE')]
    check(all(p.resolve(strict=True) == p and p.stat().st_uid == 0 for p in paths))
    old, firewall, raw = [p.read_text() for p in paths]
    check(old == helper or hashlib.sha256(old.encode()).hexdigest() in OLD_HELPERS, 'Unrecognized bootstrap revision')
    state = json.loads(raw)
    check(state['phase'] == 'locked')
    boot['verify_control_plane'](state)
    cfg = state['config']
    endpoint = str(ipaddress.IPv4Address(cfg['address']))
    check(ipaddress.ip_address(endpoint).is_global and cfg['port'] != 51821)
    workers = SECRETS/'dashboard-workers.json'
    if os.path.lexists(workers):
        info = workers.lstat()
        check(workers.resolve(strict=True) == workers and stat.S_ISREG(info.st_mode) and info.st_uid == 10001
              and stat.S_IMODE(info.st_mode) == 0o600)
    previous = workers.read_text() if workers.exists() else None
    options = json.loads(previous) if previous else {}
    if cfg.get('dashboard_vpn') is not True:
        check(not any(os.path.lexists(p) for p in (APP, DATA, CONF, SECRETS/'vpn.sock', *(SYSTEM/n for n in UNITS)))
              and not options.get('vpn'), 'Incomplete VPN installation. Review the existing configuration before enabling.')
        check(not check_only, 'VPN worker is not installed. Update the portal and controls, then run python3 enable_vpn.py.')
    check(run('docker', 'exec', PRIMARY, 'python3', '-IBc',
              "import sys; sys.path.insert(0,'/opt/infrastructureboot'); from dashboard_keys import vpn_view; "
              "import dashboard; print('target' in dashboard.menu_definitions()['vpn']['commands']"
              "['vpn.create'].get('optional',{}))") == 'True',
          'Run upgrade_controls.py first')
    if cfg.get('dashboard_vpn') is True:
        check(options.get('vpn') is True, 'Access denied. Check the Primary VPN grant before continuing.')
        check(all((APP/name).is_file() for name in (*OLD_WORKERS, 'policy.json')) and
              (DATA/'peers.json').is_file() and CONF.is_file() and all((SYSTEM/name).is_file() for name in UNITS),
              'Incomplete VPN installation. Restore the missing worker, configuration or peer state from backup.')
        existing(account, worker, verifier, check_only)
        return
    preflight()
    nginx = ROOT/'nginx.conf'
    check(nginx.resolve(strict=True) == nginx and nginx.stat().st_uid == 0)
    original = nginx.read_text()
    amended = proxy(original, brief['sources']['network-portal']['domain'])
    rules = boot['firewall'](dict(cfg, dashboard_vpn=True), True)
    run('nft', '-c', '-f', '-', data=rules)
    files = [APP, DATA, CONF, SECRETS/'vpn.sock', Path('/run/celestia-vpn-auth.sock'),
             *(SYSTEM/name for name in UNITS)]
    check(not any(os.path.lexists(path) for path in files), 'Existing VPN files require review')
    check(all(p.parent.resolve(strict=True) == p.parent for p in files))
    check(run(*PHP, '-r', "require 'vendor/autoload.php'; echo class_exists("
              "App\\Services\\Authentication\\ProviderCredentialAttachments::class) ? 'OK' : 'missing';") == 'OK',
          'Auth API release lacks Nova ID credential support')
    private = run('wg', 'genkey')
    public = run('wg', 'pubkey', data=private+'\n')
    check(re.fullmatch('[A-Za-z0-9+/]{43}=', public))
    config = f"""[Interface]
Address = 10.77.241.1/24
ListenPort = 51821
PrivateKey = {private}
PostUp = /usr/bin/python3 -IB {APP}/owner_vpn.py --sync
"""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    services = ['celestia-vpn-auth.socket', 'celestia-vpn.socket', WG]
    started = migrated = reloaded = configured = False
    try:
        APP.mkdir(mode=0o700)
        DATA.mkdir(mode=0o700)
        put(APP/'owner_vpn.py', worker)
        put(APP/'policy.json', json.dumps(dict(accounts=[account], endpoint=endpoint, public=public)))
        put(DATA/'peers.json', '{}')
        put(CONF, config)
        put(AUTH, verifier)
        run(*PHP, '-l', data=verifier)
        for name, body in UNITS.items():
            put(SYSTEM/name, body, 0o644)
        run('systemctl', 'daemon-reload')
        started = True
        run('systemctl', 'enable', '--now', *services)
        run('systemctl', 'start', 'celestia-vpn.service')
        probe(account, configured=False)
        # Recheck the sealed baseline immediately before the atomic nft batch.
        boot['verify_control_plane'](state)
        migrated = True
        run('nft', '-f', '-', data=rules)
        state['config']['dashboard_vpn'] = True
        state['firewall'] = boot['verified_rules']()
        for path, content, mode in zip(paths, [helper, rules, json.dumps(state)+'\n'], [0o700, 0o600, 0o600]):
            boot['put'](path, content, mode)
        boot['verify_control_plane'](state)
        reloaded = True
        put(nginx, amended)
        run('/usr/sbin/nginx', '-t', '-q', '-c', nginx)
        run('systemctl', 'kill', '--kill-who=main', '--signal=HUP', 'celestia-portal.service')
        configured = True
        put(workers, json.dumps(dict(options, vpn=True)), uid=10001)
        restart()
        probe(account)
    except BaseException:
        print('Restoring previous owner controls.', file=sys.stderr)
        if configured:
            if previous is None:
                workers.unlink(missing_ok=True)
            else:
                put(workers, previous, uid=10001)
        if migrated:
            run('nft', '-f', '-', data=firewall)
            for path, content, mode in zip(paths, [old, firewall, raw], [0o700, 0o600, 0o600]):
                boot['put'](path, content, mode)
        if reloaded:
            put(nginx, original)
            run('systemctl', 'kill', '--kill-who=main', '--signal=HUP', 'celestia-portal.service')
        if started:
            run('systemctl', 'stop', 'celestia-vpn.socket', 'celestia-vpn.service')
            run('systemctl', 'disable', '--now', *services)
        for path in (CONF, AUTH, *(SYSTEM/name for name in UNITS)):
            path.unlink(missing_ok=True)
        for path in (APP/'owner_vpn.py', APP/'policy.json', DATA/'peers.json', DATA/'lock'):
            path.unlink(missing_ok=True)
        for path in (DATA, APP):
            if path.exists():
                path.rmdir()
        run('systemctl', 'daemon-reload')
        if configured:
            restart()
        raise
    print('VPN enabled for dashboard access. Allow inbound UDP 51821 at the provider.')


DNS_UNIT = """[Unit]
Description=Celestia private dashboard DNS
After=wg-quick@wg-celestia.service wg-quick@wg-cn-vpn.service
Requires=wg-quick@wg-celestia.service wg-quick@wg-cn-vpn.service

[Service]
DynamicUser=yes
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
Restart=on-failure
ExecStart=/usr/sbin/dnsmasq --keep-in-foreground --conf-file=/dev/null --no-hosts --bind-interfaces --listen-address=10.77.240.1 --local=/dashboard.network.epicnova.net/ --host-record=dashboard.network.epicnova.net,10.77.240.1 --cache-size=0

[Install]
WantedBy=multi-user.target
"""


def mobile_dns(helper, check_only):
    boot = {'__name__': 'bootstrap'}
    exec(compile(helper, 'bootstrap', 'exec'), boot)
    paths = [boot[k] for k in ('HELPER','RULES','STATE')]
    original = [p.read_text() for p in paths]
    state = json.loads(original[2])
    boot['verify_control_plane'](state)
    cfg = state['config']
    check(cfg['dashboard_vpn'] is True)
    unit = SYSTEM/'celestia-vpn-dns.service'
    fresh = not os.path.lexists(unit)
    check(fresh or (unit.resolve(strict=True) == unit and unit.stat().st_uid == 0
                    and not unit.stat().st_mode & 0o022 and unit.read_text() == DNS_UNIT),
          'Review the existing private DNS service.')
    if check_only:
        check(not fresh and cfg.get('dashboard_dns') is True, 'Install private VPN DNS first.')
    elif not Path('/usr/sbin/dnsmasq').exists():
        run('apt-get','install','-y','--no-install-recommends','dnsmasq-base', timeout=180)
    rules = boot['firewall'](dict(cfg, dashboard_dns=True), True)
    run('nft','-c','-f','-', data=rules)
    changed = False
    try:
        if not check_only:
            if fresh:
                put(unit, DNS_UNIT, 0o644)
                run('systemctl','daemon-reload')
            run('systemctl','enable','--now',unit.name)
        run('systemctl','is-active','--quiet',unit.name)
        query = os.urandom(2) + bytes.fromhex('01000001000000000000') + b'\x09dashboard\x07network\x08epicnova\x03net\0\0\1\0\1'
        for _ in range(10):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(.4)
                    sock.connect(('10.77.240.1',53))
                    sock.send(query)
                    answer = sock.recv(512)
                if answer[:2] == query[:2] and answer.endswith(socket.inet_aton('10.77.240.1')):
                    break
            except OSError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError('Private DNS did not return the VPN dashboard address.')
        if not check_only and original[:2] != [helper, rules]:
            boot['verify_control_plane'](state)
            changed = True
            run('nft','-f','-',data=rules)
            cfg['dashboard_dns'] = True
            state['firewall'] = boot['verified_rules']()
            for path, body, mode in zip(paths,[helper,rules,json.dumps(state)+'\n'],[0o700,0o600,0o600]):
                boot['put'](path,body,mode)
            boot['verify_control_plane'](state)
    except BaseException:
        if changed:
            run('nft','-f','-',data=original[1])
            for path, body, mode in zip(paths,original,[0o700,0o600,0o600]):
                boot['put'](path,body,mode)
        if fresh and unit.exists():
            run('systemctl','disable','--now',unit.name)
            unit.unlink()
            run('systemctl','daemon-reload')
        raise


def upgrade_notice(check_only):
    nginx = ROOT/'nginx.conf'
    if 'zone=dashboard_peer:' not in nginx.read_text():
        return
    notice = _dashboard_notice
    renewal = notice.TLS/'renew.py'
    old = None
    if os.path.lexists(renewal):
        check(renewal.resolve(strict=True) == renewal and renewal.stat().st_uid == 0 and not renewal.stat().st_mode & 0o077)
        old = renewal.read_text()
        check(old == renewal_code or hashlib.sha256(old.encode()).hexdigest() ==
              '65c99c951568d7f147784cd8fd84fd8da50a6f2c7730f8fd5fefbebe54bf27ea',
              'Review custom renewal. Run cloudflare_tls.py --dashboard to refresh the public VPN notice.')
    if check_only:
        check(notice.config(nginx.read_text())[0] == nginx.read_text() and
              (notice.PUBLIC/'notice.html').read_bytes() == notice.waiting_page())
        return
    notice.preflight(ROOT)
    if old and old != renewal_code:
        put(renewal, renewal_code)
    try:
        notice.deploy(ROOT,(notice.TLS/'site.crt').read_bytes(),(notice.TLS/'site.key').read_bytes(),
                      lambda p,b: put(p,b.decode()),run)
    except BaseException:
        if old and old != renewal_code:
            put(renewal,old)
        raise


def execute(helper, worker, verifier, check_only):
    with contextlib.ExitStack() as stack:
        for path in (ROOT/'.deployment.lock', ROOT/'gateway-repair.lock', Path('/var/lib/celestia-bootstrap/lock')):
            if check_only and path.name == 'gateway-repair.lock' and not path.exists():
                continue
            lock = stack.enter_context(path.open('rb' if check_only else 'a'))
            mode = fcntl.LOCK_SH if check_only else fcntl.LOCK_EX
            fcntl.flock(lock, mode | fcntl.LOCK_NB)
        install(helper, worker, verifier, check_only)
        mobile_dns(helper, check_only)
        upgrade_notice(check_only)


def payload(check_only=False):
    folder = Path(__file__).parent
    helper = (folder/'server-bootstrap/ubuntu22.sh').read_text().split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0] + '\n'
    worker = (folder/'owner_vpn.py').read_text()
    verifier = (folder/'owner_vpn_auth.php').read_text()
    compile(worker, 'worker', 'exec')
    program = Path(__file__).read_text().split('\ndef payload(')[0]
    import dashboard_notice, cloudflare_tls
    program += "\n" + dashboard_notice.bundle() + "renewal_code=" + repr(cloudflare_tls.bundle(True)) + "\n"
    return (program + f"""
try:
    execute({helper!r}, {worker!r}, {verifier!r}, {check_only!r})
except RuntimeError as error:
    sys.exit(str(error))
except Exception as error:
    sys.exit('Check the locked owner installation and VPN files (' + type(error).__name__ + ')')
""").encode()


def qr_lines(qr):
    n = qr['size']
    bits = qr['modules']
    check(type(n) is int and 21 <= n <= 69 and len(bits) == n*n and re.fullmatch('[01]+', bits))
    rows = ['0'*(n+8)] * 4 + ['0000'+bits[i:i+n]+'0000' for i in range(0, n*n, n)] + ['0'*(n+8)] * 5
    for top, bottom in zip(rows[::2], rows[1::2]):
        yield ''.join(' ▄▀█'[int(t)*2 + int(b)] for t, b in zip(top, bottom))


def enroll(ssh, env):
    # Nothing sensitive in arguments, environment variables, files or stdout.
    # An existing enrollment is refused by the Nova ID service before setup.
    source = Path(__file__).with_name('owner_vpn_enroll.php').read_text().removeprefix('<?php')
    command = """import json,os,uuid
account=str(uuid.UUID(json.load(open('/etc/celestia-owner/installed.json'))['initial_account']))
os.execv('/usr/bin/docker',""" + repr([*PHP, '-r', source, '--']) + "+[account])"
    remote = 'sudo -n /usr/bin/python3 -IBc ' + shlex.quote(command)
    with open('/dev/tty', 'w', encoding='utf-8') as tty, open('/dev/tty', encoding='utf-8') as prompt:
        tty.write('This enables authenticator codes for future Nova ID sign-ins. Keep the authenticator safe.\n')
        tty.write('Only continue in a private terminal. Type ENROLL to continue: ')
        tty.flush()
        if prompt.readline().strip() != 'ENROLL':
            return
        password = getpass.getpass('Nova ID password: ', stream=tty)
        check(0 < len(password) <= 512)
        with subprocess.Popen([*ssh, remote], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as proc:
            try:
                proc.stdin.write((json.dumps(password, ensure_ascii=False)+'\n').encode())
                proc.stdin.flush()
                line = proc.stdout.readline(8192)
                check(line, 'Check your password, provider release, and whether an authenticator is already active.')
                lines = list(qr_lines(json.loads(line)))
                size = os.get_terminal_size(tty.fileno())
                check(size.columns > len(lines[0]) and size.lines >= len(lines)+3, 'Enlarge the terminal and retry.')
                tty.write('Scan the code in your authenticator app.\n\033[?1049h\033[H\033[30;107m')
                try:
                    tty.write('\n'.join(lines)+'\033[0m\n')
                    tty.flush()
                    code = getpass.getpass('Enter the six-digit code to confirm enrollment: ', stream=tty)
                finally:
                    tty.write('\033[0m\033[?1049l')
                    tty.flush()
                check(re.fullmatch('[0-9]{6}', code), 'Expected a six-digit code')
                proc.stdin.write((code+'\n').encode())
                proc.stdin.flush()
                check(proc.stdout.readline(16) == b'OK\n' and proc.wait(timeout=20) == 0,
                      'Enrollment not confirmed. Check your authenticator before retrying.')
            finally:
                if proc.poll() is None:
                    proc.terminate()
    print('Authenticator confirmed. Use a fresh code for each sign-in and VPN download.')


def main():
    import owner
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, default=Path.home()/'.celestia-owner')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--enroll', action='store_true', help='Enroll the initial owner in Nova ID authenticator sign-in')
    modes.add_argument('--check', action='store_true', help='Read-only diagnosis of the owner grant and VPN worker')
    args = parser.parse_args()
    workspace = args.workspace.expanduser().resolve()
    cfg = json.loads(owner.private(workspace, 'owner.json'))
    pin = workspace/Path(cfg.get('host_key') or 'host.pub').expanduser()
    identity = Path(cfg['identity']).expanduser()
    check(identity.is_absolute(), 'Check owner identity')
    with owner.bootstrap.owner_connection(identity, pin) as ssh:
        if args.enroll:
            enroll(ssh, owner.bootstrap.fido_env())
        else:
            result = subprocess.run([*ssh, 'sudo -n /usr/bin/python3 -IB -'], input=payload(args.check),
                                    env=owner.bootstrap.fido_env())
            if result.returncode:
                sys.exit(result.returncode)


if __name__ == '__main__':
    main()
