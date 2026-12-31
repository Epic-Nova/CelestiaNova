#!/usr/bin/env python3
"""Mac operator for a single pinned, fresh Ubuntu 22.04 host. See README.md."""
import argparse
import contextlib
import tempfile
import time
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import ssl
import subprocess
import sys


ADMIN = "celestia-admin"
TUNNEL = "10.77.240.1"
SOURCE = "10.77.240.2"
SK_TYPES = ("sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")
REMOTE = Path(__file__).resolve().parents[1] / "server-bootstrap" / "ubuntu22.sh"
CONTROL = "sudo -n /usr/local/sbin/celestia-bootstrap"


class Invalid(Exception):
    """A safe, non-secret operator message."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def tool(name):
    found = shutil.which(name)
    require(found and os.path.isabs(found), f"Install {name} and use an absolute PATH.")
    return found


def canvas_tool():
    # Resolve only the executable packaged alongside this installer.
    root = Path(__file__).resolve().parents[7]
    for folder in ('bin', 'Binaries'):
        candidate = root/folder/'NovaOwnerCanvas'
        if candidate.is_file() and not candidate.is_symlink() and os.access(candidate, os.X_OK):
            return candidate
    raise Invalid('NovaOwnerCanvas is missing. Rebuild Celestia.')


def ssh_env():
    # Keep a controlling terminal for OpenSSH. Never inherit an agent, askpass
    # program, alternate SK provider or bootstrap password from the caller.
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C",
            "SSH_ASKPASS_REQUIRE": "never", "TERM": "xterm-256color"}


def fido_env():
    env = ssh_env()
    if os.environ.get('CELESTIA_OWNER_CANVAS') == '1':
        env.update(CELESTIA_UI_LANGUAGE=os.environ.get('CELESTIA_UI_LANGUAGE', 'en'),
                   SSH_ASKPASS=str(canvas_tool()), SSH_ASKPASS_REQUIRE='force', DISPLAY='celestia:0')
    return env


def read_file(path, *, private=False, limit=8192):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as file:
        st = os.fstat(file.fileno())
        require(stat.S_ISREG(st.st_mode) and not st.st_mode & 0o022 and
                st.st_uid in (0, os.getuid()), "Use a trusted regular file with safe permissions.")
        if private:
            require(st.st_uid == os.getuid() and st.st_nlink == 1 and not st.st_mode & 0o077,
                    "Use a private file owned only by your account (chmod 600).")
        data = file.read(limit + 1)
        require(0 < len(data) <= limit, "Unexpected file size.")
        return data


def write_new(path, data):
    # Never follow links, truncate a different tunnel or expose a partial file
    # to another account. The parent directory must already be private.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as file:
        try:
            os.fchmod(file.fileno(), 0o600)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise


def secure_directory(directory, *, new=False):
    directory.mkdir(mode=0o700, exist_ok=not new)
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "Choose a directory owned by you and accessible only to you (chmod 700).")


def decoded(text, message):
    try:
        raw = base64.b64decode(text, validate=True)
    except ValueError:
        raise Invalid(message) from None
    require(base64.b64encode(raw).decode() == text, message)
    return raw


def public_key(data, expected):
    message = "Expected a single OpenSSH public key of type " + " or ".join(expected) + "."
    lines = data.decode("utf-8").splitlines()
    require(len(lines) == 1, message)
    parts = lines[0].split()
    require(len(parts) >= 2 and parts[0] in expected, message)
    kind, blob = parts[:2]
    raw = decoded(blob, message)
    name = kind.encode()
    prefix = len(name).to_bytes(4, "big") + name
    require(raw.startswith(prefix), message)
    if kind == "ssh-ed25519":
        require(len(raw) == len(prefix) + 36 and raw[len(prefix):].startswith(b"\0\0\0 "), message)
    return kind + " " + blob  # discard comments, including device/user names


def check_identity(path):
    path = path.expanduser().absolute()
    require(not re.search(r'[\x00-\x1f\x7f%$"\\]', str(path)), "Unsafe identity pathname.")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
            info.st_nlink == 1 and not info.st_mode & 0o077,
            "Select your own private OpenSSH SK handle (chmod 600).")
    return path


def prepare_stream(stream, wizard):
    # Only the three fixed markers may reach Canvas. Keep the profile bytes private.
    from owner_language import tr
    labels = {
        b'nova:ssh\n': tr('Server authenticated', 'Server authentifiziert'),
        b'nova:packages\n': tr('Install Ubuntu packages', 'Ubuntu-Pakete installieren'),
        b'nova:vpn\n': tr('Configure WireGuard and firewall', 'WireGuard und Firewall einrichten'),
    }
    output = bytearray()
    with contextlib.ExitStack() as stack:
        update = None
        for line in stream:
            if line not in labels:
                output.extend(line)
                continue
            try:
                if line == b'nova:ssh\n' and update is None:
                    update = stack.enter_context(wizard.busy(labels[line], terminal=True,
                        subtitle='SSH   /   Ubuntu 22.04', percent=0))
                elif update:
                    update(labels[line], 'SSH   /   Ubuntu 22.04', 33 if line==b'nova:packages\n' else 66)
            except (OSError, subprocess.SubprocessError):
                update = None
    return bytes(output)


def capture(argv, *, data=None, timeout=120, failure="Command failed.", account=None):
    fido = Path(argv[0]).name == 'ssh-keygen' or 'PubkeyAuthentication=yes' in argv or 'IdentitiesOnly=yes' in argv
    env = fido_env() if fido and 'PasswordAuthentication=yes' not in argv else ssh_env()
    if account and os.environ.get('CELESTIA_OWNER_CANVAS') == '1':
        env = fido_env()
        env['CELESTIA_BOOTSTRAP_ACCOUNT'] = account
        # The SSH child needs a real stderr tty for the masked askpass dialog.
        # Drain stdout concurrently while SSH consumes the bootstrap script.
        from concurrent.futures import ThreadPoolExecutor
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        import owner_canvas
        wizard = owner_canvas.Wizard(canvas_tool(), Invalid)
        wizard.step(4, 'WireGuard')
        reader, writer = os.pipe()
        with os.fdopen(reader,'rb') as stream, ThreadPoolExecutor(max_workers=1) as pool:
            with os.fdopen(writer,'wb') as sink:
                result = pool.submit(prepare_stream,stream,wizard)
                proc = subprocess.run(argv, input=data, stdout=sink, env=env, timeout=timeout)
            require(proc.returncode==0, failure)
            return result.result()
    result = subprocess.run(argv, input=data, stdout=subprocess.PIPE, env=env, timeout=timeout)
    require(result.returncode == 0, failure)
    return result.stdout


PIV_TYPES = ('ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ssh-rsa')


def is_piv(identity):
    return bool(re.fullmatch(r'piv-9a-[0-9a-f]{64}\.pub', Path(identity).name))


class PivReadError(Invalid):
    def __init__(self, message, reason, exit_code):
        super().__init__(message)
        self.reason = reason
        self.exit_code = exit_code


def piv_read(cmd, failure, data=b''):
    result = subprocess.run(cmd, input=data, capture_output=True, timeout=20, env=ssh_env())
    if result.returncode:
        # Never pass free-form tool output to the terminal or diagnostics.
        for marker, reason, message in (
            (b'failed to connect to yubikey', 'reader', 'Cannot connect to PIV. Check USB CCID and close other smart card apps.'),
            (b'failed fetching certificate', 'slot', 'Cannot read the certificate in 9a. Check the Authentication slot in Yubico Authenticator.'),
            (b'failed parsing x509', 'x509', 'Slot 9a does not contain a readable X.509 certificate.'),
            (b'library not loaded', 'library', 'Missing dynamic library. Check your Homebrew installation.'),
        ):
            if marker in result.stderr.lower():
                raise PivReadError(message, reason, result.returncode)
        raise PivReadError(failure, 'tool', result.returncode)
    return result.stdout


def read_slot_9a():
    """Export the public certificate from exactly 9a. No token write operations."""
    command = [tool('yubico-piv-tool'), '-a', 'read-certificate', '-s', '9a']
    failure = 'Cannot read PIV 9a. Connect one YubiKey with an authentication certificate.'
    for delay in (0, 0.6, 1.4):
        if delay:
            time.sleep(delay)
        try:
            cert = piv_read(command, failure)
            break
        except PivReadError as error:
            if error.reason != 'reader':
                raise
            if delay == 1.4:
                if not shutil.which('ykman'):
                    raise
                cert = piv_read([tool('ykman'), 'piv', 'certificates', 'export', '9a', '-'],
                                'Both PIV readers failed. Reconnect one YubiKey and check ykman piv info.')
    require(cert.count(b'-----BEGIN CERTIFICATE-----') == 1, 'Expected one certificate in PIV 9a.')
    try:
        der = ssl.PEM_cert_to_DER_cert(cert.decode('ascii').strip())
    except ValueError:
        raise Invalid('Invalid PEM certificate in PIV 9a.') from None
    return cert, hashlib.sha256(der).digest().hex(':').upper()


def piv_certificate(slot=None, *, trace=lambda step: None):
    cert, fingerprint = slot if slot is not None else read_slot_9a()
    trace('certificate')
    x509 = [tool('openssl'), 'x509', '-noout']
    details = piv_read([*x509, '-dates', '-dateopt', 'iso_8601', '-ext', 'keyUsage'],
                       'Cannot inspect PIV certificate. Use OpenSSL 3.', cert).decode('ascii')
    attrs = dict(line.split('=', 1) for line in details.splitlines() if '=' in line)
    now = time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime())
    dates = [attrs.get(k, '') for k in ('notBefore', 'notAfter')]
    trace('dates')
    require(all(re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ', d) for d in dates)
            and dates[0] <= now < dates[1], 'PIV 9a certificate expired or not yet valid.')
    trace('usage')
    require('X509v3 Key Usage:' not in details or 'Digital Signature' in details,
            'PIV 9a certificate does not permit digital signatures.')
    trace('public-key')
    pem = piv_read([*x509, '-pubkey'], 'Cannot read PIV public key.', cert)
    keygen = tool('ssh-keygen')
    trace('ssh-convert')
    # A regular public file also works on systems where /dev/stdin cannot be reopened.
    with tempfile.TemporaryDirectory(prefix='nova-9a-') as tmp:
        source = Path(tmp)/'public.pem'
        write_new(source, pem)
        raw = piv_read([keygen, '-i', '-m', 'PKCS8', '-f', str(source)],
                       'Unsupported PIV key. Use P-256, P-384 or RSA 2048+.')
    trace('ssh-key')
    key = public_key(raw, PIV_TYPES)
    record = piv_read([keygen, '-lf', '-'], 'Invalid SSH public key.', raw).split()
    require(record and record[0].isdigit() and (not key.startswith('ssh-rsa ') or int(record[0]) >= 2048),
            'SSH requires RSA 2048 or stronger.')
    return key, fingerprint, dates[1]


def piv_path(folder, key):
    return folder / ('piv-9a-' + hashlib.sha256(key.encode()).hexdigest() + '.pub')


def remember_piv(folder, key):
    dest = piv_path(folder, key)
    data = (key + '\n').encode()
    if not os.path.lexists(dest):
        write_new(dest, data)
    require(read_file(dest, private=True) == data, 'PIV public key file changed.')
    return dest


def piv_provider():
    # The plan may not select executable PKCS#11 modules.
    for prefix in ('/opt/homebrew', '/usr/local'):
        path = Path(prefix)/'opt/yubico-piv-tool/lib/libykcs11.dylib'
        if path.is_file():
            provider = path.resolve(strict=True)
            require(provider.is_relative_to(Path(prefix)/'Cellar/yubico-piv-tool')
                    and provider.stat().st_uid in (0, os.getuid()) and not provider.stat().st_mode & 0o022,
                    'Untrusted YKCS11 installation.')
            return str(provider)
    raise Invalid('Install Homebrew yubico-piv-tool with libykcs11.')


def piv_login(add, provider, sock, trace):
    """Send one masked answer directly from Canvas to ssh-add over a private pipe."""
    env = ssh_env()
    env['SSH_AUTH_SOCK'] = str(sock)
    with contextlib.ExitStack() as stack:
        wizard = os.environ.get('CELESTIA_OWNER_CANVAS') == '1'
        source = None
        if wizard:
            trace('pin-dialog')
            prompt = stack.enter_context(subprocess.Popen(
                [str(canvas_tool()), '--piv-pin'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                env={**env, 'CELESTIA_UI_LANGUAGE': os.environ.get('CELESTIA_UI_LANGUAGE', 'en')}))
            rc = prompt.wait()
            if rc == 2:
                trace('pin-cancelled')
                raise Invalid('PIV login cancelled. No PIN was sent.')
            if rc == 13:
                trace('pin-length')
                raise Invalid('The PIV PIN must contain 6 to 8 bytes. No PIN was sent.')
            if rc:
                cause = {
                    1: 'The installed helper may be outdated. Run bash Celestia.command.',
                    10: 'Private PIN pipe unavailable.',
                    11: 'Cannot disable core dumps safely.',
                    12: 'No usable wizard terminal. Launch Celestia directly in Terminal without redirecting stderr.',
                    14: 'Cannot deliver the PIN to the private pipe.',
                    15: 'Canvas could not render the PIN screen.',
                }.get(rc, 'Check the installed NovaOwnerCanvas binary and its libraries.')
                raise PivReadError(f'PIV dialog exited ({rc}). {cause} No PIN sent.', 'dialog', rc)
            source = prompt.stdout
        # RP_ALLOW_STDIN reads the pipe when there is no controlling terminal
        # and askpass is disabled. The CLI keeps its terminal for native prompting.
        trace('login')
        result = subprocess.run([add, '-s', provider], env=env, stdin=source,
                                start_new_session=wizard, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE if wizard else None, timeout=90)
        if result.returncode:
            stderr = (result.stderr or b'').lower()
            reason = 'provider' if b'agent refused' in stderr else 'ssh-add'
            if b'could not open a connection' in stderr or b'error connecting to agent' in stderr:
                reason = 'socket'
            raise PivReadError('PIV login failed. Check the agent and card. Do not guess the PIN.',
                               reason, result.returncode)


PIV_TTL = 600
SESSION_ENV = 'CELESTIA_PIV_SESSION'


def session_directory(folder):
    digest = hashlib.sha256(os.fsencode(folder.resolve())).hexdigest()[:24]
    return Path('/tmp') / f'nova9a-{os.getuid()}-{digest}'


def active_session(folder):
    directory = session_directory(folder)
    if not os.path.lexists(directory):
        return None
    secure_directory(directory)
    for sock in directory.iterdir():
        if not re.fullmatch(r'[a-f0-9]{32}', sock.name):
            continue
        try:
            info = sock.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid()
                and 0 <= time.time()-info.st_mtime < PIV_TTL):
            return sock
    return None


def lock_session(sock):
    # The agent's command also observes removal and exits. Never kill a saved PID.
    sock.unlink(missing_ok=True)
    os.environ.pop(SESSION_ENV, None)


def session_binding(identity, fingerprint):
    return hashlib.sha256(os.fsencode(identity) + b'\0' + fingerprint.encode()).hexdigest()[:16]


# In command mode OpenSSH shuts the private agent down when this child exits.
# An independent deadline also applies if the wizard disconnects or crashes.
_SESSION_TIMER = """
import os, sys, time
path = sys.argv[1]
ttl = int(sys.argv[2])
end = time.monotonic() + ttl
wall_end = os.stat(path).st_mtime + ttl
while os.path.exists(path) and time.monotonic() < end and time.time() < wall_end:
    time.sleep(0.2)
