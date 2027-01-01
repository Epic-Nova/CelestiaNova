"""Socket-activated view for the NovaVerse Team Dashboard."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import ssl
import time

ROOT = Path('/etc/celestia-owner')
POLICY = ROOT/'vpn/policy.json'
PEERS = Path('/var/lib/celestia-vpn/peers.json')
RUNTIME = ROOT/'storage/work/.runtime'
VERSION = '2.0.8'
OWNER_UID = 0
WEBSITE_UID = 82
REFERENCE = 'cdn:Protected/novaverse/team/vpn/setup.zip'
DIGEST = '43d38a1f78c745f49c180c4b63c207700c659af7ed889caa35a45a2e832e7dfa'
UUID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
POOL = frozenset(f'10.77.241.{i}/32' for i in range(2, 255))


def read(path, limit, private=False):
    if path.resolve(strict=True) != path:
        raise ValueError('Unsafe path')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as src:
        st = os.fstat(src.fileno())
        if (st.st_uid != OWNER_UID or not stat.S_ISREG(st.st_mode) or st.st_size > limit
                or st.st_mode & (0o077 if private else 0o022)):
            raise ValueError('Unsafe source')
        return src.read(limit + 1)


def profiles(subject):
    if not UUID.fullmatch(subject):
        raise ValueError('Invalid subject')
    issuers = json.loads(read(POLICY, 65536, True))['accounts']
    ledger = json.loads(read(PEERS, 524288, True))
    if (not isinstance(issuers, list) or not all(UUID.fullmatch(i) for i in issuers)
            or not isinstance(ledger, dict) or len(ledger) > len(POOL)):
        raise ValueError('Invalid VPN state')
    devices = []
    for identity, row in ledger.items():
        # account is the issuer, not necessarily the device owner. Never
        # fall back to the issuer on an invalid or incomplete assignment.
        if row['account'] not in issuers:
            continue
        recipient = row['target']['id'] if 'target' in row else row['account']
        if not UUID.fullmatch(recipient):
            raise ValueError('Invalid recipient')
        if recipient != subject:
            continue
        device, address = row['device'], row['address']
        if not re.fullmatch('[A-Za-z0-9_-]{1,32}', device) or address not in POOL:
            raise ValueError('Invalid device')
        item = dict(device=device, address=address)
        if re.fullmatch('pending:[0-9a-f]{64}', identity):
            item['reservation'] = identity[8:]
        devices.append(item)
    return sorted(devices, key=lambda row: row['device'].lower())


def index(size):
    asset = dict(reference=REFERENCE, version=VERSION, environment='production', deployment='release',
                 sha256=DIGEST, size=size, content_type='application/zip')
    return (json.dumps(dict(schema_version=1, assets=[asset]), sort_keys=True) + '\n').encode()


def scripts():
    # An existing, separately pinned publication keeps its own index.
    # Only the reviewed team object can be read through this socket.
    for name in ('cdn-publication', 'cdn-team-vpn-' + VERSION):
        root = RUNTIME/name
        try:
            blob = read(root/'objects'/DIGEST, 65536)
            if hashlib.sha256(blob).hexdigest() == DIGEST and read(root/'index.json', 4096) == index(len(blob)):
                return blob
        except (OSError, ValueError):
            continue
    raise ValueError('Installer unavailable')


def serve(conn):
    _, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != WEBSITE_UID:
        return
    conn.settimeout(1)
    with conn.makefile('rb') as stream:
        request = stream.readline(300)
    if request == b'certificate\n':
        pem = read(ROOT/'trust/keyforge.crt', 32768).decode('ascii')
        der = ssl.PEM_cert_to_DER_cert(pem)
        if ssl.DER_cert_to_PEM_cert(der).strip() == pem.strip():
            conn.sendall(pem.encode())
        return
    match = re.fullmatch(r'pickup (' + UUID.pattern + r') ([a-f0-9]{64}) ([A-Za-z0-9+/]{43}=) ([A-Za-z0-9]{64})\n',
                         request.decode('ascii'))
    if match:
        subject, reservation, public, ticket = match.groups()
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
            peer.settimeout(3)
            peer.connect('/run/celestia-vpn-pickup.sock')
            if struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != 0:
                return
            peer.send(json.dumps(dict(command='vpn.pickup', subject=subject, reservation=reservation,
                                      public=public, ticket=ticket, before=time.monotonic()+.5)).encode())
            result = json.loads(peer.recv(1024))
            if set(result) == {'address','server','endpoint'}:
                conn.sendall(json.dumps(result).encode())
        return
    if request == b'scripts\n':
        conn.sendall(scripts())
    elif request.startswith(b'profiles ') and request.endswith(b'\n'):
        subject = request[9:-1].decode('ascii')
        if UUID.fullmatch(subject):
            try:
                result = profiles(subject)
            except (OSError, ValueError, TypeError, KeyError):
                result = None
            conn.sendall(json.dumps({'profiles': result}).encode())


if __name__ == '__main__' and sys.argv[1:] == ['--serve']:
    with socket.socket(fileno=0) as client:
        serve(client)
