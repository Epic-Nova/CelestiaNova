"""Loopback mTLS issuer and throwaway PKI. Set CELESTIA_TEST_RUNTIME for the full KeyForge round trip."""
from contextlib import ExitStack
import base64
import hashlib
import http.server
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import dashboard_keys as keys
from server_registry import BoundedHTTPServer, write_json
from test_mesh_control import OWNER, identity_files


BOB = "dbae7ac4-c843-469a-8ed6-505638837771"
JTI = "30e77760-71fd-44ac-92ea-5a09936ec9ff"
RUNTIME = os.getenv("CELESTIA_TEST_RUNTIME")


def b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class Issuer(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.path != "/step-up" or not self.connection.getpeercert() or
                message["account"] != OWNER or message["session"] != self.server.session or
                message["otp"] != self.server.code):
            self.send_error(403)
            return
        now = int(time.time())
        payload = dict(iss="isolated.test", aud="keyforge-download", action="download", amr="totp",
                       sub=message["account"], sid=message["session"], exp=now+45, iat=now,
                       mfa_at=now, jti=secrets.token_hex(16))
        for key in ("network", "role", "resource", "revision", "device", "clientPublicKey"):
            if key in message:
                payload[key] = message[key]
        header = dict(alg="PS512", typ="keyforge-download+jwt", kid="lab")
        unsigned = ".".join(b64(json.dumps(document).encode()) for document in (header, payload))
        sig = self.server.signer.sign(unsigned.encode(), padding.PSS(mgf=padding.MGF1(hashes.SHA512()),
                                                                    salt_length=64), hashes.SHA512())
        if not self.server.replay:
            self.server.ticket = unsigned + "." + b64(sig)
        raw = json.dumps({"grant": self.server.ticket}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class KeyForgeLab:
    """Disposable KeyForge files, local mTLS issuer and real release worker."""

    def __init__(self, scope):
        self.scope = scope
        self.root = Path(scope.enter_context(tempfile.TemporaryDirectory()))
        for name in ("credentials", "pki", "envelopes"):
            (self.root / name).mkdir(mode=0o700)
        self.config = dict(root=str(self.root), pki=str(self.root / "pki"), runtime=RUNTIME,
                           credentials=str(self.root / "credentials"), step_up={})
        self.profile = dict(clientPublicKey=base64.b64encode(os.urandom(32)).decode(), enabled=True,
                            peerPublicKey=base64.b64encode(os.urandom(32)).decode(), endpoint="mail.test:51820",
                            allowedIPs="10.77.1.1/32", address="10.77.1.2/32")
        self.policy = dict(networks={"first": {OWNER: ["network-admin", "mail-admin"], BOB: ["mail-admin"]}},
                           resources={"mail": dict(kind="wireguard", network="first", roles=["mail-admin"],
                                                   revision=1, enabled=True, profiles={OWNER: {"pc": self.profile}})})
        self.save()

    def save(self):
        write_json(self.root / "policy.json", self.policy)

    def cli(self, option, argument):
        runtime = Path(RUNTIME).resolve()
        work = str(self.root)
        env = dict(PATH="/usr/bin:/bin", HOME=work, CREDENTIALS_DIRECTORY=work+"/credentials",
                   LD_LIBRARY_PATH=f"{runtime}/Binaries:{runtime}/lib", CELESTIA_LOG_DIRECTORY=work+"/logs",
                   CELESTIA_RUNTIME_ROOT=work+"/content", KEYFORGE_PKI_ROOT=work+"/pki", KEYFORGE_DOWNLOAD_ROOT=work)
        result = subprocess.run([runtime/"bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
                                 "--status-file", work+"/status", "--keyforge-"+option, argument],
                                cwd=runtime, env=env, capture_output=True, timeout=10, umask=0o077, check=True)
        return next(json.loads(line) for line in result.stdout.splitlines() if line.startswith(b"{"))

    def start(self, jti, *, include_root=False):
        from cryptography.hazmat.primitives.asymmetric import rsa, x25519
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        scope = self.scope
        ca, _ = identity_files(self.root, "issuer")
        cert, key = identity_files(self.root, "origin")
        peer, pkey = identity_files(self.root, "client")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_3
        tls.load_cert_chain(cert, key)
        tls.load_verify_locations(cafile=ca)
        tls.verify_mode = ssl.CERT_REQUIRED
        issuer = scope.enter_context(BoundedHTTPServer(("127.0.0.1", 0), Issuer, tls))
        self.issuer = issuer
        issuer.session = jti
        issuer.signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        issuer.code = str(secrets.randbelow(900000) + 100000)
        issuer.replay = False
        public = issuer.signer.public_key().public_numbers()
        self.policy.update(issuer="isolated.test", jwk=dict(kid="lab", kty="RSA", alg="PS512", use="sig",
                           n=b64(public.n.to_bytes(256, "big")), e="AQAB"))
        thread = threading.Thread(target=issuer.serve_forever, daemon=True)
        thread.start()
        scope.callback(thread.join)
        scope.callback(issuer.shutdown)
        self.config["step_up"] = dict(url=f"https://127.0.0.1:{issuer.server_port}/step-up", ca=ca, cert=peer, key=pkey)
        for label in ("ca-password", "download-mail"):
            path = self.root / "credentials" / ("keyforge_pki-" + label)
            path.write_text(b64(os.urandom(32)))
            path.chmod(0o600)
        self.cli("ca", "init")
        self.issuance = self.cli("internal", "mlsrv1.example.test")["id"]
        self.policy["resources"]["panel"] = dict(kind="server-certificate", network="first",
                target="internal/mlsrv1.example.test", enabled=True, issuance=self.issuance, revision=1)
        raw = os.urandom(32)
        pub = x25519.X25519PrivateKey.from_private_bytes(raw).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.profile["clientPublicKey"] = base64.b64encode(pub).decode()
        self.save()
        path = self.root / "inbox/mail" / OWNER / "pc.conf"
        path.parent.mkdir(parents=True, mode=0o700)
        for parent in path.parents:
            if parent == self.root:
                break
            parent.chmod(0o700)
        profile = ("[Interface]\nPrivateKey = " + base64.b64encode(raw).decode() +
                   "\nAddress = 10.77.1.2/32\n\n[Peer]\nPublicKey = " + self.profile["peerPublicKey"] +
                   "\nEndpoint = mail.test:51820\nAllowedIPs = 10.77.1.1/32\n").encode()
        path.write_bytes(profile)
        path.chmod(0o600)
        write_json(self.root / "prepare.json", dict(resource="mail", account=OWNER, device="pc"))
        self.cli("protect", self.root / "prepare.json")
        path.unlink()
        self.profile_digest = hashlib.sha256(profile).hexdigest()
        if include_root:
            public = (self.root / "pki/authority/ca.pem").read_text()
            fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(public)).hexdigest()
            self.config["roots"] = {"first": fingerprint}
        path = self.root / "worker.sock"
        config = self.root / "worker.json"
        write_json(config, dict(keys=self.config, socket=str(path), primary_uid=os.geteuid()))
        worker = subprocess.Popen([sys.executable, "-B", str(Path(keys.__file__).resolve()), "--serve", config],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        scope.callback(worker.wait, timeout=4)
        scope.callback(worker.terminate)
        for _ in range(100):
            if path.exists() or worker.poll() is not None:
                break
            time.sleep(.02)
        if worker.poll() is not None or not path.exists():
            raise RuntimeError("Test KeyForge worker did not start")
        self.worker = dict(socket=str(path), uid=os.geteuid())


class DashboardKeys(unittest.TestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        self.lab = KeyForgeLab(scope)

    def test_inventory_and_no_export(self):
        listing, = keys.view(self.lab.config, OWNER)
        self.assertEqual(listing["section"], "vpn")
        self.assertNotIn(self.lab.profile["clientPublicKey"], json.dumps(listing))
        self.assertEqual(listing["actions"], [])  # no sealed envelope
        self.assertEqual(keys.view(self.lab.config, BOB), [])
        self.assertEqual(keys.view({}, OWNER), [])
        for who, action in [(BOB, "download"), (OWNER, "keyforge-export"), (OWNER, "download")]:
            with self.assertRaises(PermissionError):
                keys.download(self.lab.config, who, listing["id"], action, {}, JTI)
        self.lab.profile["enabled"] = False
        self.lab.save()
        self.assertEqual(keys.view(self.lab.config, OWNER), [])
        self.lab.profile["enabled"] = True
        self.lab.policy["networks"]["first"][OWNER] = ["network-admin"]
        self.lab.save()
        self.assertEqual(keys.view(self.lab.config, OWNER), [])

    def test_pinned_public_root_requires_membership_and_exact_pem(self):
        cert, _ = identity_files(self.lab.root, "issuer")
        public = Path(cert).read_bytes()
        authority = self.lab.root / "pki/authority"
        authority.mkdir(mode=0o700)
        path = authority / "ca.pem"
        path.write_bytes(public)
        path.chmod(0o600)
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(public.decode())).hexdigest()
        self.lab.config["roots"] = {"first": digest}
        root, = keys.view(self.lab.config, BOB)
        self.assertEqual(keys.download(self.lab.config, BOB, root["id"], "download", {}, JTI), ("root-ca.pem", public))
        self.assertEqual(keys.view(self.lab.config, "other"), [])
        with self.assertRaises(PermissionError):
            keys.download(self.lab.config, "other", root["id"], "download", {}, JTI)
        path.write_bytes(public + b"\n-----BEGIN PRIVATE KEY-----\n")
        with self.assertRaises(PermissionError):
            keys.download(self.lab.config, BOB, root["id"], "download", {}, JTI)
        path.unlink()
        path.symlink_to(cert)
        self.assertFalse(keys.view(self.lab.config, BOB)[0]["actions"])
        path.unlink()
        path.write_bytes(public)
        path.chmod(0o600)
        self.lab.config["roots"]["first"] = "0"*64
        self.assertFalse(keys.view(self.lab.config, BOB)[0]["actions"])

    @unittest.skipUnless(RUNTIME, "Set CELESTIA_TEST_RUNTIME to a production installation")
    def test_real_release_and_replay(self):
        self.lab.start(JTI)
        self.assertEqual(keys.view(self.lab.config, BOB), [])
        worker = self.lab.worker
        with self.assertRaises(ValueError):
            keys.view(dict(worker, uid=os.geteuid()+1), OWNER)
        listing = {item["section"]: item for item in keys.view(worker, OWNER)}
        vpn = listing["vpn"]["id"]
        leaf = listing["certificates"]["id"]

        def redeem(item, otp):
            return keys.download(worker, OWNER, item, "download", {"otp": otp}, JTI)

        with self.assertRaises(PermissionError):
            redeem(vpn, "000000")
        with self.assertRaises(PermissionError):
            keys.download(worker, OWNER, vpn, "download", {"otp": self.lab.issuer.code, "account": BOB}, JTI)
        name, result = redeem(vpn, self.lab.issuer.code)
        self.assertTrue(name.endswith(".conf") and hashlib.sha256(result).hexdigest() == self.lab.profile_digest)
        self.lab.issuer.replay = True
        with self.assertRaises(PermissionError):
            redeem(vpn, self.lab.issuer.code)
        self.lab.issuer.replay = False
        name, result = redeem(leaf, self.lab.issuer.code)
        self.assertTrue(name.endswith(".pem") and b"BEGIN CERTIFICATE" in result and b"PRIVATE KEY" not in result)
        self.assertFalse(any((self.lab.root / "outbox").iterdir()))
        self.assertFalse(any(self.lab.root.glob(".request-*")))
        self.lab.policy["networks"]["first"][OWNER] = ["network-admin"]
        self.lab.save()
        with self.assertRaises(PermissionError):
            redeem(vpn, self.lab.issuer.code)
        self.lab.cli("revoke", self.lab.issuance)
        self.assertEqual(keys.view(worker, OWNER)[0]["actions"], [])


if __name__ == "__main__":
    unittest.main()