# ssh-agent may notice command exit only at its next parent check.
try:
    os.unlink(path)
except FileNotFoundError:
    pass
"""


def start_session(identity, fingerprint, provider, trace):
    directory = session_directory(identity.parent)
    secure_directory(directory)
    existing = active_session(identity.parent)
    require(existing is None, 'Lock the current YubiKey session first.')
    sock = directory / (session_binding(identity, fingerprint) + secrets.token_hex(8))
    command = [tool('ssh-agent'), '-a', str(sock), '-P', provider, '-t', str(PIV_TTL),
               sys.executable, '-I', '-c', _SESSION_TIMER, str(sock), str(PIV_TTL)]
    timer = subprocess.Popen(command, env=ssh_env(), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if sock.is_socket() or timer.poll() is not None:
                break
            time.sleep(.02)
        require(sock.is_socket() and timer.poll() is None, 'Cannot start private PIV session.')
        piv_login(tool('ssh-add'), provider, sock, trace)
        verify_piv(sock, identity, trace)
    except BaseException:
        lock_session(sock)
        if timer.poll() is None:
            timer.terminate()
        timer.wait(timeout=3)
        raise
    # Keep the child handle while this launcher is alive. The timer survives retries.
    import threading
    threading.Thread(target=timer.wait, daemon=True).start()
    os.environ[SESSION_ENV] = sock.name
    return sock


def verify_piv(sock, pub, trace):
    trace('signature')
    result = subprocess.run([tool('ssh-add'), '-T', str(pub)],
                            env={**ssh_env(), 'SSH_AUTH_SOCK': str(sock)},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    require(result.returncode == 0, 'Could not verify a signature with the PIV 9a public key.')


@contextlib.contextmanager
def piv_agent(identity, *, test=False, approved=None, trace=lambda step: None, remember=False):
    trace('reread')
    key, fingerprint, _ = piv_certificate()
    require(approved is None or approved == fingerprint, 'PIV 9a certificate changed after review.')
    require(piv_path(identity.parent, key) == identity and
            read_file(identity, private=True) == (key+'\n').encode(),
            'Slot 9a does not match the selected SSH key. Check your YubiKey.')
    trace('provider')
    provider = piv_provider()
    trace('agent')
    if remember:
        sock = start_session(identity, fingerprint, provider, trace)
        yield key, sock, identity
        return
    session = os.environ.get(SESSION_ENV)
    if session and os.environ.get('CELESTIA_OWNER_CANVAS') == '1':
        sock = active_session(identity.parent)
        if sock is not None and sock.name == session:
            require(session.startswith(session_binding(identity, fingerprint)),
                    'YubiKey changed. Lock the saved session and select your card again.')
            if test:
                verify_piv(sock, identity, trace)
            yield key, sock, identity
            return
        require(approved is None, 'Session expired. Select PIV 9a again.')
    # Short socket name on macOS. Never add keys to the desktop agent.
    with tempfile.TemporaryDirectory(prefix='nova-piv-', dir='/tmp') as tmp:
        sock = Path(tmp)/'agent'
        pub = Path(tmp)/'owner.pub'
        write_new(pub, (key+'\n').encode())
        env = ssh_env()
        cmd = [tool('ssh-agent'), '-D', '-a', str(sock), '-P', provider]
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=env) as agent:
            try:
                for _ in range(100):
                    if sock.is_socket() or agent.poll() is not None:
                        break
                    time.sleep(.02)
                require(sock.is_socket() and agent.poll() is None, 'Cannot start private PIV agent.')
                add = tool('ssh-add')
                piv_login(add, provider, sock, trace)
                if test:
                    verify_piv(sock, pub, trace)
                yield key, sock, pub
            finally:
                agent.terminate()
                try:
                    agent.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    agent.kill()


@contextlib.contextmanager
def owner_connection(identity, host_key):
    if not is_piv(identity):
        yield owner_ssh(identity, host_key)
        return
    base = ssh_base(pin(host_key))
    with piv_agent(check_identity(identity)) as (key, sock, pub):
        base[base.index('IdentityAgent=none')] = 'IdentityAgent=' + str(sock)
        kind = key.split()[0]
        algorithms = 'rsa-sha2-512,rsa-sha2-256' if kind == 'ssh-rsa' else kind
        yield [*base, '-i', str(pub), '-o', 'PubkeyAcceptedAlgorithms=' + algorithms,
               '-o', 'PreferredAuthentications=publickey', '-o', 'PubkeyAuthentication=yes',
               '-o', 'PasswordAuthentication=no', '-b', SOURCE, '-l', ADMIN, '--', TUNNEL]


def admin_key(identity):
    if is_piv(identity):
        with piv_agent(check_identity(identity), test=True) as (key, _, _):
            return key
    # OpenSSH owns all interaction with the security key. Only the public key
    # and a one-time self-test signature reach this process.
    handle = str(check_identity(identity))
    keygen = tool("ssh-keygen")
    pub = public_key(capture([keygen, "-y", "-f", handle], failure="Cannot read the SK handle."), SK_TYPES)
    capture([keygen, "-Y", "sign", "-n", "celestia-bootstrap", "-f", handle],
            data=secrets.token_bytes(32), failure="FIDO sign test failed. Check your YubiKey and OpenSSH.")
    return pub


def import_resident(directory):
    secure_directory(directory, new=True)
    result = subprocess.run([tool("ssh-keygen"), "-K"], cwd=directory, env=fido_env(), check=False)
    require(result.returncode == 0, "FIDO import failed. Check the directory before trying again.")
    print("Select the handle for the intended public key. Keep all handles in this private directory.")


def ssh_base(host_key):
    # KnownHostsCommand is an argv run locally by OpenSSH. Its only variable
    # bytes are a validated public Ed25519 key. Pin the same host on both IPs.
    options = [
        "HostKeyAlias=celestia-bootstrap", "HostKeyAlgorithms=ssh-ed25519",
        "KnownHostsCommand=/bin/echo celestia-bootstrap " + host_key,
        "UserKnownHostsFile=none", "GlobalKnownHostsFile=none", "StrictHostKeyChecking=yes",
        "VerifyHostKeyDNS=no", "CheckHostIP=no", "UpdateHostKeys=no", "CanonicalizeHostname=no",
        "ForwardAgent=no", "ForwardX11=no", "ClearAllForwardings=yes", "PermitLocalCommand=no",
        "ProxyCommand=none", "ProxyJump=none", "ControlMaster=no", "ControlPath=none", "ControlPersist=no",
        "IdentityAgent=none", "IdentitiesOnly=yes", "AddKeysToAgent=no", "PKCS11Provider=none",
        "GSSAPIAuthentication=no", "HostbasedAuthentication=no", "KbdInteractiveAuthentication=no",
        "ConnectTimeout=12", "ServerAliveInterval=10", "ServerAliveCountMax=3",
    ]
    return [tool("ssh"), "-F", "none", "-4", "-T", "-p", "22",
            *(arg for option in options for arg in ("-o", option))]


def pin(host_key):
    return public_key(read_file(host_key.expanduser()), ("ssh-ed25519",))


def owner_ssh(identity: Path, host_key: Path) -> list[str]:
    """Append a fixed remote command. Run with ssh_env() and a controlling TTY."""
    # Do not set BatchMode=yes. A FIDO PIN prompt needs the local terminal.
    return [*ssh_base(pin(host_key)), "-i", str(check_identity(identity)),
            "-o", "PubkeyAcceptedAlgorithms=" + ",".join(SK_TYPES),
            "-o", "PreferredAuthentications=publickey", "-o", "PubkeyAuthentication=yes",
            "-o", "PasswordAuthentication=no", "-b", SOURCE, "-l", ADMIN, "--", TUNNEL]


def wg_key(value):
    error = "Unexpected WireGuard key."
    raw = decoded(value, error)
    require(len(raw) == 32 and any(raw), error)
    return value


def profile(data, private, peer, endpoint):
    # Allow exactly one peer, one host route and no hooks, DNS or extra keys.
    template = (f"[Interface]\nPrivateKey = __CELESTIA_PRIVATE_KEY__\nAddress = {SOURCE}/32\n\n"
                f"[Peer]\nPublicKey = {{}}\nEndpoint = {endpoint}\n"
                f"AllowedIPs = {TUNNEL}/32\nPersistentKeepalive = 25\n")
    found = re.search(rb"^PublicKey = ([A-Za-z0-9+/]{43}=)$", data, re.MULTILINE)
    error = "Unexpected WireGuard response. No profile installed."
    require(found is not None, error)
    server = wg_key(found[1].decode())
    require(server != peer and data == template.format(server).encode(), error)
    return data.replace(b"__CELESTIA_PRIVATE_KEY__", wg_key(private).encode())


def endpoint(host, public_ip, port):
    require("." in host and len(host) <= 253 and 1024 <= port <= 65535 and
            all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", l) for l in host.split(".")),
            "Specify a lowercase DNS name or IPv4 address and a UDP port from 1024 to 65535.")
    if re.fullmatch(r"[0-9.]+", host):
        require(not public_ip or host == public_ip, "Use the server's own IPv4 address for SSH and WireGuard.")
        public_ip = host
    require(public_ip, "Provide --public-ip for a DNS endpoint.")
    ip = ipaddress.IPv4Address(public_ip)
    require(ip.is_global and not ip.is_multicast and not ip.is_reserved, "Use the server's global IPv4 address.")
    return str(ip)


def fingerprint(key):
    digest = hashlib.sha256(base64.b64decode(key.split()[1], validate=True)).digest()
    return 'SHA256:' + base64.b64encode(digest).decode().rstrip('=')


def discover_host_key(address):
    """Unauthenticated candidate only. Caller must verify via the provider console."""
    ip = endpoint(address, None, 51820)
    try:
        result = subprocess.run([tool('ssh-keyscan'), '-4', '-T', '8', '-t', 'ed25519', ip],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=12, env=ssh_env())
    except subprocess.TimeoutExpired:
        raise Invalid('SSH host key lookup timed out. Check TCP 22.') from None
    lines = [line.split() for line in result.stdout.splitlines() if line.strip() and not line.startswith(b'#')]
    require(result.returncode == 0 and len(lines) == 1 and len(lines[0]) == 3
            and lines[0][0] == ip.encode(), 'Expected one Ed25519 host key. Check the IP and TCP 22.')
    return public_key(b' '.join(lines[0][1:]), ('ssh-ed25519',))


def pending_key(path, binding):
    # A connection loss after prepare must not generate a different peer on retry.
    if path.exists():
        state = json.loads(read_file(path, private=True))
        require(isinstance(state, dict) and state.get("binding") == binding and isinstance(state.get("key"), str),
                "Pending preparation has different settings. Use its original arguments.")
        return wg_key(state["key"])
    secret = wg_key(capture([tool("wg"), "genkey"], failure="WireGuard key generation failed.").decode().strip())
    write_new(path, json.dumps({"binding": binding, "key": secret}).encode())
    return secret


def prepare(args):
    ip = endpoint(args.host, args.public_ip, args.wg_port)
    require(re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", args.bootstrap_user) and args.bootstrap_user != ADMIN,
            "Specify root or an existing bootstrap user with passwordless sudo.")
    output = args.output.expanduser().absolute()
    require(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,14}\.conf", output.name),
            "Use a short WireGuard name, e.g. celestia.conf.")
    secure_directory(output.parent)
    require(not os.path.lexists(output), "Refusing to overwrite an existing profile.")
    pending = output.with_name("." + output.name + ".pending")
    script = read_file(REMOTE, limit=256 * 1024)
    host_key = pin(args.host_key)
    expected = getattr(args, 'expected_fingerprint', None)
    if expected is not None:
        require(fingerprint(host_key) == expected, 'Server key changed after confirmation. Stopping.')
    fields = {"CELESTIA_ADMIN_KEY": admin_key(args.identity), "CELESTIA_PUBLIC_HOST": args.host,
              "CELESTIA_WG_PORT": str(args.wg_port), "CELESTIA_OWNER": ADMIN, "CELESTIA_PUBLIC_IP": ip}
    if is_piv(args.identity):
        fields['CELESTIA_SSH_MODE'] = 'piv9a'
    binding = hashlib.sha256(json.dumps([host_key, args.bootstrap_user, fields], sort_keys=True).encode()).hexdigest()
    private = pending_key(pending, binding)
    peer = wg_key(capture([tool("wg"), "pubkey"], data=(private + "\n").encode(),
                          failure="Could not derive the WireGuard public key.").decode().strip())
    fields["CELESTIA_PEER_KEY"] = peer
    if os.environ.get('CELESTIA_OWNER_CANVAS')=='1':
        fields["CELESTIA_SETUP_PROGRESS"] = "1"
    exports = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in fields.items())
    elevate = "" if args.bootstrap_user == "root" else "sudo -n "
    command = [*ssh_base(host_key), "-o", "PasswordAuthentication=yes", "-o", "IdentityFile=none",
               "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password",
               "-o", "NumberOfPasswordPrompts=1", "-l", args.bootstrap_user, "--", args.host,
               elevate + "/bin/bash -s -- prepare"]
    data = capture(command, data=exports.encode() + script, timeout=900,
                   account=args.bootstrap_user + "@" + args.host,
                   failure="Prepare failed. Check SSH and the server console. Retry with identical arguments.")
    write_new(output, profile(data, private, peer, f"{args.host}:{args.wg_port}"))
    pending.unlink()
    if os.environ.get('CELESTIA_OWNER_CANVAS')=='1':
        return
    print("Profile saved (0600). Import the .conf into WireGuard on this Mac and activate it. "
          "Keep the provider console open, then run commit.")


def commit(identity, host_key):
    with owner_connection(identity, host_key) as ssh:
        commit_session(ssh)


def commit_session(ssh):
    # A successful SSH login from the assigned address is required before the
    # server stages lockdown. An independent second connection confirms it.
    reply = capture([*ssh, CONTROL + " commit"], data=b"", timeout=100,
                    failure="VPN login or commit failed. Check the console and rollback status.")
    if reply == b"locked\n":
        print("Already locked. Verified owner login over WireGuard.")
        return
    require(reply == b"pending\n", "No pending lockdown acknowledgement. Check the console.")
    print("Confirm the new SSH session with your YubiKey now. Rollback is armed.", flush=True)
    reply = capture([*ssh, CONTROL + " confirm"], data=b"", timeout=100,
                    failure="Confirmation failed. Check the rollback at the provider console.")
    require(reply == b"locked\n", "No final lockdown acknowledgement. Verify status at the provider console.")
    print(f"Locked. Owner SSH via WireGuard at {ADMIN}@{TUNNEL}:22.")


class OperatorParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default echoes unknown values, including an accidentally
        # supplied password. Keep invalid input out of terminal logs.
        self.exit(2, "Invalid options. Use --help. Enter passwords only at the OpenSSH prompt.\n")


def main(argv=None):
    parser = OperatorParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    import_cmd = commands.add_parser("identity", help="Import resident SK handles in a new private directory.")
    import_cmd.add_argument("--directory", type=Path, required=True)
    for action in ("prepare", "commit", "ssh"):
        cmd = commands.add_parser(action, allow_abbrev=False)
        cmd.add_argument("--identity", type=Path, required=True, help="Local FIDO SK handle or wizard-approved PIV 9a public identity.")
        cmd.add_argument("--host-key", type=Path, required=True, help="Independent ssh_host_ed25519_key.pub pin.")
        if action == "prepare":
            cmd.add_argument("--host", required=True)
            cmd.add_argument("--public-ip")
            cmd.add_argument("--expected-fingerprint")
            cmd.add_argument("--bootstrap-user", default="root", help="Existing SSH user. Non-root requires sudo -n.")
            cmd.add_argument("--wg-port", type=int, default=51820)
            cmd.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    # The wizard inherits a real terminal on stderr even in a detached session.
    if os.environ.get('CELESTIA_OWNER_CANVAS') == '1':
        require(os.isatty(2), 'Run Celestia in Terminal.')
    else:
        with open("/dev/tty", "rb") as terminal:
            require(terminal.isatty(), "Run in an interactive terminal.")
    if args.action == "identity":
        import_resident(args.directory.expanduser())
    elif args.action == "prepare":
        prepare(args)
    elif args.action == "commit":
        commit(args.identity, args.host_key)
    else:
        with owner_connection(args.identity, args.host_key) as ssh:
            ssh[ssh.index("-T")] = "-t"
            return subprocess.run(ssh, env=ssh_env()).returncode
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except Invalid as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        print("Operation interrupted or invalid file. Check the terminal, permissions and server console.",
              file=sys.stderr)
    sys.exit(1)
