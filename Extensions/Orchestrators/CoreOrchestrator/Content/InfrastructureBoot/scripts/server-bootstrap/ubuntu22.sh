#!/bin/bash
# Receive only public bootstrap inputs via SSH stdin. The Mac retains its private key.
set -euo pipefail
set +x
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
die() { printf '%s\n' "$1" >&2; exit 1; }
[[ $# == 1 && $1 == prepare && $EUID == 0 ]] || die 'Run prepare as root on the new server.'
grep -qx 'ID=ubuntu' /etc/os-release && grep -qx 'VERSION_ID="22.04"' /etc/os-release ||
    die 'This installer requires Ubuntu 22.04 LTS.'
[[ -d /run/systemd/system && -n ${CELESTIA_ADMIN_KEY:-} && -n ${CELESTIA_PEER_KEY:-} &&
   -n ${CELESTIA_PUBLIC_IP:-} && -n ${CELESTIA_PUBLIC_HOST:-} ]] || die 'Missing public inputs or systemd.'
progress() { if [[ ${CELESTIA_SETUP_PROGRESS:-} == 1 ]]; then printf 'nova:%s\n' "$1"; fi; }
progress ssh
for service in firewalld ssh.socket; do
    if systemctl is-active --quiet "$service"; then
        die 'An incompatible firewall or SSH socket is active. Use a fresh VM.'
    fi
done
if [[ -f /etc/ufw/ufw.conf ]] && grep -Eiq '^ENABLED=yes' /etc/ufw/ufw.conf; then
    die 'UFW is enabled. Reconcile firewall policies from the provider console first.'
fi
if command -v iptables >/dev/null && ! iptables -V | grep -q nf_tables; then
    die 'The host must use iptables-nft.'
fi
(
    cd /
    exec 9>/run/celestia-bootstrap-install.lock
    flock -n 9 || die 'Another setup is running.'
    export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
    missing=()
    for package in python3 sudo wireguard-tools nftables iproute2 openssh-client; do
        if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true) != 'install ok installed' ]]; then
            missing+=("$package")
        fi
    done
    if (("${#missing[@]}")); then
        progress packages
        apt-get -q update </dev/null >/dev/null
        apt-get -qy --no-install-recommends install "${missing[@]}" </dev/null >/dev/null
    fi
    progress vpn
    stage="$(mktemp /run/celestia-setup.XXXXXXXXXX)"
    trap 'rm -f -- "$stage"' EXIT
    cat > "$stage" <<'PYTHON'
#!/usr/bin/python3 -I
"""Owner enrollment and read-only verification of the confirmed control plane."""
import base64
import fcntl
import grp
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
import time

BASE = Path("/var/lib/celestia-bootstrap")
STATE = BASE / "state.json"
HELPER = Path("/usr/local/sbin/celestia-bootstrap")
SSH = Path("/etc/ssh/sshd_config")
KEY = Path("/etc/ssh/celestia-owner.pub")
SUDO = Path("/etc/sudoers.d/99-celestia")
SYSTEM = Path("/etc/systemd/system")
HOMES = Path("/home")
WG = "wg-celestia"
CONF = Path("/etc/wireguard") / f"{WG}.conf"
SERVER, CLIENT = "10.77.240.1", "10.77.240.2"
TABLE = "celestia_bootstrap"
RULES = BASE / "firewall.nft"
FIREWALL = "celestia-bootstrap-firewall.service"
RECOVER = "celestia-bootstrap-recover.service"
TIMER = "celestia-bootstrap-rollback.timer"
TUNNEL = f"wg-quick@{WG}.service"
PORTS = (25, 53, 80, 110, 143, 443, 465, 587, 993, 995, 4190)
TIMEOUT = 120
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


class Refused(Exception):
    pass


def check(ok, reason="Invalid or incompatible host configuration"):
    if not ok:
        raise Refused(reason)


def run(*cmd, data="", timeout=20):
    proc = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=timeout, env=ENV)
    check(proc.returncode == 0, f"{Path(cmd[0]).name} failed. Check the VM console.")
    return proc.stdout.strip()


