"""Offline checks for Ubuntu enrollment. No system files or listeners touched."""
import base64
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("ubuntu22.sh")
SOURCE = SCRIPT.read_text().split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0]
CFG = dict(owner="celestia-admin", address="192.0.2.10", host="server.example.test",
           wan="ens3", peer=base64.b64encode(bytes(range(32))).decode(), port=51820,
           key="sk-ssh-ed25519@openssh.com test")


def load():
    remote = types.ModuleType("remote")
    exec(compile(SOURCE, str(SCRIPT), "exec"), remote.__dict__)
    return remote


def sk():
    # A syntactically valid public-only SK record. No authenticator or signature.
    kind = b"sk-ssh-ed25519@openssh.com"
    parts = (kind, bytes(range(32)), b"ssh:test")
    raw = b"".join(len(p).to_bytes(4, "big") + p for p in parts)
    return kind.decode() + " " + base64.b64encode(raw).decode() + " lab"


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.b = load()

    def test_shell_and_public_inputs(self):
        subprocess.run(["bash", "-n", SCRIPT], check=True)
        env = dict(CELESTIA_ADMIN_KEY=sk(), CELESTIA_PEER_KEY=CFG["peer"],
                   CELESTIA_PUBLIC_HOST=CFG["host"], CELESTIA_PUBLIC_IP="8.8.8.8")
        cfg = self.b.inputs(env)
        self.assertEqual(cfg["key"], sk().removesuffix(" lab"))
        for key, value in (("ADMIN_KEY", "ssh-ed25519 AAAAA"), ("ADMIN_KEY", sk()+"\nextra"),
                           ("PEER_KEY", "A"*43+"="), ("OWNER", "root"), ("OWNER", "nobody;"),
                           ("PUBLIC_HOST", "s.test\nPostUp=bad"), ("PUBLIC_IP", "127.0.0.1"),
                           ("PUBLIC_IP", "::1"), ("WG_PORT", "22"), ("WG_PORT", "70000")):
            with self.subTest(key=key), self.assertRaises((ValueError, self.b.Refused)):
                self.b.inputs({**env, "CELESTIA_"+key: value})

    def test_piv_requires_explicit_mode(self):
        with tempfile.TemporaryDirectory() as root:
            for kind in ("ecdsa", "rsa"):
                path = Path(root)/kind
                subprocess.run(["ssh-keygen", "-q", "-t", kind, "-N", "", "-f", path], check=True)
                env = dict(CELESTIA_ADMIN_KEY=path.with_suffix(".pub").read_text(),
                           CELESTIA_PEER_KEY=CFG["peer"], CELESTIA_PUBLIC_HOST=CFG["host"],
                           CELESTIA_PUBLIC_IP="8.8.8.8")
                with self.assertRaises(self.b.Refused):
                    self.b.inputs(env)
                cfg = self.b.inputs(dict(env, CELESTIA_SSH_MODE="piv9a"))
                policy = self.b.ssh_policy(cfg)
                self.assertIn('restrict,pty,from="10.77.240.2"', self.b.owner_key(cfg))
                self.assertNotIn("verify-required", policy)
                self.assertIn("PasswordAuthentication no", policy)
                self.assertIn("ListenAddress 10.77.240.1", policy)
                if kind == "rsa":
                    self.assertIn("PubkeyAcceptedAlgorithms rsa-sha2-512,rsa-sha2-256", policy)
        self.assertIn("verify-required", self.b.ssh_policy(CFG))

    def test_private_key_never_leaves_mac(self):
        data = self.b.profile(CFG, "server-public-key")
        self.assertEqual(data, "[Interface]\nPrivateKey = __CELESTIA_PRIVATE_KEY__\nAddress = 10.77.240.2/32\n\n"
                         "[Peer]\nPublicKey = server-public-key\nEndpoint = server.example.test:51820\n"
                         "AllowedIPs = 10.77.240.1/32\nPersistentKeepalive = 25\n")
        self.assertNotIn(CFG["peer"], data)

    def test_address_families_and_local_call(self):
        self.assertEqual(self.b.address("01F04D0A"), self.b.SERVER)
        self.assertEqual(self.b.address("0000000000000000FFFF000002F04D0A"), self.b.CLIENT)
        with patch.dict(os.environ, SUDO_USER="other", SSH_CONNECTION="10.77.240.2 1111 10.77.240.1 22"):
            with self.assertRaises(self.b.Refused):
                self.b.session(CFG)

    def test_public_and_private_paths(self):
        baseline, locked = (self.b.firewall(CFG, flag) for flag in (False, True))
        self.assertEqual(baseline.replace("{ 22, 25", "{ 25"), locked)
        self.assertEqual(locked.count("policy drop;"), 2)
        self.assertIn('iifname "wg-celestia" ip saddr 10.77.240.2 ip daddr 10.77.240.1 tcp dport { 22, 443 } accept', locked)
        self.assertIn('iifname "br-cn-data" ip saddr 172.30.240.0/24 ip daddr 172.30.240.1 tcp dport { 3306, 5432 } accept', locked)
        self.assertEqual(locked.count("3306"), 1)
        self.assertEqual(locked.count("5432"), 1)
        self.assertIn("ip daddr 10.77.240.1 drop", locked.partition("chain input")[0])
        forward = locked.partition("chain forward")[2]
        self.assertIn('iifname "wg-celestia" drop', forward)
        self.assertIn('oifname "wg-celestia" drop', forward)
        self.assertNotIn("dport 22 ", forward)
        self.assertIn('iifname "br-cn-app" oifname "br-cn-app" accept', forward)
        for rule in forward.splitlines():
            if "ct status dnat" in rule:
                self.assertIn("ct original ip daddr 192.0.2.10", rule)
                self.assertEqual(rule.split("dport ")[1].split()[0], rule.split("proto-dst ")[1].split()[0])
        for unsafe in ("flush ruleset", "ip6 daddr", "0.0.0.0/0"):
            self.assertNotIn(unsafe, locked)

    def test_portal_can_reach_only_public_host_https(self):
        for locked in (True, False):
            rules = self.b.firewall(CFG, locked)
            early, _, rest = rules.partition("chain input")
            host = rest.partition("chain forward")[0]
            self.assertEqual([line.strip() for line in host.splitlines() if "br-cn-portal" in line], [
                'iifname "br-cn-portal" ip saddr 172.30.242.10 ip daddr 192.0.2.10 tcp dport 443 accept'])
            self.assertIn("ip daddr 10.77.240.1 drop", early)
            self.assertLess(host.index("ip daddr 10.77.240.1 drop"), host.index("br-cn-portal"))
            self.assertEqual(rules.count("172.30.242.10"), 1)

    def test_only_primary_and_provider_host_can_reach_private_auth_proxy(self):
        for locked in (True, False):
            rules = self.b.firewall(CFG, locked)
            host = rules.partition("chain input")[2].partition("chain forward")[0]
            self.assertEqual([line.strip() for line in host.splitlines()
                              if "br-cn-app" in line or "172.30.241." in line], [
                'iifname "br-cn-app" ip saddr { 172.30.241.13, 172.30.241.14 } '
                'ip daddr 172.30.241.1 tcp dport 443 accept'])
            self.assertLess(host.index("ip daddr 10.77.240.1 drop"), host.index("br-cn-app"))

    def test_ssh_policy(self):
        config = self.b.ssh_policy(CFG)
        for line in ("ListenAddress 10.77.240.1", "PermitRootLogin no", "PasswordAuthentication no",
                     "KbdInteractiveAuthentication no", "AllowUsers celestia-admin@10.77.240.2",
                     "PubkeyAuthOptions verify-required", "DisableForwarding yes",
                     "PubkeyAcceptedAlgorithms sk-ssh-ed25519@openssh.com"):
            self.assertIn(line, config.splitlines())
        self.assertNotIn("Include", config)
        if shutil.which("sshd") and shutil.which("ssh-keygen"):
            with tempfile.TemporaryDirectory() as work:
                policy = Path(work)/"locked"
                policy.write_text(config)
                host = Path(work)/"host"
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", host], check=True)
                output = subprocess.check_output([shutil.which("sshd"), "-T", "-f", policy, "-h", host], text=True)
                self.assertIn("listenaddress 10.77.240.1:22\n", output)
                self.assertIn("pubkeyauthoptions verify-required\n", output)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        b = self.b = load()
        b.BASE = Path(tmp.name)
        for name in ("SSH", "SUDO", "STATE", "RULES", "KEY"):
            setattr(b, name, b.BASE / name)
        b.SSH.write_text("original\n")
        b.KEY.write_text(b.owner_key(CFG))
        b.RULES.write_text(b.firewall(CFG, False))
        b.session = lambda cfg: ("socket:first", 1)
        self.history = []
        self.failure = None
        self.active = ("hook prerouting priority -300;\nhook input priority -10; policy drop;\n"
                       "hook forward priority -10; policy drop;\ntcp dport 22 drop\n"
                       'iifname "wg-celestia" ip saddr 10.77.240.2 ip daddr 10.77.240.1 tcp dport { 22, 443 } accept')
        self.addr = ("ip", "-j", "-4", "address", "show", "dev", b.WG)
        self.route = ("ip", "-j", "-4", "route", "get", b.CLIENT)
        self.sockets = ("ss", "-Hltpn")
        self.live = {
            ("wg", "show", b.WG, "public-key"): "server-public-key",
            ("wg", "show", b.WG, "peers"): CFG["peer"],
            ("wg", "show", b.WG, "allowed-ips"): CFG["peer"]+"\t"+b.CLIENT+"/32",
            ("wg", "show", b.WG, "listen-port"): str(CFG["port"]),
            self.addr: json.dumps([dict(ifname=b.WG, flags=["UP"],
                                        addr_info=[dict(local=b.SERVER, prefixlen=32)])]),
            self.route: json.dumps([dict(dev=b.WG, prefsrc=b.SERVER)]),
            self.sockets: ('LISTEN 0 128 10.77.240.1:22 0.0.0.0:* users:(("sshd",pid=321,fd=3))\n'
                           'LISTEN 0 128 0.0.0.0:443 0.0.0.0:* users:(("nginx",pid=432,fd=4))')
        }

        def run(*cmd, **kwargs):
            self.history.append(cmd)
            if self.failure == cmd[:2]:
                raise b.Refused("injected failure")
            if cmd[:2] == ("nft", "-snn"):
                return self.active
            return self.live.get(cmd, "")

        b.run = run
        fchown = patch.object(os, "fchown")
        fchown.start()
        self.addCleanup(fchown.stop)
        b.sudo(CFG)
        b.save(CFG, "prepared")

    def call(self, operation):
        with redirect_stdout(io.StringIO()) as output:
            self.b.transition(operation)
        return output.getvalue()

    def test_prepare_retry_preserves_credentials_and_public_login(self):
        b = self.b
        b.HOMES = b.BASE / "home"
        b.HOMES.mkdir()
        b.HELPER, b.KEY, b.CONF = [b.BASE / name for name in ("bootstrap", "key", "wireguard/profile")]
        b.__file__ = str(SCRIPT)
        b.SYSTEM = b.BASE / "system"
        b.STATE.unlink()
        b.SUDO.unlink()
        home = b.HOMES / CFG["owner"]
        identity = types.SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(home))
        interfaces = [dict(ifname=CFG["wan"], addr_info=[dict(local=CFG["address"], prefixlen=24)])]

        def run(*cmd, **kwargs):
            self.history.append(cmd)
            if cmd[0] == "useradd":
                home.mkdir()
            return {("ip", "-j"): json.dumps(interfaces), ("wg", "genkey"): "synthetic",
                    ("passwd", "-S"): "owner L", ("id", "-Gn"): CFG["owner"],
                    ("sshd", "-T"): "pubkeyauthentication yes\nauthorizedkeyscommand none\ntrustedusercakeys none\n"
                                     "usepam yes\nauthorizedkeysfile .ssh/authorized_keys",
                    ("wg", "show"): {"listen-port": "51820", "peers": CFG["peer"],
                                     "public-key": "server-public-key"}.get(cmd[-1], "")}.get(cmd[:2], "")

        b.run = run
        real = os.fstat
        actual = Path.stat

        def simulated(path, **kw):
            st = actual(path, **kw)
            if path in (b.SSH, home):
                return types.SimpleNamespace(st_mode=st.st_mode, st_uid=0 if path == b.SSH else identity.pw_uid)
            return st

        # No privileged actions in this test. Simulate root-owned installer files.
        identity.pw_uid = 1001
        with patch.object(b.pwd, "getpwnam", return_value=identity), patch.object(Path, "stat", simulated), \
                patch.object(os, "fstat", side_effect=lambda fd: types.SimpleNamespace(st_uid=0, st_mode=real(fd).st_mode)):
            for _ in range(2):
                with redirect_stdout(io.StringIO()) as out:
                    b.prepare(dict(CFG))
                self.assertEqual(out.getvalue(), b.profile(CFG, "server-public-key"))
            with self.assertRaises(b.Refused):
                b.prepare(dict(CFG, peer="a different peer"))
        self.assertEqual(self.history.count(("wg", "genkey")), 1)
        self.assertNotIn("synthetic", b.STATE.read_text())
        self.assertEqual(b.SSH.read_text(), "original\n")
        self.assertEqual(b.CONF.stat().st_mode & 0o777, 0o600)
        self.assertIn('verify-required,from="10.77.240.2"', b.KEY.read_text())
        self.assertIn("OnActiveSec=120s", (b.SYSTEM/b.TIMER).read_text())
        self.assertNotIn("NOPASSWD: ALL", b.SUDO.read_text())

    def test_commit_and_independent_confirmation(self):
        b = self.b
        self.assertEqual(self.call("commit"), "pending\n")
        self.assertLess(self.history.index(("systemctl", "restart", b.TIMER)), self.history.index(("nft", "-f", b.RULES)))
        self.assertNotIn("NOPASSWD: ALL", b.SUDO.read_text())
        for identity in (("socket:first", 10**16), ("socket:old", 0)):
            b.session = lambda cfg: identity
            with self.assertRaises(b.Refused):
                self.call("confirm")
        b.session = lambda cfg: ("socket:fresh", 10**16)
        self.assertEqual(self.call("confirm"), "locked\n")
        self.assertEqual(self.call("commit"), "locked\n")
        self.assertIn("NOPASSWD: ALL", b.SUDO.read_text())
        self.call("rollback")
        self.assertEqual(b.SSH.read_text(), b.ssh_policy(CFG))
        self.assertEqual(b.STATE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(b.SUDO.stat().st_mode & 0o777, 0o440)

    def lock(self):
        self.call("commit")
        self.b.session = lambda cfg: ("socket:fresh", 10**16)
        self.call("confirm")
        self.history.clear()

    def test_read_only_verification_uses_live_state(self):
        b = self.b
        self.lock()
        lock = b.BASE / "lock"
        actual = Path.stat

        def stat(path, **kw):
            st = actual(path, **kw)
            return types.SimpleNamespace(st_mode=st.st_mode, st_uid=0) if path == b.BASE else st

        def files():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in b.BASE.iterdir()}

        with patch.object(b, "session", side_effect=AssertionError), patch.object(b, "put", side_effect=AssertionError), \
                patch.object(b.sys, "argv", [str(b.HELPER), "verify"]), patch.object(b.os, "geteuid", return_value=0), \
                patch.object(b.os, "umask"), patch.object(Path, "stat", stat), redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(FileNotFoundError):
                b.main()
            self.assertFalse(lock.exists())
            lock.touch()
            before = files()
            b.main()
            self.assertEqual(out.getvalue(), "locked\n")
            self.assertEqual(files(), before)
        self.assertIn(("nft", "-snn", "list", "table", "inet", b.TABLE), self.history)
        self.assertTrue(set(self.live).issubset(self.history))
        for cmd in self.history:
            self.assertIn(cmd[:2], {("systemctl", "is-active"), ("sshd", "-t"), self.sockets,
                                    ("nft", "-snn"), ("wg", "show"), ("ip", "-j")})

    def test_verify_failure_never_commits_or_disables_rollback(self):
        b = self.b
        with self.assertRaises(b.Refused):
            self.call("verify")
        self.call("commit")
        b.session = lambda cfg: ("socket:fresh", 10**16)
        with self.assertRaises(b.Refused):
            self.call("verify")
        self.live[self.route] = '[{"dev":"ens3","prefsrc":"10.77.240.1"}]'
        with self.assertRaises(b.Refused):
            self.call("confirm")
        self.assertNotIn(("systemctl", "stop", b.TIMER), self.history)
        self.assertNotIn("NOPASSWD: ALL", b.SUDO.read_text())
        self.call("rollback")
        self.assertEqual(b.SSH.read_text(), "original\n")

    def test_verify_rejects_firewall_drift_even_when_systemd_is_active(self):
        b = self.b
        self.lock()
        original = self.active
        for active in ("", original + "\nextra rule", original.replace("hook forward", "hook output")):
            self.active = active
            for command in ("verify", "commit", "confirm"):
                with self.subTest(active=active, command=command), self.assertRaises(b.Refused):
                    self.call(command)
        self.active = original
        for path in (b.SSH, b.KEY, b.RULES):
            text = path.read_text()
            path.write_text(text+"changed\n")
            with self.subTest(path=path.name), self.assertRaises(b.Refused):
                self.call("verify")
            path.write_text(text)
        b.save(CFG, "locked")
        with self.assertRaises(b.Refused):
            self.call("verify")

    def test_verify_rejects_wrong_wireguard_or_ssh_state(self):
        b = self.b
        self.lock()
        sockets = self.live[self.sockets]
        for command, output in (
            (("wg", "show", b.WG, "public-key"), "changed"),
            (("wg", "show", b.WG, "peers"), CFG["peer"]+"\nextra"),
            (("wg", "show", b.WG, "allowed-ips"), CFG["peer"]+"\t0.0.0.0/0"),
            (("wg", "show", b.WG, "listen-port"), "51821"),
            (self.addr, self.live[self.addr].replace('"UP"', '"DOWN"')),
            (self.addr, self.live[self.addr].replace("32", "24")),
            (self.route, self.live[self.route].replace(b.WG, CFG["wan"])),
            (self.route, self.live[self.route].replace(b.SERVER, CFG["address"])),
            (self.sockets, sockets.replace("sshd", "other")),
            (self.sockets, sockets.replace("10.77.240.1", "0.0.0.0")),
            (self.sockets, sockets+'\nLISTEN 0 128 [::]:22 [::]:*'),
            (self.sockets, sockets+'\nLISTEN 0 128 *:2222 *:* users:(("sshd",pid=123,fd=3))')
        ):
            with self.subTest(command=command), patch.dict(self.live, {command: output}), self.assertRaises(b.Refused):
                self.call("verify")
        self.assertEqual(self.call("verify"), "locked\n")

    def test_missing_rollback_timer_keeps_original_access(self):
        self.failure = ("systemctl", "restart")
        with self.assertRaises(self.b.Refused):
            self.call("commit")
        self.assertEqual(self.b.SSH.read_text(), "original\n")
        self.assertEqual(self.b.RULES.read_text(), self.b.firewall(CFG, False))

    def test_failed_reload_restores_ssh_and_sudo(self):
        self.failure = ("systemctl", "reload")
        with self.assertRaises(self.b.Refused):
            self.call("commit")
        self.assertEqual(self.b.SSH.read_text(), "original\n")
        self.assertNotIn("NOPASSWD: ALL", self.b.SUDO.read_text())
        self.assertEqual(json.loads(self.b.STATE.read_text())["phase"], "prepared")

    def test_expiry_or_modified_firewall_restores_access(self):
        self.call("commit")
        self.b.session = lambda cfg: ("socket:fresh", 10**16)
        with patch.object(self.b.time, "monotonic", return_value=10**14), self.assertRaises(self.b.Refused):
            self.call("confirm")
        self.active += "\nchanged"
        with self.assertRaises(self.b.Refused):
            self.call("confirm")
        self.call("rollback")
        self.assertEqual(self.b.SSH.read_text(), "original\n")
        self.assertEqual(self.b.RULES.read_text(), self.b.firewall(CFG, False))

    def test_boot_recovery_does_not_restart_services(self):
        self.call("commit")
        self.history.clear()
        self.call("recover")
        self.assertEqual(self.b.SSH.read_text(), "original\n")
        self.assertNotIn("systemctl", [cmd[0] for cmd in self.history])


if __name__ == "__main__":
    unittest.main()
