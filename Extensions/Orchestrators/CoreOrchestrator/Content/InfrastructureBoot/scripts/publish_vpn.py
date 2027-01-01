"""Offer one already assigned WireGuard peer to its recipient through the NovaVerse Team Dashboard."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import ssl
import stat
import subprocess
import sys
import zipfile

FILES = ('setup.py', 'Linux.sh', 'macOS.command', 'Windows.cmd', 'README.txt')
ROOT = Path('/etc/celestia-owner')
LIVE = Path('/var/lib/celestia-vpn/peers.json')
LABEL = b'NovaVerse Team VPN v1'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args, data=b''):
    result = subprocess.run(args, input=data, capture_output=True, timeout=30, check=False)
    require(result.returncode == 0, 'Check WireGuard, the installed NovaVerse image and its database migration.')
    return result.stdout.decode('ascii').strip()


def recipient(profile, policy, peers, live):
    # Reconstruct the only supported configuration, including endpoint and routes.
    # A pasted PostUp hook, owner/admin profile or stale interface must never ship.
    found = re.fullmatch(r'\[Interface\]\nPrivateKey = ([a-zA-Z0-9+/]{43}=)\nAddress = (10\.77\.241\.\d{1,3}/32)\n(?:DNS = 10\.77\.240\.1\n)?\n'
                         r'\[Peer\]\nPublicKey = ([a-zA-Z0-9+/]{43}=)\nEndpoint = ([0-9.]+):51821\n'
                         r'AllowedIPs = 10\.77\.240\.1/32\nPersistentKeepalive = 25\n', profile)
    require(found, 'Choose an unmodified team .conf generated in VPN access.')
    private, ip, server, endpoint = found.groups()
    public = command('/usr/bin/wg', 'pubkey', data=(private+'\n').encode())
    row = peers.get(public, {})
    target = row.get('target', {})
    require(row.get('account') in policy['accounts'] and row.get('address') == ip and live.get(public) == ip
            and server == policy['public'] and endpoint == policy['endpoint']
            and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', target.get('id', '')),
            'Only an active peer assigned to an explicit Nova ID is eligible. Select a recipient under VPN access.')
    return target['id']


def seal(files, profile, ca, subject):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise RuntimeError('Install python3-cryptography on the Ubuntu owner.') from None
    require(set(files) == set(FILES), 'Unexpected installer files.')
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as package:
        for name, content in {**files, 'CelestiaVPN.conf':profile, 'CelestiaCA.crt':ca}.items():
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | (0o700 if name.endswith(('.command','.sh')) else 0o600)) << 16
            package.writestr(entry, content, compress_type=zipfile.ZIP_DEFLATED)
    key, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    envelope = nonce + AESGCM(key).encrypt(nonce, archive.getvalue(), LABEL)
    packet = dict(subject=subject, proof=hashlib.sha256(key).hexdigest(),
                  envelope=base64.b64encode(envelope).decode())
    return packet, base64.urlsafe_b64encode(key).decode().rstrip('='), hashlib.sha256(archive.getvalue()).hexdigest()


def remote(packet):
    os.umask(0o077)
    policy = json.loads((ROOT/'vpn/policy.json').read_bytes())
    peers = json.loads(LIVE.read_bytes())
    interface = 'wg-cn-vpn'
    require(command('/usr/bin/wg','show',interface,'public-key') == policy['public'], 'Check the VPN server identity.')
    live = dict(line.split(None,1) for line in command('/usr/bin/wg','show',interface,'allowed-ips').splitlines())
    subject = recipient(packet['profile'],policy,peers,live)
    installed = json.loads((ROOT/'installed.json').read_bytes())
    name = 'cn-owner-novaverse'
    require(command('/usr/bin/docker','inspect','--format','{{.Image}}',name) == installed['images']['novaverse'],
            'Unexpected NovaVerse image.')
    # Extract only the public CA certificate. Its signing key never enters the delivery.
    ca = command('/usr/bin/openssl','x509','-in',ROOT/'trust/keyforge.crt','-outform','PEM')+'\n'
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(ca)).hexdigest()
    delivery, secret, archive_hash = seal(packet['files'],packet['profile'],ca,subject)
    result = command('/usr/bin/docker','exec','-i','--user','www-data','--workdir','/srv/site',name,
                     'php','artisan','team:offer-vpn','--no-interaction',data=json.dumps(delivery).encode())
    require(result == 'queued', 'NovaVerse did not confirm delivery.')
    print(json.dumps([subject, secret, fingerprint, archive_hash]))


def main():
    import owner
    import upgrade_portal
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',type=Path,help='Assigned personal .conf from VPN access, never owner.conf')
    parser.add_argument('--workspace',type=Path,default=Path.home()/'.celestia-owner')
    args = parser.parse_args()
    require(sys.stdout.isatty(), 'Run in a private terminal. Do not redirect or record the output.')
    path = args.profile.expanduser()
    require(path.suffix == '.conf' and path.name.lower() != 'owner.conf', 'Select a personal assignment.')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and 0 < info.st_size <= 1024,
                'Select your own regular device profile.')
        profile = stream.read(1025).decode('ascii')
    here = Path(__file__).resolve()
    files = {name:(here.parent/'team-vpn'/name).read_text() for name in FILES}
    files['Windows.cmd'] = files['Windows.cmd'].replace('\n','\r\n')
    packet = dict(source=here.read_text(), profile=profile, files=files)
    loader = ("import sys,json; p=json.load(sys.stdin); ns={'__name__':'delivery'}; "
              "exec(p.pop('source'),ns); ns['remote'](p)")
    with upgrade_portal.connection(args.workspace.expanduser().resolve()) as ssh:
        proc = subprocess.run([*ssh,'sudo -n /usr/bin/python3 -IBc '+shlex.quote(loader)],
                              env=owner.bootstrap.fido_env(), input=json.dumps(packet).encode(), stdout=subprocess.PIPE)
    require(proc.returncode == 0, 'Delivery not confirmed. Check the VPN assignment and the installed update.')
    subject, key, fingerprint, archive_hash = json.loads(proc.stdout)
    require(re.fullmatch('[a-z0-9-]{36}',subject) and re.fullmatch('[A-Za-z0-9_-]{43}',key)
            and all(re.fullmatch('[0-9a-f]{64}',v) for v in (fingerprint,archive_hash)), 'Unexpected delivery response.')
    print('Team Dashboard · one download within 30 minutes · replaces any pending offer for',subject)
    print('Verify the recipient, then share privately over a separate trusted channel.')
    print('Handoff key',key)
    print('ZIP SHA-256',archive_hash)
    print('CA SHA-256',fingerprint)


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except Exception:
        sys.exit('Check the assigned device profile, owner credentials and VPN connection.')