def put(path, text, mode=0o600, gid=0):
    # All callers use preselected paths in root-owned directories.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        try:
            os.fchmod(out.fileno(), mode)
            os.fchown(out.fileno(), 0, gid)
            out.write(text)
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


def inputs(env):
    owner = env.get("CELESTIA_OWNER", "celestia-admin")
    check(re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", owner) and owner != "root")
    address = ipaddress.IPv4Address(env["CELESTIA_PUBLIC_IP"])
    check(address.is_global and not address.is_multicast and not address.is_reserved)
    host = env["CELESTIA_PUBLIC_HOST"]
    check(host == str(address) or (1 < len(host) <= 253 and "." in host and re.search("[a-zA-Z]", host)
          and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                  for part in host.split("."))))
    port = env.get("CELESTIA_WG_PORT", "51820")
    check(re.fullmatch("[0-9]{4,5}", port) and 1024 <= int(port) <= 65535)
    peer = env["CELESTIA_PEER_KEY"]
    decoded = base64.b64decode(peer, validate=True)
    check(len(decoded) == 32 and any(decoded) and base64.b64encode(decoded).decode() == peer)
    mode = env.get("CELESTIA_SSH_MODE", "fido2")
    check(mode in ("fido2", "piv9a"), "Unsupported owner authentication mode")
    allowed = (("sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com")
               if mode == "fido2" else ("ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ssh-rsa"))
    fields = env["CELESTIA_ADMIN_KEY"].split()
    check(len(env["CELESTIA_ADMIN_KEY"].splitlines()) == 1 and len(fields) >= 2
          and fields[0] in allowed
          and re.fullmatch(r"[a-zA-Z0-9+/]{20,1024}={0,2}", fields[1]), "Key does not match the owner authentication mode")
    key = " ".join(fields[:2])
    fingerprint = run("ssh-keygen", "-lf", "-", data=key+"\n")
    if fields[0] == "ssh-rsa":
        check(int(fingerprint.split()[0]) >= 2048, "RSA key too short")
    return dict(owner=owner, address=str(address), host=host, port=int(port), peer=peer, key=key)


def profile(cfg, public):
    return f"""[Interface]
PrivateKey = __CELESTIA_PRIVATE_KEY__
Address = {CLIENT}/32

[Peer]
PublicKey = {public}
Endpoint = {cfg['host']}:{cfg['port']}
AllowedIPs = {SERVER}/32
PersistentKeepalive = 25
"""


