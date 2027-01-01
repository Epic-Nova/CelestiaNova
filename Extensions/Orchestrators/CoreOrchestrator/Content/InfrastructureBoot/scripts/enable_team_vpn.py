"""Seed the protected setup ZIP and connect the existing NovaVerse secrets mount."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import zipfile

import team_vpn_worker as worker

SCRIPTS = ('Linux.sh', 'Windows.cmd', 'macOS.command', 'setup.py')


def archive(entries):
    """Fixed metadata, explicit allowlist. No credentials, profiles or local files."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_STORED) as target:
        for name in (*SCRIPTS, 'README.txt'):
            data = entries['scripts/team-vpn/' + name].replace(b'\r\n', b'\n')
            if name == 'README.txt':
                _, marker, instructions = data.partition(b'Install Python')
                if not marker:
                    raise ValueError('Review the setup instructions')
                data = (b'Celestia VPN - setup scripts only\n\n'
                        b'Check the SHA-256 of this ZIP with your network operator before running it.\n'
                        b'Extract it into a private folder with your separately supplied CelestiaVPN.conf\n'
                        b'and CelestiaCA.crt. Never upload these two files to the CDN.\n\n' + marker + instructions)
            if name == 'Windows.cmd':
                data = data.replace(b'\n', b'\r\n')
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (0o100644 if name == 'README.txt' else 0o100755) << 16
            target.writestr(info, data)
    return output.getvalue()


def payload(entries):
    blob = archive(entries)
    if hashlib.sha256(blob).hexdigest() != worker.DIGEST:
        raise ValueError('Team installer does not match the reviewed release')
    source = entries['scripts/team_vpn_worker.py']
    # The installer uses a private module in memory on the owner. Only the
    # read-only worker is written to the host and executed by systemd.
    loader = (b'import types,sys\nworker=types.ModuleType("team_vpn_worker")\n'
              b'sys.modules[worker.__name__]=worker\nsource=' + repr(source).encode() +
              b'\nexec(source,vars(worker))\n')
    return loader + entries['scripts/enable_team_vpn.py'] + b'\ninstall(source,' + repr(blob).encode() + b')\n'


# Owner installation
ROOT = worker.ROOT
SECRETS = ROOT/'secrets/novaverse'
SOCKET = SECRETS/'team-vpn.sock'
SERVICE = ROOT/'team-vpn'
SYSTEM = Path('/etc/systemd/system')
UNITS = {
    'celestia-vpn-team.socket': f"""[Socket]
ListenStream={SOCKET}
SocketMode=0600
ExecStartPost=/usr/bin/chown -h +82 {SOCKET}
RemoveOnStop=yes
MaxConnections=16
Accept=yes
[Install]
WantedBy=sockets.target
""",
    'celestia-vpn-team@.service': f"""[Service]
StandardInput=socket
StandardOutput=socket
StandardError=null
RuntimeMaxSec=4
NoNewPrivileges=yes
ProtectHome=yes
ProtectSystem=strict
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX
CapabilityBoundingSet=
InaccessiblePaths=-/run/docker.sock -/run/containerd -/etc/wireguard -/etc/celestia-owner/secrets
ExecStart=/usr/bin/python3 -IB {SERVICE}/team_vpn_worker.py --serve
"""
}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def directory(path, uid=None):
    if uid is None:
        uid = worker.OWNER_UID
    st = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISDIR(st.st_mode)
          and st.st_uid == uid and not st.st_mode & 0o022, 'Review team VPN directory ' + path.name)


