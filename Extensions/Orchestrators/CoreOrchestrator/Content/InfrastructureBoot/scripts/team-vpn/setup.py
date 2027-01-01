"""Install one Celestia dashboard peer. Run with Python 3.9+ in isolated mode (-I)."""
import argparse
import ctypes
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import time

NAME = 'CelestiaVPN'
ADDRESS = '10.77.240.1'
DASHBOARD = 'dashboard.network.epicnova.net'
HOST_ENTRY = f'{ADDRESS} {DASHBOARD} # CelestiaVPN managed'.encode('ascii')
WINDOWS = sys.platform == 'win32'
MAC = sys.platform == 'darwin'
SYSTEM = Path(os.environ.get('SystemRoot', r'C:\Windows'))/'System32'
BASE = Path(os.environ.get('ProgramFiles', r'C:\Program Files'))
WG = BASE/'WireGuard/wireguard.exe'
ROOT = BASE/NAME if WINDOWS else Path('/etc/celestia-vpn')
CONF = ROOT/(NAME+'.conf')
CA = ROOT/'CelestiaCA.crt'
HOSTS = SYSTEM/'drivers/etc/hosts' if WINDOWS else Path('/etc/hosts')
SOURCE = Path(__file__).resolve().parent


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, optional=False):
    result = subprocess.run([str(x) for x in args], capture_output=True, timeout=60, check=False)
    check(optional or result.returncode == 0, 'Failed to run '+Path(args[0]).name+'. Check prerequisites and permissions.')
    return result


def validated(raw):
    # No shell hooks, DNS overrides, extra peers, forwarded ports or default routes.
    key = r'[A-Za-z0-9+/]{43}='
    data = raw.decode('ascii').replace('\r\n','\n')
    found = re.fullmatch(r'\[Interface\]\nPrivateKey = '+key+r'\nAddress = (10\.77\.241\.[0-9]{1,3})/32\n(?:DNS = 10\.77\.240\.1\n)?\n'
                         r'\[Peer\]\nPublicKey = '+key+r'\nEndpoint = ([0-9.]+):51821\n'
                         r'AllowedIPs = 10\.77\.240\.1/32\nPersistentKeepalive = 25\n', data)
    check(found and 2 <= ipaddress.IPv4Address(found[1]).packed[-1] <= 254
          and ipaddress.IPv4Address(found[2]).is_global, 'Invalid dashboard-only profile.')
    return data.replace('DNS = 10.77.240.1\n', '').encode('ascii')


def certificate(raw):
    check(len(raw) < 32768 and raw.count(b'-----BEGIN ') == 1, 'Expected exactly one public CA.')
    der = ssl.PEM_cert_to_DER_cert(raw.decode('ascii'))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=der)
    check(der in context.get_ca_certs(binary_form=True) and
          ssl.DER_cert_to_PEM_cert(der).strip() == raw.decode('ascii').strip(), 'Expected one CA in PEM format.')
    return der, hashlib.sha256(der).hexdigest()


def edit_hosts(before, enable):
    lines = before.splitlines(keepends=True)
    owned = [line for line in lines if line.rstrip(b'\r\n') == HOST_ENTRY]
    check(len(owned) <= 1, 'Conflicting managed hosts entries. Check the hosts file.')
    if not enable:
        return b''.join(line for line in lines if line not in owned)
    for line in lines:
        names = line.split(b'#', 1)[0].lower().split()[1:]
        check(line in owned or DASHBOARD.encode() not in [n.rstrip(b'.') for n in names],
              'Existing dashboard hosts entry. Keep it separate or remove it manually first.')
    if owned:
        return before
    newline = b'\r\n' if WINDOWS or b'\r\n' in before else b'\n'
    prefix = b'' if not before or before.endswith(b'\n') else newline
    return before + prefix + HOST_ENTRY + newline


def hosts(enable):
    before = HOSTS.read_bytes()
    after = edit_hosts(before,enable)
    if after == before:
        return
    check(HOSTS.is_file() and not HOSTS.is_symlink() and HOSTS.read_bytes()==before, 'Check the system hosts file.')
    # Preserve OS permissions, ACLs and labels. Keep the existing content on a write failure.
    with HOSTS.open('r+b') as out:
        try:
            out.write(after)
            out.truncate()
            out.flush()
            os.fsync(out.fileno())
        except OSError:
            out.seek(0)
            out.write(before)
            out.truncate()
            raise
    if WINDOWS:
        run(SYSTEM/'ipconfig.exe','/flushdns',optional=True)
    elif MAC:
        run('/usr/bin/dscacheutil','-flushcache',optional=True)
    elif shutil.which('resolvectl'):
        run('resolvectl','flush-caches',optional=True)


def tunnel(up):
    if WINDOWS:
        run(WG, '/installtunnelservice' if up else '/uninstalltunnelservice', CONF if up else NAME)
    else:
        run('wg-quick', 'up' if up else 'down', CONF)