def firewall(cfg, locked):
    """Cover host, forwarded ports and pre-DNAT tunnel traffic for both IP families."""
    ip = cfg["address"]
    wan = cfg["wan"]
    ports = ", ".join(map(str, PORTS if locked else (22, *PORTS)))
    public = f'iifname "{wan}" ip daddr {ip}'
    bridges = ["br-cn-app", "br-cn-data", "br-cn-portal"]
    forward = [f'iifname "{br}" oifname "{br}" accept' for br in bridges]
    if locked and cfg.get("storage_vpn") is True:
        check(cfg["port"] != 51822)
        # Storage peers terminate in a separate namespace. Only the encrypted
        # transport crosses the WAN bridge, never a service TCP listener.
        forward.append(f'iifname "{wan}" oifname "br-cn-storagewg" ct status dnat '
                       f'ct original ip daddr {ip} ip daddr 172.30.247.18 '
                       'udp dport 51822 ct original proto-dst 51822 accept')
        for sources, destination, ports_allowed in (
                ("{ 172.30.247.2, 172.30.247.5 }", 3, "8091"),
                ("172.30.247.5", 2, "8075"),
                ("{ 172.30.247.2, 172.30.247.3 }", 4, "{ 8080, 8443 }"),
                ("172.30.247.5", 4, "8443")):
            forward.append(f'iifname "br-cn-storage" oifname "br-cn-storage" ip saddr {sources} '
                           f'ip daddr 172.30.247.{destination} tcp dport {ports_allowed} accept')
        forward.extend(['iifname "br-cn-storage" drop', 'iifname "br-cn-storagewg" drop',
                        'oifname "br-cn-storage" drop', 'oifname "br-cn-storagewg" drop'])
    for bridge in ("br-*", "docker0"):
        forward.append(f'iifname "{bridge}" oifname "{wan}" meta nfproto ipv4 accept')
        match = f'iifname "{wan}" oifname "{bridge}" ct status dnat ct original ip daddr {ip}'
        for proto, allowed in (("tcp", PORTS), ("udp", (53,))):
            for port in allowed:
                forward.append(f'{match} {proto} dport {port} ct original proto-dst {port} accept')
    routes = "\n        ".join(forward)
    # The optional dashboard tunnel has its own server key and peer table.
    # No extra rule on initial enrollment or for the owner SSH interface.
    guard = isolation = listener = ""
    website = ""
    if locked and cfg.get("novaverse_login") is True:
        website = ('iifname "br-cn-app" ip saddr 172.30.241.22 ip daddr 172.30.241.1 tcp dport 443 accept\n'
                   '        ')
    if locked and cfg.get("dashboard_vpn") is True:
        check(cfg["port"] != 51821)
        guard = ('iifname "wg-cn-vpn" ip saddr 10.77.241.0/24 ip daddr 10.77.240.1 tcp dport 443 accept\n'
                 '        iifname "wg-cn-vpn" drop\n        ip saddr 10.77.241.0/24 drop\n        ')
        if cfg.get("dashboard_dns") is True:
            guard = ''.join(f'iifname "wg-cn-vpn" ip saddr 10.77.241.0/24 ip daddr 10.77.240.1 {proto} dport 53 accept\n        '
                            for proto in ('tcp','udp')) + guard
        isolation = 'iifname "wg-cn-vpn" drop\n        oifname "wg-cn-vpn" drop\n        '
        listener = f'{public} udp dport 51821 accept\n        '
    return f"""table inet {TABLE}
delete table inet {TABLE}
table inet {TABLE} {{
    chain before_nat {{
        type filter hook prerouting priority raw; policy accept;
        iifname "lo" accept
        {guard}iifname "{WG}" ip saddr {CLIENT} ip daddr {SERVER} tcp dport {{ 22, 443 }} accept
        iifname "{WG}" drop
        ip daddr {SERVER} drop
        ip saddr {CLIENT} drop
    }}
    chain input {{
        type filter hook input priority -10; policy drop;
        iifname "lo" accept
        ct state invalid drop
        {guard}iifname "{WG}" ip saddr {CLIENT} ip daddr {SERVER} tcp dport {{ 22, 443 }} accept
        iifname "{WG}" drop
        ip daddr {SERVER} drop
        {public} tcp dport {{ {ports} }} accept
        tcp dport 22 drop
        ct direction reply ct state established,related accept
        {listener}{public} udp dport {{ 53, {cfg['port']} }} accept
        iifname "br-cn-app" ip saddr {{ 172.30.241.13, 172.30.241.14 }} ip daddr 172.30.241.1 tcp dport 443 accept
        {website}iifname "br-cn-portal" ip saddr 172.30.242.10 ip daddr {ip} tcp dport 443 accept
        iifname "br-cn-data" ip saddr 172.30.240.0/24 ip daddr 172.30.240.1 tcp dport {{ 3306, 5432 }} accept
        iifname "{wan}" udp sport 67 udp dport 68 accept
        ip protocol icmp icmp type {{ destination-unreachable, time-exceeded, parameter-problem, echo-request }} accept
        meta l4proto ipv6-icmp icmpv6 type {{ destination-unreachable, packet-too-big, time-exceeded, parameter-problem, nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert }} accept
    }}
    chain forward {{
        type filter hook forward priority -10; policy drop;
        {isolation}iifname "{WG}" drop
        oifname "{WG}" drop
        ip daddr {SERVER} drop
        ct state invalid drop
        ct direction reply ct state established,related accept
        {routes}
    }}
}}
"""