def write_once(path, data, mode):
    if os.path.lexists(path):
        check(path.lstat().st_size == len(data) and worker.read(path, len(data)) == data
              and stat.S_IMODE(path.stat().st_mode) == mode,
              'Review installed team VPN file ' + path.name)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def seed(blob):
    check(hashlib.sha256(blob).hexdigest() == worker.DIGEST, 'Incorrect team setup ZIP')
    for path in (ROOT/'storage', ROOT/'storage/work', worker.RUNTIME):
        path.mkdir(mode=0o700, exist_ok=True)
        directory(path)
    try:
        if worker.scripts() == blob:
            return
    except ValueError:
        pass
    publication = worker.RUNTIME/'cdn-publication'
    if os.path.lexists(publication) and (publication.is_symlink() or not publication.is_dir()
                                        or any(publication.iterdir())):
        # Do not mutate an operator's independently pinned catalog.
        publication = worker.RUNTIME/('cdn-team-vpn-' + worker.VERSION)
    if os.path.lexists(publication):
        directory(publication)
        check(not any(publication.iterdir()), 'Review existing team CDN publication')
    with tempfile.TemporaryDirectory(dir=worker.RUNTIME) as staging:
        folder = Path(staging)/'publication'
        folder.mkdir()
        (folder/'objects').mkdir()
        for path in (folder, folder/'objects'):
            path.chmod(0o755)
        write_once(folder/'objects'/worker.DIGEST, blob, 0o644)
        write_once(folder/'index.json', worker.index(len(blob)), 0o644)
        folder.rename(publication)
    check(worker.scripts() == blob, 'Check team CDN object and index')


def install(source, blob):
    directory(ROOT)
    with (ROOT/'.deployment.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install_locked(source, blob)


def install_locked(source, blob):
    directory(SECRETS, 82)
    site = json.loads(subprocess.check_output(['docker','inspect','cn-owner-novaverse']))[0]
    marker = json.loads((ROOT/'installed.json').read_bytes())
    check(site['Name'] == '/cn-owner-novaverse' and site['Image'] == marker['images']['novaverse']
          and site['State']['Running'] and not site['HostConfig']['Privileged']
          and any(m['Source'] == str(SECRETS) and m['Destination'] == '/run/secrets' and not m['RW']
                  for m in site['Mounts']), 'Check the NovaVerse image and secrets mount')
    if os.path.lexists(SOCKET):
        check(SOCKET.is_socket() and not SOCKET.is_symlink() and SOCKET.stat().st_uid == 82
              and stat.S_IMODE(SOCKET.stat().st_mode) == 0o600, 'Review team VPN socket')
    SERVICE.mkdir(mode=0o700, exist_ok=True)
    directory(SERVICE)
    directory(SYSTEM)
    seed(blob)
    path = SERVICE/'team_vpn_worker.py'
    if os.path.lexists(path) and hashlib.sha256(worker.read(path, 65536, True)).hexdigest() == '213bb8373b5b3bf49d49cf1c90591283b301c99d42b45f706b55c5c0c9abc970':
        write_once(SERVICE/'worker-2.0.7.bak', path.read_bytes(), 0o600)
        staged = SERVICE/'worker.new'
        write_once(staged, source, 0o600)
        os.replace(staged, path)
    else:
        write_once(path, source, 0o600)
    for name, body in UNITS.items():
        write_once(SYSTEM/name, body.encode(), 0o644)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', 'enable', '--now', 'celestia-vpn-team.socket'], check=True)
    # Exercise both reads as the actual website user. Never print data.
    probe = r'''
function queryTeam($command) {
    $s = stream_socket_client("unix:///run/secrets/team-vpn.sock", $errno, $error, 3);
    if (!$s) exit(1);
    stream_set_timeout($s, 4);
    fwrite($s, $command."\n");
    $data = stream_get_contents($s, 65537);
    fclose($s);
    return $data;
}
if (hash("sha256", queryTeam("scripts")) !== $argv[1]) exit(2);
$row = json_decode(queryTeam("profiles 00000000-0000-0000-0000-000000000000"), true);
if (!is_array($row) || !array_key_exists("profiles", $row) || ($argv[2] && !is_array($row["profiles"]))) exit(3);
'''
    subprocess.run(['docker','exec','--user','www-data','cn-owner-novaverse','php','-r',
                    probe,worker.DIGEST,str(int(worker.POLICY.exists() or worker.PEERS.exists()))],
                   check=True, timeout=15)