def check_private_tls():
    # Ignore ambient system anchors until the private hostname and CA have been verified.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(CA))
    for _ in range(8):
        try:
            with socket.create_connection((ADDRESS,443),timeout=3) as raw:
                with context.wrap_socket(raw,server_hostname=DASHBOARD) as stream:
                    if hasattr(stream,'get_verified_chain'):
                        check(stream.get_verified_chain()[-1] == certificate(CA.read_bytes())[0],
                              'Unexpected dashboard certificate issuer.')
                    stream.sendall(f'HEAD /network/control/ HTTP/1.1\r\nHost: {DASHBOARD}\r\nConnection: close\r\n\r\n'.encode())
                    with stream.makefile('rb') as reply:
                        check(re.match(rb'HTTP/1\.[01] [23]\d\d ',reply.readline(256)), 'Private dashboard is unavailable.')
                    return
        except ssl.SSLCertVerificationError:
            raise RuntimeError('The private dashboard certificate did not verify.') from None
        except OSError:
            time.sleep(1)
    raise RuntimeError('No private HTTPS response. Check the VPN peer and outbound UDP port 51821.')


def linux_trust():
    if shutil.which('update-ca-certificates'):
        return Path('/usr/local/share/ca-certificates/celestia-team.crt'), ['update-ca-certificates']
    if shutil.which('update-ca-trust'):
        return Path('/etc/pki/ca-trust/source/anchors/celestia-team.crt'), ['update-ca-trust','extract']
    raise RuntimeError('Install the system ca-certificates package first.')


def trust(der, digest):
    if WINDOWS:
        store = SYSTEM/'certutil.exe'
        if run(store, '-store','Root',hashlib.sha1(der).hexdigest(),optional=True).returncode:
            run(store,'-addstore','Root',CA)
    elif MAC:
        run('/usr/bin/security','add-trusted-cert','-d','-r','trustRoot','-p','ssl',
            '-k','/Library/Keychains/System.keychain',CA)
    else:
        anchor, update = linux_trust()
        check(not anchor.is_symlink(), 'Unexpected CA symlink.')
        if anchor.exists():
            check(certificate(anchor.read_bytes())[1] == digest, 'Different trusted CA already present.')
        else:
            with anchor.open('xb') as out:
                out.write(CA.read_bytes())
            anchor.chmod(0o644)
        run(*update)


def prepare(profile, pem):
    if not ROOT.exists():
        ROOT.mkdir(mode=0o700)
    check(not ROOT.is_symlink() and ROOT.is_dir(), 'Unsafe VPN folder.')
    if WINDOWS:
        check(not (ROOT.stat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT), 'Unexpected VPN folder link.')
        run(SYSTEM/'icacls.exe', ROOT, '/inheritance:r', '/grant:r',
            '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F')
    else:
        check(ROOT.stat().st_uid == 0 and not ROOT.stat().st_mode & 0o077, 'Private root directory required.')
    for path, data in [(CONF,profile),(CA,pem)]:
        check(not path.is_symlink(), 'Unexpected VPN file link.')
        if path.exists():
            check(path.is_file() and path.read_bytes()==data, 'Existing profile differs. Ask the operator before replacing it.')
        else:
            with path.open('xb') as out:
                out.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', choices=['connect','disconnect','check'], default='connect')
    args = parser.parse_args()
    check(WINDOWS or MAC or sys.platform.startswith('linux'), 'Unsupported OS.')
    if args.action=='check':
        validated((SOURCE/CONF.name).read_bytes())
        _,digest=certificate((SOURCE/CA.name).read_bytes())
        print('Package format OK. Confirm the CA SHA-256 independently before connecting.',digest)
        return
    if WINDOWS:
        check(ctypes.windll.shell32.IsUserAnAdmin() and WG.is_file(), 'Run as administrator with WireGuard installed.')
    else:
        os.umask(0o077)
        os.environ['PATH']='/usr/sbin:/usr/bin:/sbin:/bin'+(':/opt/homebrew/bin:/usr/local/bin' if MAC else '')
        check(os.geteuid()==0 and shutil.which('wg-quick') and shutil.which('wg'),
              'Run with sudo after installing wireguard-tools.')
        if not MAC:
            linux_trust()
    if args.action=='disconnect':
        check(CONF.is_file(), 'No installed CelestiaVPN profile.')
        try:
            tunnel(False)
        finally:
            hosts(False)
        print('Disconnected. The device profile and trusted CA remain installed.')
        return
    profile = validated((SOURCE/CONF.name).read_bytes())
    pem = (SOURCE/CA.name).read_bytes()
    der,digest = certificate(pem)
    print('This adds a system trust anchor, the dashboard host mapping and a WireGuard route to 10.77.240.1/32.')
    print('Only continue with the SHA-256 fingerprint received independently from your network operator.')
    supplied = input('Paste the CA fingerprint to approve installation, or press Enter to cancel > ')
    check(supplied.strip().lower().replace(':','') == digest, 'Cancelled. No changes.')
    edit_hosts(HOSTS.read_bytes(),True)
    prepare(profile,pem)
    tunnel(True)
    try:
        check_private_tls()
        hosts(True)
        check({row[4][0] for row in socket.getaddrinfo(DASHBOARD,443,type=socket.SOCK_STREAM)} == {ADDRESS},
              'Private name resolution failed.')
        trust(der,digest)
    except BaseException:
        try:
            hosts(False)
        finally:
            tunnel(False)
        raise
    print('Private HTTPS verified. Open https://'+DASHBOARD+'/network/control/')


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except (OSError,ValueError,subprocess.SubprocessError,EOFError):
        sys.exit('Installation stopped. Check the package, administrator permissions and WireGuard installation.')