def owner_key(cfg):
    verify = "verify-required," if cfg["key"].startswith("sk-") else ""
    return f'restrict,pty,{verify}from="{CLIENT}" {cfg["key"]}\n'


def ssh_policy(cfg):
    kind = cfg["key"].split()[0]
    algorithms = "rsa-sha2-512,rsa-sha2-256" if kind == "ssh-rsa" else kind
    verify = "PubkeyAuthOptions verify-required" if kind.startswith("sk-") else ""
    return f"""# Managed by Celestia Nova. No inherited cloud-image login exceptions.
AddressFamily inet
Port 22
ListenAddress {SERVER}
UsePAM yes
StrictModes yes
PermitRootLogin no
AllowUsers {cfg['owner']}@{CLIENT}
PubkeyAuthentication yes
AuthenticationMethods publickey
PubkeyAcceptedAlgorithms {algorithms}
{verify}
AuthorizedKeysFile {KEY}
PasswordAuthentication no
PermitEmptyPasswords no
KbdInteractiveAuthentication no
HostbasedAuthentication no
DisableForwarding yes
PermitUserEnvironment no
PermitUserRC no
LoginGraceTime 45
MaxAuthTries 3
Subsystem sftp internal-sftp
"""


def sudo(cfg, full=False):
    commands = "ALL" if full else f"{HELPER} commit, {HELPER} confirm"
    text = f"{cfg['owner']} ALL=(root) NOPASSWD: {commands}\n"
    run("visudo", "-cf", "-", data=text)
    put(SUDO, text, 0o440)


def save(cfg, phase, **values):
    put(STATE, json.dumps(dict(config=cfg, phase=phase, **values))+"\n")


def unit(name, text):
    filename = SYSTEM / name
    filename.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    put(filename, text, 0o644)


def install_units():
    unit(RECOVER, f"""[Unit]
Description=Restore unconfirmed Celestia SSH changes before network startup
DefaultDependencies=no
After=local-fs.target
Before={FIREWALL} ssh.service
[Service]
Type=oneshot
ExecStart={HELPER} recover
""")
    unit(FIREWALL, f"""[Unit]
Description=Celestia private control plane
DefaultDependencies=no
Requires={RECOVER}
After={RECOVER} systemd-modules-load.service nftables.service
Before=network-pre.target
Wants=network-pre.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f {RULES}
[Install]
WantedBy=sysinit.target
""")
    unit("ssh.service.d/90-celestia.conf", f"""[Unit]
Wants={TUNNEL}
After={TUNNEL} {FIREWALL}
""")
    unit(TIMER.replace(".timer", ".service"), f"""[Unit]
Description=Roll back an unconfirmed Celestia SSH lockdown
[Service]
Type=oneshot
ExecStart={HELPER} rollback
Restart=on-failure
RestartSec=10
""")
    unit(TIMER, f"""[Unit]
Description=Celestia independent SSH verification window
[Timer]
OnActiveSec={TIMEOUT}s
AccuracySec=1s
""")
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", FIREWALL, TUNNEL)


