"""No remote hosts, hardware, VPN state changes or real credentials."""
import argparse
import base64
import contextlib
import io
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import bootstrap as b


def b64(data):
    return base64.b64encode(data).decode()


def string(data):
    return len(data).to_bytes(4, "big") + data


def key(kind, data):
    return kind + " " + b64(string(kind.encode()) + string(data))


HOST_KEY = key("ssh-ed25519", b"x" * 32)
DEVICE = key(b.SK_TYPES[0], b"a" * 32)
PRIVATE, PEER, SERVER = (b64(bytes([seed]) * 32) for seed in range(1, 4))
PROFILE = (f"[Interface]\nPrivateKey = __CELESTIA_PRIVATE_KEY__\nAddress = 10.77.240.2/32\n\n"
           f"[Peer]\nPublicKey = {SERVER}\nEndpoint = node.example.test:51820\n"
           "AllowedIPs = 10.77.240.1/32\nPersistentKeepalive = 25\n").encode()


class Bootstrap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source = root / "ubuntu22.sh"
        self.source.write_bytes(b"#!/bin/bash\nexit 0\n")
        self.pin = root / "host.pub"
        self.pin.write_text(HOST_KEY + " console@host\n")
        self.identity = root / "id_sk"
        self.identity.write_text("test SK handle")
        self.identity.chmod(0o600)
        self.profile = root / "wireguard" / "admin.conf"
        self.args = argparse.Namespace(host="node.example.test", public_ip="192.0.2.1",
                                       bootstrap_user="root", output=self.profile,
                                       wg_port=51820, identity=self.identity, host_key=self.pin)
        self.pending = self.profile.with_name(".admin.conf.pending")
        self.calls = []
        self.prepared = [PROFILE]
        self.replies = [b"pending\n", b"locked\n"]

    @contextlib.contextmanager
    def fake(self):
        # A documentation-only IPv4 replaces the production global IPv4 check.
        with (patch.object(b, "REMOTE", self.source),
              patch.object(b, "tool", side_effect=lambda n: "/test/" + n),
              patch.object(b.subprocess, "run", side_effect=self.run_command),
              patch.object(b, "endpoint", return_value="192.0.2.1"),
              contextlib.redirect_stdout(io.StringIO()) as out):
            yield out

    def run_command(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        self.assertNotIn(PRIVATE, repr(cmd))
        self.assertEqual(kwargs["env"], b.ssh_env())
        self.assertNotIn("SSH_AUTH_SOCK", kwargs["env"])
        self.assertNotIn("shell", kwargs)
        code = 0
        if cmd[:2] == ["/test/ssh-keygen", "-K"]:
            self.assertEqual(stat.S_IMODE(kwargs["cwd"].stat().st_mode), 0o700)
            stdout = b""
        elif cmd[:2] == ["/test/ssh-keygen", "-y"]:
            stdout = (DEVICE + " ignore; $(no)\n").encode()
        elif cmd[:3] == ["/test/ssh-keygen", "-Y", "sign"]:
            self.assertEqual(len(kwargs["input"]), 32)
            stdout = b"signature"
        elif cmd == ["/test/wg", "genkey"]:
            stdout = PRIVATE.encode() + b"\n"
        elif cmd == ["/test/wg", "pubkey"]:
            self.assertEqual(kwargs["input"], PRIVATE.encode() + b"\n")
            stdout = PEER.encode() + b"\n"
        else:
            self.assertEqual(cmd[0], "/test/ssh")
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            self.assertIn("KnownHostsCommand=/bin/echo celestia-bootstrap " + HOST_KEY, cmd)
            self.assertNotIn(PRIVATE, repr(kwargs))
            if cmd[-1].endswith("prepare"):
                self.assertIn("PreferredAuthentications=password", cmd)
                self.assertIn("PubkeyAuthentication=no", cmd)
                self.assertIn("IdentityFile=none", cmd)
                self.assertNotIn(str(self.identity), cmd)
                self.assertEqual(cmd[-2], self.args.host)
                data = kwargs["input"]
                for k, v in (("ADMIN_KEY", "'" + DEVICE + "'"), ("PEER_KEY", PEER),
                             ("OWNER", "celestia-admin"), ("PUBLIC_IP", "192.0.2.1"),
                             ("PUBLIC_HOST", self.args.host), ("WG_PORT", "51820")):
                    self.assertIn(f"export CELESTIA_{k}={v}\n".encode(), data)
                self.assertNotIn(b"$(no)", data)
                self.assertTrue(data.endswith(b.REMOTE.read_bytes()))
                self.assertEqual(stat.S_IMODE(self.pending.stat().st_mode), 0o600)
                stdout = self.prepared.pop(0)
            else:
                self.assertIn("PasswordAuthentication=no", cmd)
                self.assertIn("ControlPath=none", cmd)
                self.assertIn("IdentityAgent=none", cmd)
                self.assertIn("PubkeyAcceptedAlgorithms=" + ",".join(b.SK_TYPES), cmd)
                self.assertIn(str(self.identity), cmd)
                self.assertIn("-T", cmd)
                self.assertEqual(cmd[-6:-1], ["10.77.240.2", "-l", "celestia-admin", "--", "10.77.240.1"])
                self.assertEqual(kwargs["input"], b"")
                stdout = self.replies.pop(0)
            if stdout is None:
                code, stdout = 1, b""
        return subprocess.CompletedProcess(cmd, code, stdout=stdout)

    def test_scan_one_host_without_login(self):
        ip = '8.8.8.8'
        line = f'{ip} {HOST_KEY}\n'.encode()
        with patch.object(b.subprocess, 'run') as scan:
            for address in ('localhost', '-f', '127.0.0.1', '10.0.0.1'):
                with self.assertRaises((b.Invalid, ValueError)):
                    b.discover_host_key(address)
            scan.assert_not_called()
            for data in (b'', line+line, line.replace(b'8.8.8.8', b'1.1.1.1'), b'8.8.8.8 ssh-rsa AAAA'):
                scan.return_value = subprocess.CompletedProcess([], 0, stdout=data)
                with self.assertRaises(b.Invalid):
                    b.discover_host_key(ip)
            scan.return_value = subprocess.CompletedProcess([], 0, stdout=line)
            self.assertEqual(b.discover_host_key(ip), HOST_KEY)
            self.assertEqual(scan.call_args.args[0][-3:], ['-t', 'ed25519', ip])
            self.assertEqual(scan.call_args.kwargs['stdin'], subprocess.DEVNULL)

    def test_changed_pin_stops_before_prepare(self):
        self.args.expected_fingerprint = b.fingerprint(key('ssh-ed25519', b'y'*32))
        with self.fake(), self.assertRaisesRegex(b.Invalid, 'changed after confirmation'):
            b.prepare(self.args)
        self.assertFalse(self.calls)

    def test_prepare_root_and_existing_user(self):
        with self.fake() as out:
            b.prepare(self.args)
            self.assertNotIn(PRIVATE, out.getvalue())
            self.assertEqual(self.calls[-1][0][-4:], ["root", "--", self.args.host, "/bin/bash -s -- prepare"])
            self.assertEqual(stat.S_IMODE(self.profile.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.profile.parent.stat().st_mode), 0o700)
            self.assertEqual(self.profile.read_bytes(), PROFILE.replace(b"__CELESTIA_PRIVATE_KEY__", PRIVATE.encode()))
            self.assertFalse(self.pending.exists())
            with self.assertRaises(b.Invalid):
                b.prepare(self.args)
            self.profile.unlink()
            self.prepared = [PROFILE]
            self.args.bootstrap_user = "ubuntu"
            b.prepare(self.args)
            self.assertEqual(self.calls[-1][0][-1], "sudo -n /bin/bash -s -- prepare")

    def test_resume_reuses_one_local_key_and_refuses_changed_identity(self):
        self.prepared = [None, PROFILE]
        with self.fake():
            with self.assertRaises(b.Invalid):
                b.prepare(self.args)
            self.assertFalse(self.profile.exists())
            self.assertTrue(self.pending.exists())
            self.args.wg_port = 51821
            with self.assertRaises(b.Invalid):
                b.prepare(self.args)
            self.args.wg_port = 51820
            b.prepare(self.args)
        self.assertEqual(sum(cmd[0].endswith("/ssh") for cmd, _ in self.calls), 2)
        self.assertEqual(sum(cmd[-1] == "genkey" for cmd, _ in self.calls), 1)

    def test_reject_injected_profile(self):
        for changed in [PROFILE + b"PostUp = ignored\n", PROFILE + b"DNS = 192.0.2.1\n",
                        PROFILE.replace(b"10.77.240.1/32", b"0.0.0.0/0"),
                        PROFILE.replace(b"node.example.test", b"other.example.test"),
                        PROFILE.replace(SERVER.encode(), PEER.encode())]:
            with self.assertRaises(b.Invalid):
                b.profile(changed, PRIVATE, PEER, "node.example.test:51820")

    def test_untrusted_files_and_endpoints(self):
        for host, ip, port in [("-o", None, 1), ("host;id", "192.0.2.1", 1),
                               ("host.example.test", None, 22), ("127.0.0.1", None, 22),
                               ("10.0.0.1", None, 1), ("host.example.test", "127.0.0.1", 65536)]:
            with self.assertRaises(b.Invalid):
                b.endpoint(host, ip, port)
        for data in [HOST_KEY, "sk-ssh-ed25519@openssh.com AAAB", DEVICE + "\n" + DEVICE]:
            with self.assertRaises(b.Invalid):
                b.public_key(data.encode(), b.SK_TYPES)
        for data in [DEVICE, HOST_KEY + "\n" + HOST_KEY, "ssh-ed25519 AQ==;id"]:
            self.pin.write_text(data)
            with self.assertRaises(b.Invalid):
                b.pin(self.pin)
        self.identity.chmod(0o640)
        with self.assertRaises(b.Invalid):
            b.check_identity(self.identity)
        self.profile.parent.mkdir(mode=0o700)
        self.profile.symlink_to(self.pin)
        with self.fake(), self.assertRaises(b.Invalid):
            b.prepare(self.args)
        self.assertFalse(self.calls)

    def test_two_fresh_pinned_connections(self):
        with self.fake():
            b.commit(self.identity, self.pin)
        self.assertEqual([cmd[-1] for cmd, _ in self.calls], [b.CONTROL + " commit", b.CONTROL + " confirm"])

    def test_never_confirm_after_failure(self):
        for reply in [None, b"ok\n", b"pending\nextra\n"]:
            self.calls.clear()
            self.replies = [reply]
            with self.fake(), self.assertRaises(b.Invalid):
                b.commit(self.identity, self.pin)
            self.assertEqual(len(self.calls), 1)
        self.replies = [b"pending\n", None]
        with self.fake(), self.assertRaises(b.Invalid):
            b.commit(self.identity, self.pin)

    def test_cli_never_echoes_unknown_options(self):
        with contextlib.redirect_stderr(io.StringIO()) as out, self.assertRaises(SystemExit):
            b.main(["identity", "--directory", "new", "--password", "do-not-print-this"])
        self.assertNotIn("do-not-print-this", out.getvalue())

    def test_import_never_reuses_existing_directory(self):
        directory = self.identity.parent / "keys"
        with self.fake():
            b.import_resident(directory)
            with self.assertRaises(FileExistsError):
                b.import_resident(directory)
        self.assertEqual(len(self.calls), 1)

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH required")
    def test_system_ssh_accepts_options_offline(self):
        # -G only prints the effective configuration. It never opens a socket.
        cmd = b.owner_ssh(self.identity, self.pin)
        result = subprocess.run([cmd[0], "-G", *cmd[1:]], env=b.ssh_env(),
                                check=True, stdout=subprocess.PIPE, text=True)
        for setting in ["user celestia-admin", "hostname 10.77.240.1", "bindaddress 10.77.240.2",
                        "hostkeyalias celestia-bootstrap", "passwordauthentication no",
                        "identityagent none", "pubkeyacceptedalgorithms " + ",".join(b.SK_TYPES)]:
            self.assertIn(setting, result.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
