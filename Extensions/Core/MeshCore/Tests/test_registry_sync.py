"""Exercise the Linux worker against the production registry's mTLS endpoint."""
import hashlib
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SYNC = sys.argv.pop(1) if __name__ == "__main__" and len(sys.argv) > 1 else None
DEPLOY = Path(__file__).resolve().parents[3] / "Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia"
sys.path.insert(0, str(DEPLOY))
from server_registry import Registry, RegistryHandler, RegistryServer, private_json, write_json


@unittest.skipUnless(SYNC, "Build and run MeshCoreSync through CTest")
class RegistrySync(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        for name in ("p1", "p2"):
            (root / name).mkdir(mode=0o700)
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-days", "1", "-subj", "/CN=" + name, "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", root / (name + ".key"), "-out", root / (name + ".crt")],
                           capture_output=True, check=True, timeout=5)

        self.topology = SimpleNamespace(selection=("development", "testing"),
                                        instances=[({"service": "cdn", "id": "blue", "host_id": "west"}, None)])
        scope = {"environment": "development", "deployment": "testing"}
        self.lease = root / "lease.json"
        self.copy = root / "p2/replica.json"
        self.elect()
        primary_lease = root / "primary.json"
        write_json(primary_lease, {"primary": "p1", "term": 7, "expires_at": int(time.time()) + 60})
        self.primary = Registry(dict(scope, node="p1", bootstrap_term=7, state_dir=str(root / "p1"),
                                     lease_file=str(primary_lease)), self.topology)
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert((root / "p2.crt").read_text())).hexdigest()
        self.server = RegistryServer(self.primary, {
            "address": "127.0.0.1", "port": 0, "cert": str(root / "p1.crt"), "key": str(root / "p1.key"),
            "ca_file": str(root / "p2.crt"), "peers": {fingerprint: {"kind": "replica", "node": "p2"}}})
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.origin = f"https://127.0.0.1:{self.server.server_port}"
        self.cfg = dict(scope, node="p2", lease_file=str(self.lease), state_dir=str(root / "p2"),
                        origins={"p1": self.origin}, ca=str(root / "p1.crt"), certificate=str(root / "p2.crt"),
                        key=str(root / "p2.key"))
        self.registry = root / "registry.json"
        write_json(self.registry, self.cfg)

    def elect(self, primary="p1", term=7, ttl=10):
        write_json(self.lease, {"primary": primary, "term": term, "expires_at": int(time.time()) + ttl})

    def sync(self, expected, source="postgres", *, retry=False, **changes):
        config = self.root / "sync.json"
        write_json(config, {**self.cfg, **changes})
        command = [SYNC, config, source]
        if retry:
            command.append("retry")
        result = subprocess.run(command, check=True, timeout=8, stdout=subprocess.PIPE, text=True,
                                env=dict(os.environ, HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="",
                                         CELESTIA_SERVER_REGISTRY_CONFIG=str(self.registry)))
        self.assertEqual(result.stdout.strip(), expected)

    def test_replication_and_restart(self):
        self.sync("replica")
        data = private_json(self.copy)
        self.assertEqual(data["valid_until"], private_json(self.lease)["expires_at"])
        self.assertEqual(Registry(self.cfg, self.topology).snapshot(), data)
        self.assertEqual(data["instances"], self.primary.snapshot()["instances"])
        self.sync("replica")
        self.primary.commit_observations([(("cdn", "blue"), (7, 1), "healthy", "1.0.0", int(time.time()))])
        self.sync("replica")
        self.assertEqual(private_json(self.copy)["revision"], 2)
        with patch.object(self.primary, "snapshot", return_value=data):
            self.sync("unavailable")
        advanced = Registry(self.cfg, self.topology).snapshot()
        self.assertEqual(advanced["revision"], 2)
        with patch.object(self.primary, "snapshot", return_value={**advanced, "instances": data["instances"]}):
            self.sync("unavailable")
        self.assertEqual(private_json(self.copy), advanced)
        self.copy.unlink()
        with patch.object(self.primary, "snapshot", return_value=data):
            self.sync("unavailable")
        self.assertFalse(self.copy.exists(), "accepted.json must protect against replay after restart")

    @unittest.skipUnless(os.geteuid() and all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")),
                         "Use a non-root account and add the PostgreSQL tools to PATH")
    def test_confirmed_handoff_with_postgres(self):
        # Exercise the actual lease clock, the TLS listener and the native client.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Content/RegistryLease"))
        try:
            from test_postgres import PostgreSQLTest
        finally:
            sys.path.pop(0)
        db = PostgreSQLTest("test_leadership")
        self.addCleanup(db.doCleanups)
        db.setUp()
        db.sql("UPDATE mesh_lease.member SET node = CASE WHEN node='a' THEN 'p1' ELSE 'p2' END "
               "WHERE node IN ('a','b')")
        first = db.tick("p1", override={"user": "mesh_a"})
        self.assertEqual(first["primary"], "p1")
        self.assertEqual(db.tick("p2", override={"user": "mesh_b"})["primary"], "p1")
        self.primary.config.update(bootstrap_term=first["term"], lease_file=str(db.root / "p1.json"))
        self.cfg["lease_file"] = str(db.root / "p2.json")
        write_json(self.registry, self.cfg)
        self.primary.commit_observations([(("cdn", "blue"), (first["term"], 1), "healthy",
                                           "1.0.0", int(time.time()))])
        self.sync("replica")
        second = Registry(self.cfg, self.topology)
        old = second.snapshot()
        self.assertEqual(old["instances"][0]["health"], "healthy")
        self.assertEqual(old["revision"], 2)

        # Stop renewing the first writer. The local safety margin expires before
        # PostgreSQL may reassign the lease, even with no new messages to p1.
        until = int(db.sql("SELECT expires_at FROM mesh_lease.authority"))
        self.assertLessEqual(until, time.time() + 16)
        time.sleep(max(0, until - time.time() + 0.1))
        with self.assertRaises(PermissionError):
            self.primary.snapshot(primary=True)
        elected = db.tick("p2", override={"user": "mesh_b"})
        self.assertEqual((elected["primary"], elected["term"]), ("p2", first["term"] + 1))
        self.sync("primary")
        with self.assertRaises(FileNotFoundError):
            second.snapshot(primary=True)
        approval = dict(term=old["term"], revision=old["revision"], to="p2", next_term=elected["term"])
        approval["from"] = old["primary"]
        handoff = self.root / "p2/handoff.json"
        write_json(handoff, {**approval, "revision": old["revision"] - 1})
        with self.assertRaises(ValueError):
            second.snapshot(primary=True)
        write_json(handoff, approval)
        new = second.snapshot(primary=True)
        self.assertEqual((new["term"], new["primary"], new["revision"]), (2, "p2", 3))
        self.assertEqual(new["instances"][0]["health"], "unknown")
        self.assertEqual(db.tick("p1", override={"user": "mesh_a"})["primary"], "p2")
        with self.assertRaises(PermissionError):
            self.primary.snapshot(primary=True)
        second.commit_observations([(("cdn", "blue"), (2, 1), "healthy", "1.0.0", int(time.time()))])
        self.assertEqual(second.snapshot()["instances"][0]["health"], "healthy")

    def test_worker_retries_after_temporary_outage(self):
        data = self.primary.snapshot()
        with patch.object(self.primary, "snapshot", side_effect=[PermissionError(), data]) as request:
            self.sync("replica", retry=True)
            self.assertEqual(request.call_count, 2)
        self.assertEqual(private_json(self.copy)["instances"], data["instances"])

    def test_term_safety_and_source_selection(self):
        self.sync("invalid", source="")
        self.elect("p2")
        with patch.object(self.primary, "snapshot") as request:
            self.sync("primary", origins={"p2": self.origin})
            self.elect(ttl=-1)
            self.sync("unavailable")
            self.elect("unknown")
            self.sync("unavailable")
            request.assert_not_called()
        self.elect()
        data = self.primary.snapshot()

        def fenced(primary):
            self.elect("p2", 8)
            return data

        with patch.object(self.primary, "snapshot", side_effect=fenced):
            self.sync("unavailable")
        self.assertFalse(self.copy.exists())
        self.assertEqual(private_json(self.lease)["term"], 8)
        self.lease.unlink()
        self.sync("replica", source="heartbeat")
        self.assertFalse(self.lease.exists(), "Only a heartbeat lease is removed at shutdown")

    def test_reject_invalid_responses(self):
        data = self.primary.snapshot()
        for change in ({"environment": "staging"}, {"deployment": "release"}, {"primary": "p2"}, {"term": 8},
                       {"term": True}, {"revision": 0}, {"revision": 1.1}, {"schema_version": 2},
                       {"valid_until": int(time.time())}, {"valid_until": int(time.time()) + 60},
                       {"instances": [{}] * 129}, {"instances": data["instances"] * 2},
                       {"instances": [{"service": "cdn", "id": "blue", "instance_revision": 2}]},
                       {"instances": [{**data["instances"][0], "version": "x" * (256 * 1024)}]}):
            with self.subTest(field=next(iter(change))), patch.object(self.primary, "snapshot", return_value={**data, **change}):
                self.sync("unavailable")
                self.assertFalse(self.copy.exists())

    def test_redirect_is_never_followed(self):
        requests = []

        def redirect(handler):
            requests.append(handler.path)
            handler.send_response(302)
            handler.send_header("Location", self.origin + "/redirected")
            handler.end_headers()

        with patch.object(RegistryHandler, "do_GET", redirect):
            self.sync("unavailable")
        self.assertEqual(requests, ["/v1/server-registry/snapshot"])

    def test_tls_and_configuration(self):
        for origin in ("http://127.0.0.1", self.origin + "/", "https://user@localhost", self.origin + "?x=1"):
            self.sync("invalid", origins={"p1": origin})
        self.sync("unavailable", ca=self.cfg["certificate"])
        self.sync("unavailable", origins={"p1": self.origin.replace("127.0.0.1", "localhost")})
        self.sync("invalid", deployment="beta")
        self.registry.chmod(0o644)
        self.sync("invalid")
        self.registry.chmod(0o600)
        self.lease.chmod(0o644)
        self.sync("unavailable")
        self.lease.chmod(0o600)
        linked = self.root / "linked.pem"
        linked.symlink_to(self.cfg["key"])
        self.sync("unavailable", key=str(linked))
        self.server.peers.clear()
        self.sync("unavailable")
        (self.root / "p2").chmod(0o755)
        self.sync("invalid")
        self.assertFalse(self.copy.exists())


if __name__ == "__main__":
    unittest.main()