def prepare(cfg):
    interfaces = json.loads(run("ip", "-j", "-4", "address", "show"))
    names = [obj["ifname"] for obj in interfaces
             if any(addr["local"] == cfg["address"] for addr in obj["addr_info"])]
    check(len(names) == 1 and re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", names[0]),
          "The public IPv4 must be assigned directly to one network interface")
    cfg["wan"] = names[0]
    run("systemctl", "is-active", "--quiet", "ssh.service")
    owner = cfg["owner"]
    home = HOMES / owner
    if STATE.exists():
        state = json.loads(STATE.read_text())
        check(state["phase"] in ("initializing", "prepared") and state["config"] == cfg,
              "Existing enrollment differs or is already locked")
    else:
        for path in (SUDO, HELPER, KEY, CONF, home, SYSTEM/FIREWALL, SYSTEM/RECOVER, SYSTEM/TIMER,
                     SYSTEM/TIMER.replace(".timer", ".service"), SYSTEM/"ssh.service.d/90-celestia.conf"):
            check(not os.path.lexists(path), "Refusing to overwrite an existing account or installation")
        check(owner not in {p.pw_name for p in pwd.getpwall()} and owner not in {g.gr_name for g in grp.getgrall()})
        check(SSH.is_file() and not SSH.is_symlink() and SSH.stat().st_uid == 0)
        check(not any(item["ifname"] == WG for item in json.loads(run("ip", "-j", "link", "show"))))
        check(not any(ipaddress.ip_address(ip) in ipaddress.ip_network(
                  f"{addr['local']}/{addr['prefixlen']}", strict=False) for ip in (SERVER, CLIENT)
                      for item in interfaces for addr in item["addr_info"]), "WireGuard range already in use")
        check(f"table inet {TABLE}" not in run("nft", "list", "tables"))
        check(not run("ss", "-Hlnu", "sport", "=", str(cfg["port"])), "The WireGuard UDP port is busy")
        save(cfg, "initializing")
    put(HELPER, Path(__file__).read_text(), 0o700)
    if not CONF.exists():
        CONF.parent.mkdir(mode=0o700, exist_ok=True)
        private = run("wg", "genkey")
        put(CONF, f"""[Interface]
PrivateKey = {private}
Address = {SERVER}/32
ListenPort = {cfg['port']}

[Peer]
PublicKey = {cfg['peer']}
AllowedIPs = {CLIENT}/32
""")
    put(RULES, firewall(cfg, False))
    run("nft", "-c", "-f", RULES)
    install_units()
    run("nft", "-f", RULES)
    run("systemctl", "start", TUNNEL, timeout=60)
    check(run("wg", "show", WG, "peers") == cfg["peer"])
    check(run("wg", "show", WG, "listen-port") == str(cfg["port"]))
    if not os.path.lexists(home):
        run("useradd", "-m", "-U", "-s", "/bin/bash", "-p", "!", owner)
    user = pwd.getpwnam(owner)
    check(user.pw_uid >= 1000 and user.pw_dir == str(home) and not home.is_symlink() and
          home.stat().st_uid == user.pw_uid and run("passwd", "-S", owner).split()[1] == "L")
    check(run("id", "-Gn", owner) == owner, "Bootstrap owner must not belong to privileged groups")
    line = owner_key(cfg)
    put(KEY, line, 0o640, user.pw_gid)
    # The initial SSH daemon retains its existing configuration until the
    # independent login. Alternate key providers would invalidate this proof.
    settings = run("sshd", "-T", "-C", f"user={owner},host={CLIENT},addr={CLIENT},laddr={SERVER},lport=22")
    for option in ("pubkeyauthentication yes", "authorizedkeyscommand none", "trustedusercakeys none",
                   "usepam yes"):
        check(option in settings.splitlines(), "Unsupported SSH key provider or PAM settings")
    check(any(".ssh/authorized_keys" in row.split()[1:] for row in settings.splitlines()
              if row.startswith("authorizedkeysfile ")), "Default authorized_keys location required")
    folder = home / ".ssh"
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o755)
    # Anchor root file writes to an open directory, never traverse a user-controlled symlink.
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        attrs = os.fstat(fd)
        check(attrs.st_uid == 0 and attrs.st_mode & 0o777 in (0o700, 0o755))
        os.fchmod(fd, 0o755)  # umask 077 would block the owner's initial key lookup
        put(Path(f"/proc/self/fd/{fd}/authorized_keys"), line, 0o640, user.pw_gid)
    finally:
        os.close(fd)
    sudo(cfg)
    save(cfg, "prepared")
    sys.stdout.write(profile(cfg, run("wg", "show", WG, "public-key")))


def address(raw):
    data = bytes.fromhex(raw)
    ip = ipaddress.ip_address(b"".join(data[i:i+4][::-1] for i in range(0, len(data), 4)))
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def verify_peer(cfg):
    check(run("wg", "show", WG, "peers") == cfg["peer"] and
          run("wg", "show", WG, "allowed-ips").split() == [cfg["peer"], CLIENT+"/32"],
          "The WireGuard peer or allowed addresses have changed")


