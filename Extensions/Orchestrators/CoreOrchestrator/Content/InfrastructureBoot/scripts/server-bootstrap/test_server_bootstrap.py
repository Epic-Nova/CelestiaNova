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
        for name in ("SSH", "SUDO", "STATE", "RULES"):
            setattr(b, name, b.BASE / name)
        b.SSH.write_text("original\n")
        b.RULES.write_text(b.firewall(CFG, False))
        b.session = lambda cfg: ("socket:first", 1)
        self.history = []
        self.failure = None
        self.active = ("hook prerouting priority -300;\nhook input priority -10; policy drop;\n"
                       "hook forward priority -10; policy drop;\ntcp dport 22 drop\n"
                       'iifname "wg-celestia" ip saddr 10.77.240.2 ip daddr 10.77.240.1 tcp dport { 22, 443 } accept')

        def run(*cmd, **kwargs):
            self.history.append(cmd)
            if self.failure == cmd[:2]:
                raise b.Refused("injected failure")
            if cmd[:2] == ("nft", "-snn"):
                return self.active
            if cmd[:2] == ("ss", "-Hltn4"):
                return "LISTEN 0 128 10.77.240.1:22 0.0.0.0:*"
            return ""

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
