"""Socket-activated owner VPN provisioner. Never stores client private keys."""
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time

INTERFACE = 'wg-cn-vpn'
ROOT = Path('/var/lib/celestia-vpn')
POLICY = Path('/etc/celestia-owner/vpn/policy.json')
AUTH = '/run/celestia-vpn-auth.sock'
PICKUP = '/run/celestia-vpn-pickup.sock'
PENDING = re.compile('pending:[a-f0-9]{64}')
UUID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
DEVICE = re.compile(r'[A-Za-z0-9_-]{1,32}')
POOL = [f'10.77.241.{i}/32' for i in range(2, 255)]


def check(ok):
    if not ok:
        raise ValueError('Check VPN installation')


def allowed(ok):
    if not ok:
        raise PermissionError


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(json.dumps(data).encode())
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def wg(*args, data=''):
    # wg pubkey reads the newly generated private key over a pipe only.
    result = subprocess.run(['/usr/bin/wg', *args], input=data, text=True, capture_output=True,
                            timeout=1, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
    check(result.returncode == 0)
    return result.stdout.strip()


def key(raw):
    check(re.fullmatch(r'[A-Za-z0-9+/]{43}=', raw) and len(base64.b64decode(raw, validate=True)) == 32)
    return raw


def authorize(request):
    # A separate, fixed service invokes the installed Nova ID verifier. This
    # network worker has neither the Auth credentials nor the Docker socket.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(2.35)
        conn.connect(AUTH)
        conn.sendall(json.dumps(request, ensure_ascii=False).encode())
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile('rb') as reply:
            raw = reply.read(1025)
    if 'target' not in request:
        allowed(raw == b'OK')
        return
    # A legacy verifier can consume a code but cannot resolve an assignment.
    # Never silently issue a personal profile when a target was requested.
    allowed(0 < len(raw) <= 1024 and raw.startswith(b'{'))
    target = json.loads(raw)
    allowed(recipient(target))
    return target


def recipient(target):
    return (isinstance(target, dict) and set(target) == {'id', 'email', 'name'}
            and all(isinstance(v, str) and v.isprintable() for v in target.values())
            and UUID.fullmatch(target['id']) and len(target['name'].encode()) <= 96
            and len(target['email'].encode()) <= 254 and re.fullmatch(r'[^@\s]+@[^@\s]+', target['email']))


def assigned(row):
    # 'account' is always the issuer. Old personal entries have no recipient.
    return row['target']['id'] if 'target' in row else row['account']


def validate(peers):
    check(isinstance(peers, dict) and len(peers) <= len(POOL))
    seen = set()
    for public, row in peers.items():
        if not PENDING.fullmatch(public):
            key(public)
        check(set(row) - {'target'} == {'account', 'device', 'address'} and UUID.fullmatch(row['account'])
              and ('target' not in row or recipient(row['target']))
              and DEVICE.fullmatch(row['device']) and row['address'] in POOL
              and (assigned(row), row['device'].lower()) not in seen)
        seen.add((assigned(row), row['device'].lower()))
    check(len({row['address'] for row in peers.values()}) == len(peers))


def reconcile(peers, *, verify_only=False):
    # This interface belongs exclusively to this worker. Synchronize only peer
    # public keys and /32s. Never open the server configuration or bootstrap WG.
    validate(peers)
    expected = {public: row['address'] for public, row in peers.items() if not PENDING.fullmatch(public)}

    def current():
        return dict(line.split(None, 1) for line in wg('show', INTERFACE, 'allowed-ips').splitlines())

    live = current()
    if verify_only:
        check(live == expected)
        return
    changes = []
    for public in live.keys() - expected.keys():
        changes.extend(('peer', key(public), 'remove'))
    for public, address in expected.items():
        if live.get(public) != address:
            changes.extend(('peer', public, 'allowed-ips', address))
    if changes:
        wg('set', INTERFACE, *changes)
        check(current() == expected)


def replace(peers, updated):
    validate(updated)
    try:
        write(ROOT / 'peers.json', updated)
        reconcile(updated)
    except Exception:
        write(ROOT / 'peers.json', peers)
        reconcile(peers)
        raise


def identifier(account, public, target=None):
    binding = account + ':' + public
    if target:
        binding += ':' + target['id']
    return hashlib.sha256(binding.encode()).hexdigest()


def handle(req, sync=False, *, pickup=False):
    probe = not sync and set(req) == {'account', 'command'} and req['command'] == 'vpn.status'
    with (ROOT / 'lock').open('rb' if probe else 'ab') as lock:
        fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
        policy = json.loads(POLICY.read_bytes())
        check(isinstance(policy['accounts'], list) and all(UUID.fullmatch(a) for a in policy['accounts']))
        if not sync and not pickup:
            allowed(req['account'] in policy['accounts'])
        address = str(ipaddress.IPv4Address(policy['endpoint']))
        check(key(policy['public']) == wg('show', INTERFACE, 'public-key')
              and wg('show', INTERFACE, 'listen-port') == '51821')
        peers = json.loads((ROOT / 'peers.json').read_bytes())
        validate(peers)
        # Permanently remove withdrawn local grants, even after a reboot.
        valid = {k: v for k, v in peers.items() if v['account'] in policy['accounts']}
        if probe:
            check(valid == peers)
            reconcile(peers, verify_only=True)
            return dict(assignment=True)
        if valid != peers:
            write(ROOT / 'peers.json', valid)
        peers = valid
        reconcile(peers)
        if sync:
            return

        if pickup:
            # Only the dedicated root-owned listener accepts a website pickup.
            # The website cannot select an issuer, routes, or an arbitrary address.
            allowed(set(req) == {'command','subject','ticket','reservation','public'}
                    and req['command'] == 'vpn.pickup' and UUID.fullmatch(req['subject'])
                    and re.fullmatch('[A-Za-z0-9]{64}', req['ticket'])
                    and re.fullmatch('[a-f0-9]{64}', req['reservation']))
            pending = 'pending:' + req['reservation']
            allowed(pending in peers and assigned(peers[pending]) == req['subject'])
            public = key(req['public'])
            decoded = base64.b64decode(public, validate=True)
            allowed(public == base64.b64encode(decoded).decode() and any(decoded)
                    and public not in peers and public != policy['public'])
            row = peers[pending]
            authorize(dict(command='vpn.pickup', account=row['account'],
                           subject=req['subject'], ticket=req['ticket']))
            updated = dict(peers)
            del updated[pending]
            updated[public] = row
            replace(peers, updated)
            return dict(address=row['address'], server=policy['public'], endpoint=address)

        account = req['account']
        own = {identifier(account, public, row.get('target')): public
               for public, row in peers.items() if row['account'] == account}
        available = len(own) < 16 and len(peers) < len(POOL)
        if set(req) == {'account'}:
            return dict(available=available, assignment=True, reservation=True, devices=[
                dict(id=i, device=peers[k]['device'], address=peers[k]['address'],
                     pending=bool(PENDING.fullmatch(k)),
                     target=peers[k].get('target')) for i, k in own.items()])
        allowed(UUID.fullmatch(req['jti']))
        if req['command'] == 'vpn.revoke':
            allowed(set(req) == {'command', 'account', 'jti', 'id'} and req['id'] in own)
            authorize(req)
            replace(peers, {k: v for k, v in peers.items() if k != own[req['id']]})
            return dict(revoked=True)
        collecting = req['command'] == 'vpn.collect'
        if collecting:
            allowed(set(req) == {'command', 'account', 'jti', 'id', 'otp'} and req['id'] in own)
            pending = own[req['id']]
            allowed(PENDING.fullmatch(pending) and assigned(peers[pending]) == account)
        else:
            allowed(set(req) - {'target'} == {'command', 'account', 'jti', 'device', 'otp'}
                    and req['command'] in ('vpn.create', 'vpn.reserve')
                    and available and DEVICE.fullmatch(req['device'])
                    and ('target' not in req or isinstance(req['target'], str) and req['target'].isprintable()
                         and 0 < len(req['target'].encode()) <= 254 and not re.search(r'\s', req['target'])))
        allowed(re.fullmatch('[0-9]{6}', req['otp']))
        def capacity(target_id):
            assigned_peers = [row for row in peers.values() if assigned(row) == target_id]
            allowed(len(assigned_peers) < 16 and
                    all(req['device'].lower() != row['device'].lower() for row in assigned_peers))
        if not collecting and 'target' not in req:
            capacity(account)
        # Persist only attempt timestamps. A restart cannot reset the throttle.
        limiter = ROOT / (account + '.attempts')
        now = time.time()
        attempts = [t for t in json.loads(limiter.read_bytes()) if t > now - 60] if limiter.exists() else []
        allowed(len(attempts) < 5)
        write(limiter, [*attempts, now])
        target = authorize(req)
        if 'target' in req:
            allowed(recipient(target))
            capacity(target['id'])
        updated = dict(peers)
        if collecting:
            row = updated.pop(pending)
            ip = row['address']
        else:
            occupied = {row['address'] for row in peers.values()}
            ip = next(ip for ip in POOL if ip not in occupied)
            row = dict(account=account, device=req['device'], address=ip)
            if 'target' in req:
                row['target'] = target
            if req['command'] == 'vpn.reserve':
                pending = 'pending:' + secrets.token_hex(32)
                check(pending not in peers)
                replace(peers, {**peers, pending: row})
                return dict(reserved=True)

        private = key(wg('genkey'))
        public = key(wg('pubkey', data=private + '\n'))
        check(public not in peers and public != policy['public'])
        content = f"""[Interface]
PrivateKey = {private}
Address = {ip}
DNS = 10.77.240.1

[Peer]
PublicKey = {policy['public']}
Endpoint = {address}:51821
AllowedIPs = 10.77.240.1/32
PersistentKeepalive = 25
"""
        replace(peers, {**updated, public: row})
        return dict(filename='vpn-' + identifier(account, public, row.get('target'))[:11] + '.conf',
                    data=base64.b64encode(content.encode()).decode())


def respond(conn, *, pickup=False):
    conn.settimeout(.5)
    _, uid, _ = struct.unpack('iII', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('iII')))
    allowed(uid == (0 if pickup else 10001))
    packet = conn.recv(2049)
    allowed(0 < len(packet) <= 2048)
    req = json.loads(packet)
    allowed(time.monotonic() < req.pop('before'))
    try:
        result = handle(req, pickup=True) if pickup else handle(req)
    except PermissionError:
        result = {'denied': True}
    conn.send(json.dumps(result).encode())