def session(cfg):
    # Never trust SSH_CONNECTION, which can be unset by sudo or spoofed by
    # a local caller. Check an actual sshd ancestor's established socket.
    check(os.environ.get("SUDO_USER") == cfg["owner"])
    verify_peer(cfg)
    sockets = set()
    for name in ("tcp", "tcp6"):
        table = Path("/proc/net") / name
        if not table.exists():
            continue
        for line in table.read_text().splitlines()[1:]:
            row = line.split()
            local, port = row[1].split(":")
            if row[3] == "01" and int(port, 16) == 22 and address(local) == SERVER and address(row[2].split(":")[0]) == CLIENT:
                sockets.add(f"socket:[{row[9]}]")
    pid = os.getppid()
    while pid > 1:
        directory = Path("/proc") / str(pid)
        if os.path.realpath(directory / "exe") == "/usr/sbin/sshd":
            for entry in (directory / "fd").iterdir():
                try:
                    descriptor = os.readlink(entry)
                except FileNotFoundError:
                    continue
                if descriptor in sockets:
                    # /proc/PID/stat field 22 uses clock ticks since boot.
                    return descriptor, int((directory / "stat").read_text().rsplit(")", 1)[1].split()[19])
        pid = int((directory / "stat").read_text().rsplit(")", 1)[1].split()[1])
    raise Refused("A direct SSH session from the enrolled WireGuard peer is required")


def restore(cfg, boot):
    put(SSH, (BASE / "original.conf").read_text(), 0o644)
    put(RULES, firewall(cfg, False))
    sudo(cfg)
    if not boot:
        run("nft", "-f", RULES)
        run("sshd", "-t")
        run("systemctl", "reload-or-restart", "ssh.service")
    save(cfg, "prepared")


def verified_rules():
    # Fingerprint the table the kernel installed, including the early pre-DNAT
    # guard and both default-drop hooks. Exclude dynamic counters.
    active = run("nft", "-snn", "list", "table", "inet", TABLE)
    for expected in ("hook prerouting priority -300;", "hook input priority -10; policy drop;",
                     "hook forward priority -10; policy drop;", "tcp dport 22 drop",
                     f'iifname "{WG}" ip saddr {CLIENT} ip daddr {SERVER} tcp dport {{ 22, 443 }} accept'):
        check(expected in active, "The active firewall does not protect the control plane")
    return hashlib.sha256(active.encode()).hexdigest()


def ssh_ready():
    run("sshd", "-t")
    run("systemctl", "is-active", "--quiet", "ssh.service")
    # Inspect both IP families and the owning process. Reject an additional
    # sshd on a different port, even if the expected tunnel listener is up.
    listeners = [row for row in run("ss", "-Hltpn").splitlines()
                 if row.split()[3].endswith(":22") or '("sshd",' in row]
    return (len(listeners) == 1 and listeners[0].split()[3] == SERVER+":22"
            and '("sshd",' in listeners[0])


def verify_control_plane(state):
    cfg = state["config"]
    check(state.get("firewall") and state.get("server_public"),
          "Enrollment has no verification baseline. Check the provider console")
    for service in (FIREWALL, TUNNEL):
        run("systemctl", "is-active", "--quiet", service)
    check(not RULES.is_symlink() and RULES.read_text() == firewall(cfg, True) and
          verified_rules() == state["firewall"], "The enrolled firewall has changed")
    verify_peer(cfg)
    check(run("wg", "show", WG, "public-key") == state["server_public"] and
          run("wg", "show", WG, "listen-port") == str(cfg["port"]),
          "The WireGuard server identity or port has changed")
    links = json.loads(run("ip", "-j", "-4", "address", "show", "dev", WG))
    check(len(links) == 1 and links[0]["ifname"] == WG and "UP" in links[0]["flags"] and
          [(addr["local"], addr["prefixlen"]) for addr in links[0]["addr_info"]] == [(SERVER, 32)],
          "The WireGuard interface is down or has unexpected addresses")
    routes = json.loads(run("ip", "-j", "-4", "route", "get", CLIENT))
    check(len(routes) == 1 and routes[0].get("dev") == WG and routes[0].get("prefsrc") == SERVER,
          "The owner route does not use WireGuard")
    check(not SSH.is_symlink() and SSH.read_text() == ssh_policy(cfg) and
          not KEY.is_symlink() and KEY.read_text() == owner_key(cfg),
          "The SSH configuration or enrolled key has changed")
    check(ssh_ready(), "SSH is not exclusively bound to the tunnel")


