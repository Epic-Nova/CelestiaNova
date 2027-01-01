"""Exercise the timer through real host staging and journals with simulated TLS peers."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fleet_bootstrap as boot
from celestia_release import ReleaseError, TestHmacSigner, sha256_file
from fleet_common import call, digest
import role_bundle


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        source = root / "source"
        for folder in ("Extensions", "Binaries", "bin"):
            (source / folder).mkdir(parents=True)
        (source / "bin/CelestiaNova").write_bytes(b"fixture")
        (source / "Extensions/dns.json").write_text(json.dumps(dict(id="dns", file="libDns.so",
                                                                   autostart=False, dependencies=[])))
        (source / "Binaries/libDns.so").write_bytes(b"library")
        (source / "profile").write_text('{"extensions":["dns"]}')
        self.out = root / "build"
        role_bundle.build(source, source / "profile", "net.dns", "1.0.0", self.out)
        signer = TestHmacSigner(b"unit-test-only")
        signer.sign(self.out / "release.json", self.out / "release.asc")
        self.root = root / "worker"
        self.cfg = dict(host="test-node", runtime="docker", root=str(self.root), cert="/cert", key="/key",
                        ca_file="/ca", keyring="/release.gpg", fingerprint="a"*40, image="sha256:" + "f"*64,
                        registry="https://packages.test", fleet_registry="https://registry.test",
                        host_token_file="/host.token", package_token_file="/package.token",
                        bootstrap=dict(primary="https://primary.test", site="west", rings=["third"],
                                       environment="production", deployment="release", roles={"dns": "net.dns"}))
        self.identity = dict(host="test-node", site="west", environment="production", deployment="release")
        sha = sha256_file(self.out / "package.zip")
        self.target = digest(["test-node", "dns", "net.dns", "stable", "1.0.0", sha])
        self.plan = dict(host="test-node", role="dns", packageId="net.dns", version="1.0.0", sha256=sha,
                         channel="stable", DownloadType="PackageServer", target=self.target,
                         released=int(time.time()), featureSeconds=7200)
        self.recipe = dict(self.identity, role="dns", packageId="net.dns", version="1.0.0", ring="third",
                           sha256=sha, target=self.target, runtime="docker", revision=3, term=2)
        self.response = dict(status="verified", valid_until=int(time.time())+290, recipe=self.recipe)
        self.primary = Mock(return_value=self.response)
        self.events = []
        self.ensure = Mock(side_effect=lambda cfg, recipe, guard: (guard(), self.events.append("cook")))
        self.runtime = Mock(root=self.root)
        self.runtime.stopped.return_value = False
        self.runtime.healthy.return_value = True
        self.runtime.start.side_effect = lambda candidate: self.events.append("start")
        for stub in (patch("fleet_bootstrap.call", self.primary), patch("fleet_host.call", self.request),
                     patch("fleet_host.Runtime", return_value=self.runtime),
                     patch("fleet_host.GpgPinnedVerifier", return_value=signer),
                     patch("fleet_host.acquire", self.download)):
            stub.start()
            self.addCleanup(stub.stop)

    def request(self, cfg, origin, path, *args, **kw):
        self.assertIs(kw["mutual"], True)
        if path.startswith("/v1/fleet/artifact/"):
            self.assertEqual(origin, self.cfg["registry"])
            self.assertEqual(path, "/v1/fleet/artifact/test-node/dns/v1/releases/net.dns/1.0.0")
            self.events.append("metadata")
            return {key: base64.b64encode((self.out / filename).read_bytes()).decode()
                    for key, filename in (("manifest", "release.json"), ("signature", "release.asc"))}
        self.assertEqual(origin, self.cfg["fleet_registry"])
        if path == "/v1/fleet/plan/test-node/dns":
            return dict(self.plan)
        self.assertEqual(path, "/v1/fleet/report/test-node/dns")
        self.events.append("report")
        return {"ok": True}

    def download(self, cfg, plan, target):
        self.assertEqual(plan, self.plan)
        self.events.append("download")
        shutil.copyfile(self.out / "package.zip", target)

    def run_pass(self):
        return boot.run(self.cfg, ensure=self.ensure)

    def test_verified_exact_package_before_prerequisites_then_idempotent_restart(self):
        self.assertEqual(self.run_pass(), {"status": "applied", "target": self.target})
        self.assertEqual(self.events, ["metadata", "download", "cook", "start", "report"])
        self.assertTrue((self.root / "journal/dns.json").is_file())
        for args, kwargs in self.primary.call_args_list:
            self.assertEqual(args[1:3], ("https://primary.test", "/v1/server-registry/enroll"))
            self.assertEqual(kwargs, {"mutual": True, "timeout": 8})
        self.assertEqual(self.primary.call_args_list[0].args[3], self.identity)
        self.assertEqual(self.primary.call_args.args[3], dict(self.identity, applied=self.target))
        self.run_pass()
        self.runtime.stopped.return_value = True
        self.run_pass()
        self.runtime.restart.assert_called_once()
        self.runtime.start.assert_called_once()
        self.ensure.assert_called_once()
        self.assertEqual(self.events.count("download"), 1)

    def test_empty_failed_and_expired_enrollment_never_contact_fleet(self):
        self.response.pop("recipe")
        self.assertEqual(self.run_pass(), {"status": "awaiting_recipe"})
        for changes in (dict(status="pending"), dict(valid_until=int(time.time())-1),
                        dict(valid_until=True), dict(valid_until=int(time.time())+1000)):
            with patch.dict(self.response, changes), self.assertRaises(PermissionError):
                self.run_pass()
        self.primary.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.run_pass()
        self.assertEqual(self.events, [])

    def test_local_and_remote_contracts_fail_closed(self):
        for changes in (dict(ring="internal"), dict(runtime="systemd"), dict(packageId="net.web"),
                        dict(term=False), dict(revision=0), dict(role="web"), dict(host="another"),
                        dict(site="east"), dict(deployment="beta"), dict(environment="staging"),
                        dict(version="../x"), dict(command="ignored"), dict(image="other")):
            with self.subTest(changes=changes), patch.dict(self.recipe, changes), self.assertRaises(PermissionError):
                self.run_pass()
        self.primary.assert_called()
        self.primary.reset_mock()
        for key in ("fleet_registry", "registry"):
            with patch.dict(self.cfg, {key:"http://unsafe.test"}), self.assertRaises(PermissionError):
                self.run_pass()
        self.primary.assert_not_called()
        self.assertEqual(self.events, [])

    def test_plan_must_agree_on_every_release_property_and_transport(self):
        for changes in (dict(DownloadType="CDN"), dict(DownloadType="GitHub"), dict(sha256="0"*64),
                        dict(packageId="net.web"), dict(version="1.0.1"), dict(channel="canary"),
                        dict(target="c"*64)):
            with self.subTest(changes=changes), patch.dict(self.plan, changes), self.assertRaises((PermissionError, RuntimeError)):
                self.run_pass()
        self.assertEqual(self.events, [])

    def test_bad_signature_or_archive_prevents_runtime_setup(self):
        signature = self.out / "release.asc"
        good = signature.read_bytes()
        signature.write_text("invalid")
        with self.assertRaises(ReleaseError):
            self.run_pass()
        self.assertNotIn("download", self.events)
        signature.write_bytes(good)
        (self.out / "package.zip").write_bytes(b"changed")
        with self.assertRaises(ReleaseError):
            self.run_pass()
        self.ensure.assert_not_called()
        self.runtime.start.assert_not_called()

    def test_revocation_during_download_fences_this_run_and_a_later_replay(self):
        withdrawn = dict(status="verified", valid_until=int(time.time())+200)
        self.primary.side_effect = [self.response, self.response, withdrawn]
        with self.assertRaises(PermissionError):
            self.run_pass()
        self.assertEqual(self.events, ["metadata", "download"])
        self.primary.side_effect = None
        with self.assertRaises(PermissionError):
            self.run_pass()
        self.recipe.update(revision=4)
        self.run_pass()
        self.ensure.assert_called_once()

    def test_stale_term_revision_and_rebinding_rejected_after_restart(self):
        self.run_pass()
        self.recipe.update(term=3)
        self.run_pass()
        for changes in (dict(term=2, revision=4), dict(revision=2), dict(sha256="b"*64)):
            with patch.dict(self.recipe, changes), self.assertRaises(PermissionError):
                self.run_pass()
        self.assertEqual(self.events.count("report"), 2)

    def test_plan_change_during_prerequisites_does_not_install_payload(self):
        self.ensure.side_effect = lambda *args: self.plan.update(version="1.0.1")
        with self.assertRaises(RuntimeError):
            self.run_pass()
        self.runtime.start.assert_not_called()
        self.assertEqual(list((self.root / "instances").iterdir()), [])

    def test_failed_install_retries_same_approval_without_marking_it_applied(self):
        self.ensure.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            self.run_pass()
        self.assertFalse(any("applied" in c.args[3] for c in self.primary.call_args_list))
        self.runtime.start.assert_not_called()
        self.ensure.side_effect = None
        self.run_pass()
        self.runtime.start.assert_called_once()

    def test_corrupt_fence_cannot_reset_approval_history(self):
        self.run_pass()
        (self.root / "journal/.bootstrap.state").write_text("null")
        with self.assertRaises(PermissionError):
            self.run_pass()
        self.assertEqual(self.events.count("report"), 1)

    def test_local_policy_revocation_while_fetching_prevents_install(self):
        edited = dict(self.cfg, bootstrap={})
        with patch("fleet_bootstrap.load", side_effect=[self.cfg]*4 + [edited]), self.assertRaises(PermissionError):
            boot.run(self.cfg, ensure=self.ensure, config_path=Path("/etc/celestia-fleet/identity.json"))
        self.assertEqual(self.events, ["metadata", "download"])
        self.ensure.assert_not_called()
        self.runtime.start.assert_not_called()

    @unittest.skipUnless(shutil.which("openssl"), "requires a temporary test certificate")
    def test_enrollment_mtls_dedicated_identity_no_token_or_redirect(self):
        requests = []
        status = 200

        class Enrollment(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                                 self.headers.get("Authorization"), bool(self.connection.getpeercert())))
                self.send_response(status)
                self.send_header("Location", "/other")
                self.end_headers()
                self.wfile.write(json.dumps(dict(status="verified", valid_until=int(time.time())+120)).encode())

            def log_message(self, *args):
                pass

        cert, key = [str(self.root.parent / f) for f in ("ca.pem", "key.pem")]
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", cert], check=True, capture_output=True, timeout=10)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        context.load_verify_locations(cert)
        context.verify_mode = ssl.CERT_REQUIRED
        server = ThreadingHTTPServer(("127.0.0.1", 0), Enrollment)
        self.addCleanup(server.server_close)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.cfg["bootstrap"].update(primary="https://127.0.0.1:" + str(server.server_port),
                                     tls=dict(cert=cert, key=key, ca_file=cert))
        with patch("fleet_bootstrap.call", call):
            self.assertEqual(self.run_pass(), {"status": "awaiting_recipe"})
            self.assertEqual(requests, [("/v1/server-registry/enroll", self.identity, None, True)])
            status = 302
            with self.assertRaises(RuntimeError):
                self.run_pass()
            self.assertEqual(len(requests), 2)
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