def main():
    os.umask(0o077)
    if sys.argv[1:] == ['--authorize']:
        # Only the separate root-only auth service has Docker access. Static
        # source is root-owned. The account, JTI and code use stdin exclusively.
        source = POLICY.with_name('owner_vpn_auth.php').read_text().removeprefix('<?php')
        os.execv('/usr/bin/docker', ['docker', 'exec', '-i', '--user', 'www-data', '--workdir', '/srv/auth',
                                     'cn-owner-auth-api', 'php', '-r', source])
    if sys.argv[1:] == ['--sync']:
        handle(None, sync=True)
        return
    check(sys.argv[1:] == ['--serve'] and os.environ.get('LISTEN_FDS') == '2'
          and os.environ.get('LISTEN_PID') == str(os.getpid()))
    with socket.socket(fileno=3) as first, socket.socket(fileno=4) as second:
        check({first.getsockname(), second.getsockname()} ==
              {PICKUP, '/etc/celestia-owner/secrets/celestia/vpn.sock'})
        while True:
            listener = select.select([first, second], [], [])[0][0]
            conn, _ = listener.accept()
            with conn:
                try:
                    respond(conn, pickup=listener.getsockname() == PICKUP)
                except (ValueError, KeyError, TypeError, PermissionError, RecursionError, AttributeError, OSError, subprocess.SubprocessError):
                    # Never echo exception strings or request data into the journal.
                    continue


if __name__ == '__main__':
    main()
