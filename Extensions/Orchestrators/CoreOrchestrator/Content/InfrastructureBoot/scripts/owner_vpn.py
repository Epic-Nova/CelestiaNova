"""Socket-activated owner VPN provisioner. Never stores client private keys."""
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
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
        conn.sendall(json.dumps(request).encode())
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile('rb') as reply:
            allowed(reply.read(3) == b'OK')


def validate(peers):
    check(isinstance(peers, dict) and len(peers) <= len(POOL))
    seen = set()
    for public, row in peers.items():
        key(public)
        check(set(row) == {'account', 'device', 'address'} and UUID.fullmatch(row['account'])
              and DEVICE.fullmatch(row['device']) and row['address'] in POOL
              and (row['account'], row['device'].lower()) not in seen)
        seen.add((row['account'], row['device'].lower()))
    check(len({row['address'] for row in peers.values()}) == len(peers))


def reconcile(peers):
    # This interface belongs exclusively to this worker. Synchronize only peer
    # public keys and /32s. Never open the server configuration or bootstrap WG.
    validate(peers)
    expected = {public: row['address'] for public, row in peers.items()}

    def current():
        return dict(line.split(None, 1) for line in wg('show', INTERFACE, 'allowed-ips').splitlines())

    live = current()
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


def identifier(account, public):
    return hashlib.sha256((account + ':' + public).encode()).hexdigest()


def handle(req, sync=False):
    with (ROOT / 'lock').open('ab') as lock:
        fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
        policy = json.loads(POLICY.read_bytes())
        check(isinstance(policy['accounts'], list) and all(UUID.fullmatch(a) for a in policy['accounts']))
        address = str(ipaddress.IPv4Address(policy['endpoint']))
        check(key(policy['public']) == wg('show', INTERFACE, 'public-key')
              and wg('show', INTERFACE, 'listen-port') == '51821')
        peers = json.loads((ROOT / 'peers.json').read_bytes())
        validate(peers)
        # Permanently remove withdrawn local grants, even after a reboot.
        valid = {k: v for k, v in peers.items() if v['account'] in policy['accounts']}
        if valid != peers:
            write(ROOT / 'peers.json', valid)
        peers = valid
        reconcile(peers)
        if sync:
            return

        account = req['account']
        allowed(account in policy['accounts'])
        own = {identifier(account, public): public for public, row in peers.items() if row['account'] == account}
        available = len(own) < 16 and len(peers) < len(POOL)
        if set(req) == {'account'}:
            return dict(available=available, devices=[
                dict(id=i, device=peers[k]['device'], address=peers[k]['address']) for i, k in own.items()])
        allowed(UUID.fullmatch(req['jti']))
        if req['command'] == 'vpn.revoke':
            allowed(set(req) == {'command', 'account', 'jti', 'id'} and req['id'] in own)
            authorize(req)
            replace(peers, {k: v for k, v in peers.items() if k != own[req['id']]})
            return dict(revoked=True)
        allowed(set(req) == {'command', 'account', 'jti', 'device', 'otp'} and req['command'] == 'vpn.create'
                and available and DEVICE.fullmatch(req['device']) and re.fullmatch('[0-9]{6}', req['otp'])
                and all(req['device'].lower() != peers[k]['device'].lower() for k in own.values()))
        # Persist only attempt timestamps. A restart cannot reset the throttle.
        limiter = ROOT / (account + '.attempts')
        now = time.time()
        attempts = [t for t in json.loads(limiter.read_bytes()) if t > now - 60] if limiter.exists() else []
        allowed(len(attempts) < 5)
        write(limiter, [*attempts, now])
        authorize(req)
        private = key(wg('genkey'))
        public = key(wg('pubkey', data=private + '\n'))
        check(public not in peers and public != policy['public'])
        occupied = {row['address'] for row in peers.values()}
        ip = next(ip for ip in POOL if ip not in occupied)
        content = f"""[Interface]
PrivateKey = {private}
Address = {ip}

[Peer]
PublicKey = {policy['public']}
Endpoint = {address}:51821
AllowedIPs = 10.77.240.1/32
PersistentKeepalive = 25
"""
        replace(peers, {**peers, public: dict(account=account, device=req['device'], address=ip)})
        return dict(filename='vpn-' + identifier(account, public)[:11] + '.conf',
                    data=base64.b64encode(content.encode()).decode())


def respond(conn):
    conn.settimeout(.5)
    _, uid, _ = struct.unpack('iII', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('iII')))
    allowed(uid == 10001)
    packet = conn.recv(2049)
    allowed(0 < len(packet) <= 2048)
    req = json.loads(packet)
    allowed(time.monotonic() < req.pop('before'))
    try:
        result = handle(req)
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
    check(sys.argv[1:] == ['--serve'] and os.environ.get('LISTEN_FDS') == '1'
          and os.environ.get('LISTEN_PID') == str(os.getpid()))
    with socket.socket(fileno=3) as listener:
        while True:
            conn, _ = listener.accept()
            with conn:
                try:
                    respond(conn)
                except (ValueError, KeyError, TypeError, RecursionError, AttributeError, OSError, subprocess.SubprocessError):
                    # Never echo exception strings or request data into the journal.
                    continue


if __name__ == '__main__':
    main()