def lockdown(cfg, connection):
    put(BASE / "locked.conf", ssh_policy(cfg))
    run("sshd", "-t", "-f", BASE / "locked.conf")
    run("nft", "-c", "-f", "-", data=firewall(cfg, True))
    put(BASE / "original.conf", SSH.read_text())
    run("systemctl", "restart", TIMER)
    run("systemctl", "is-active", "--quiet", TIMER)
    window = dict(connection=connection, deadline=time.monotonic() + TIMEOUT)
    save(cfg, "pending", **window)
    try:
        put(RULES, firewall(cfg, True))
        run("nft", "-f", RULES)
        fingerprint = verified_rules()
        put(SSH, ssh_policy(cfg), 0o644)
        run("systemctl", "reload", "ssh.service")
        for _ in range(20):
            if ssh_ready():
                break
            time.sleep(.15)
        else:
            raise Refused("SSH did not bind exclusively to the WireGuard address")
        after = int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))
        public = run("wg", "show", WG, "public-key")
        check(public and public != "(none)", "Missing WireGuard server identity")
        save(cfg, "pending", **window, firewall=fingerprint, server_public=public, after=after)
    except Exception:
        restore(cfg, False)
        raise


def transition(command):
    state = json.loads(STATE.read_text())
    cfg = state["config"]
    phase = state["phase"]
    if command in ("recover", "rollback"):
        if phase == "pending":
            restore(cfg, command == "recover")
        return
    if command == "verify":
        check(phase == "locked", "Enrollment has not been confirmed")
    else:
        connection, created = session(cfg)
    if phase == "locked":
        verify_control_plane(state)
        print("locked")
        return
    if command == "commit":
        if phase == "prepared":
            lockdown(cfg, connection)
        else:
            check(phase == "pending", "Run prepare first")
        print("pending")
        return
    check(phase == "pending" and state["deadline"] > time.monotonic() and state["connection"] != connection
          and "after" in state and created >= state["after"],
          "Reconnect using a new SSH session within the verification window")
    verify_control_plane(state)
    check(time.monotonic() < state["deadline"])
    sudo(cfg, full=True)
    save(cfg, "locked", firewall=state["firewall"], server_public=state["server_public"])
    run("systemctl", "stop", TIMER)
    print("locked")


def main():
    check(os.geteuid() == 0 and len(sys.argv) == 2 and
          sys.argv[1] in ("prepare", "commit", "confirm", "rollback", "recover", "verify"))
    os.umask(0o077)
    verify = sys.argv[1] == "verify"
    if not verify:
        BASE.mkdir(mode=0o700, exist_ok=True)
    check(not BASE.is_symlink() and BASE.stat().st_uid == 0 and BASE.stat().st_mode & 0o777 == 0o700)
    with (BASE / "lock").open("r" if verify else "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH if verify else fcntl.LOCK_EX)
        if sys.argv[1] == "prepare":
            prepare(inputs(os.environ))
        else:
            transition(sys.argv[1])
    if sys.argv[1] == "prepare":
        # The boot recovery service obtains the same lock. Start only after
        # releasing it, so a first install works without a reboot or deadlock.
        run("systemctl", "start", FIREWALL, timeout=60)
        run("systemctl", "is-active", "--quiet", FIREWALL)


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("Server setup failed. Inspect the provider console before retrying.")
PYTHON
    /usr/bin/python3 -I "$stage" prepare </dev/null
)
