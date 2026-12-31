#!/usr/bin/env python3
"""Mac operator for a single pinned, fresh Ubuntu 22.04 host. See README.md."""
import argparse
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


def capture(argv, *, data=None, timeout=120, failure="Command failed."):
    fido = Path(argv[0]).name == 'ssh-keygen' or 'PubkeyAuthentication=yes' in argv or 'IdentitiesOnly=yes' in argv
    env = fido_env() if fido and 'PasswordAuthentication=yes' not in argv else ssh_env()
    result = subprocess.run(argv, input=data, stdout=subprocess.PIPE, env=env, timeout=timeout)
    require(result.returncode == 0, failure)
    return result.stdout


def admin_key(identity):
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
    fields = {"CELESTIA_ADMIN_KEY": admin_key(args.identity), "CELESTIA_PUBLIC_HOST": args.host,
              "CELESTIA_WG_PORT": str(args.wg_port), "CELESTIA_OWNER": ADMIN, "CELESTIA_PUBLIC_IP": ip}
    binding = hashlib.sha256(json.dumps([host_key, args.bootstrap_user, fields], sort_keys=True).encode()).hexdigest()
    private = pending_key(pending, binding)
    peer = wg_key(capture([tool("wg"), "pubkey"], data=(private + "\n").encode(),
                          failure="Could not derive the WireGuard public key.").decode().strip())
    fields["CELESTIA_PEER_KEY"] = peer
    exports = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in fields.items())
    elevate = "" if args.bootstrap_user == "root" else "sudo -n "
    command = [*ssh_base(host_key), "-o", "PasswordAuthentication=yes", "-o", "IdentityFile=none",
               "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password",
               "-o", "NumberOfPasswordPrompts=1", "-l", args.bootstrap_user, "--", args.host,
               elevate + "/bin/bash -s -- prepare"]
    data = capture(command, data=exports.encode() + script, timeout=900,
                   failure="Prepare failed. Check SSH and the server console. Retry with identical arguments.")
    write_new(output, profile(data, private, peer, f"{args.host}:{args.wg_port}"))
    pending.unlink()
    print("Profile saved (0600). Import the .conf into WireGuard on this Mac and activate it. "
          "Keep the provider console open, then run commit.")


def commit(identity, host_key):
    ssh = owner_ssh(identity, host_key)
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
        cmd.add_argument("--identity", type=Path, required=True, help="Local FIDO SK handle.")
        cmd.add_argument("--host-key", type=Path, required=True, help="Independent ssh_host_ed25519_key.pub pin.")
        if action == "prepare":
            cmd.add_argument("--host", required=True)
            cmd.add_argument("--public-ip")
            cmd.add_argument("--bootstrap-user", default="root", help="Existing SSH user. Non-root requires sudo -n.")
            cmd.add_argument("--wg-port", type=int, default=51820)
            cmd.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    # SSH must prompt directly on the terminal, never from script stdin.
    with open("/dev/tty", "rb") as terminal:
        require(terminal.isatty(), "Run in an interactive terminal.")
    if args.action == "identity":
        import_resident(args.directory.expanduser())
    elif args.action == "prepare":
        prepare(args)
    elif args.action == "commit":
        commit(args.identity, args.host_key)
    else:
        ssh = owner_ssh(args.identity, args.host_key)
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
