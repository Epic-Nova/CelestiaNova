"""Private owner admissions use actual loopback TLS and an elected test registry."""
from contextlib import redirect_stderr
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import ssl
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import dashboard
import dashboard_servers as servers
import owner_dashboard
import test_mesh_control as mesh
import test_portal_backend as portal
from server_registry import API, RegistryServer, private_json, write_json
from test_mesh_control import identity_files, OWNER
from topology import Topology


class BrowserInventoryTests(unittest.TestCase):
    def test_owner_fixture_rechecks_real_gateway_grants_and_returns_persistent_rows(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, CELESTIA_DASHBOARD_FILE=work+"/ui.json"), \
                mesh.fixture() as (env, server, auth, _):
            root = Path(work)
            cfg = portal.sample(root)
            portal.owner_servers(cfg, server.control.registry)
            write_json(root / "ui.json", cfg)
            context = ssl.create_default_context(cafile=env["GATEWAY_MESH_CA_FILE"])
            context.load_cert_chain(env["GATEWAY_MESH_CERT_FILE"], env["GATEWAY_MESH_KEY_FILE"])

            def call(op, status=200, **args):
                conn = http.client.HTTPSConnection("127.0.0.1", server.server_port, context=context, timeout=4)
                try:
                    body = json.dumps(dict(action="dashboard", op=op, **args))
                    conn.request("POST", mesh.PATH, body, {"Content-Type": "application/json",
                                                         "Authorization": "Bearer " + mesh.TOKEN})
                    response = conn.getresponse()
                    self.assertEqual(response.status, status)
                    return json.loads(response.read())
                finally:
                    conn.close()

            def rows():
                return {row["id"]: row for row in call("view")["resources"]}

            initial = rows()
            self.assertIn("server:owner", initial)
            self.assertIn("server:new", initial)
            self.assertIn("git:novaverse", initial["storage:new"]["actions"][0]["fields"][1]["options"])
            for kind, command, fields in [
                    ("server", "server.add", dict(host="new-node", site="west", rings="first,third", fingerprint="")),
                    ("storage", "storage.add", dict(name="Website repo", source="git:novaverse"))]:
                approval = call("prepare", id=kind + ":new", command=command, inputs=fields)
                auth.claims["Roles"] = []
                call("confirm", 403, ticket=approval["ticket"])
                auth.claims["Roles"] = [mesh.ADMIN]
                self.assertEqual(set(initial), set(rows()))
                self.assertIn("message", call("confirm", ticket=approval["ticket"]))
                call("confirm", 409, ticket=approval["ticket"])
                updated = rows()
                self.assertEqual(len(updated), len(initial)+1)
                initial = updated
            self.assertIn("server:new-node", initial)
            self.assertTrue(any(row["name"] == "Website repo" for row in initial.values()))


class ServerTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.state = self.root / "dashboard"
        self.state.mkdir(mode=0o700)
        self.file = self.root / "dashboard-owner.json"
        identity_files(self.root, "issuer")
        identity_files(self.root, "primary")
        identity_files(self.root, "gateway")
        (self.root / "gateway.crt").rename(self.root / "gateway-client.pem")
        (self.root / "issuer.crt").rename(self.root / "gateway-ca.pem")
        self.config = dict(account=OWNER, auth_origin="https://auth.example.test", address="127.0.0.1",
                           packages={}, zones={})
        write_json(self.file, self.config)
        environment = patch.dict(os.environ, {"CELESTIA_SERVER_REGISTRY_CONFIG": str(self.state / "registry.json")},
                                 clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.acl = self.state / "dashboard.json"
        self.lease = self.state / "lease.json"
        self.record = self.state / "registry" / "servers.json"
        self.now = int(time.time())
        self.action = dict(host="west-one", site="west", rings="internal,first")
        self.report = dict(host="west-one", site="west", environment="production", deployment="release")
        self.start()

    def start(self):
        owner_dashboard.configure(self.file, self.state)
        write_json(self.lease, dict(primary="celestia", term=1, expires_at=self.now + 1800))
        registry = Topology(lambda: None, "production", "release").registry
        self.registry = registry
        self.registry.clock = lambda: self.now
        self.control = Mock(registry=registry)
        self.control.traffic.return_value = {"targets": []}
        self.ui = dashboard.Dashboard(self.acl)

    def call(self, operation="view", *, account=OWNER, session="session", **fields):
        request = dict(action="dashboard", op=operation, **fields)
        dashboard.validate(request)
        return self.ui.execute(self.control, {}, account, session, time.time() + 60, request)

    def rows(self):
        return {r["id"]: r for r in self.call()["resources"] if r["section"] == "servers"}

    def remote(self):
        return {a["label"]: a["value"] for a in self.rows()["server:west-one"]["attributes"]}

    def prepare(self, command="add", fields=None):
        return self.call("prepare", id="server:new" if command == "add" else "server:west-one",
                         command="server." + command, inputs=self.action if fields is None else fields)["ticket"]

    def submit(self, *args):
        return self.call("confirm", ticket=self.prepare(*args))

    def test_owner_can_plan_without_a_pin_or_listener_and_restart(self):
        self.assertNotIn("listener", self.registry.config)
        rows = self.rows()
        self.assertEqual(set(rows), {"server:new", "server:owner"})
        self.assertFalse(rows["server:owner"]["actions"])
        fields = rows["server:new"]["actions"][0]["fields"]
        self.assertEqual([x["id"] for x in fields], ["host", "site", "fingerprint", "rings"])
        self.assertFalse(fields[2]["required"])
        self.assertEqual(fields[-1]["widget"], "checklist")
        self.assertEqual(fields[-1]["options"], list(servers.RINGS))
        ticket = self.prepare()
        self.assertFalse(self.record.exists())
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=ticket, session="other")
        self.call("confirm", ticket=ticket)
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=ticket)
        self.assertEqual(stat.S_IMODE(self.record.stat().st_mode), 0o600)
        self.start()
        self.assertEqual(self.remote()["Enrollment"], "Pending")
        self.assertFalse(self.registry.approved_host("west-one", "west", "first"))
        self.assertFalse(self.registry.snapshot()["instances"])
        self.assertNotIn("Certificate SHA256", self.remote())
        with self.assertRaises(dashboard.BadInput):
            self.prepare()
        stale = self.prepare("remove", {})
        self.submit("rings", dict(rings="second,third"))
        self.assertEqual(self.remote()["Allowed rings"], "second,third")
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=stale)
        self.submit("remove", {})
        self.assertNotIn("server:west-one", self.rows())

    def test_invalid_identity_and_forged_grants_never_persist(self):
        for invalid in [dict(host=s) for s in ["new", "owner", "auto", "example.test", "X", "x"*48,
                        "10.0.0.1", "http://west", "server;bad"]] + [
                dict(site="../"), dict(site="a\nb"), dict(rings="unknown"), dict(rings="none"),
                dict(rings="third,third"), dict(fingerprint="a"*63), dict(fingerprint="B"*64),
                dict(address="https://localhost"), dict(roles=["admin"])]:
            with self.subTest(invalid=invalid), self.assertRaises((ValueError, dashboard.BadInput)):
                self.prepare("add", dict(self.action, **invalid))
        self.assertFalse(self.record.exists())
        ticket = self.prepare()
        acl = private_json(self.acl)
        grant = acl["operators"][OWNER]
        for key in ("packages", "servers"):
            grant[key] = False
            write_json(self.acl, acl)
            self.assertEqual(self.rows(), {})
            with self.assertRaises(dashboard.Conflict):
                self.call("confirm", ticket=ticket)
            with self.assertRaises(dashboard.Conflict):
                self.prepare()
            grant[key] = True
        grant["networks"] = ["internal"]
        write_json(self.acl, acl)
        with self.assertRaises(dashboard.BadInput):
            self.prepare()
        acl["operators"]["additional"] = dict(grant)
        write_json(self.acl, acl)
        self.assertFalse([r for r in self.call(account="additional")["resources"] if r["section"] == "servers"])
        self.assertFalse(self.record.exists())

    def test_conflict_after_expiry_and_private_file_guard(self):
        ticket = self.prepare()
        with patch.object(time, "monotonic", return_value=time.monotonic() + 31), self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=ticket)
        self.assertFalse(self.record.exists())
        self.submit()
        self.record.chmod(0o644)
        page = self.call()
        self.assertEqual(next(s for s in page["sections"] if s["id"] == "servers")["state"], "unavailable")
        self.assertNotIn("west-one", repr(page))
        with self.assertRaises(dashboard.Conflict):
            self.prepare()
        self.record.chmod(0o600)
        write_json(self.lease, dict(primary="celestia", term=1, expires_at=self.now))
        with self.assertRaises(OSError):
            self.call()
        with self.assertRaises(PermissionError):
            self.registry.approved_host("west-one", "west", "first")

    def activate(self):
        identity_files(self.root, "issuer")
        identity_files(self.root, "server-enrollment")
        for client in ("host", "other"):
            identity_files(self.root, client)
        (self.root / "issuer.crt").rename(self.root / "server-enrollment-ca.pem")
        for path in self.root.glob("server-enrollment*"):
            path.chmod(0o600)
        write_json(self.root / "server-enrollment.json", {"enabled": True})
        self.start()
        config = self.registry.config["listener"]
        config["port"] = 0
        server = RegistryServer(self.registry, config)
        self.addCleanup(server.server_close)
        self.port = server.server_port
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

    def pin(self, client):
        der = ssl.PEM_cert_to_DER_cert((self.root / (client + ".crt")).read_text())
        return hashlib.sha256(der).hexdigest()

    def request(self, client="host", path="enroll", body=None, method="POST"):
        context = ssl.create_default_context(cafile=str(self.root / "server-enrollment-ca.pem"))
        if client:
            context.load_cert_chain(self.root / (client + ".crt"), self.root / (client + ".key"))
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=context, timeout=3)
        try:
            conn.request(method, API + path, None if method == "GET" else json.dumps(self.report if body is None else body),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def recipe(self, *, runtime="docker", channel="stable"):
        package, version, digest = "net.epicnova.role.web", "1.2.3", "a" * 64
        parts = [self.report["host"], "web", package, channel, version, digest]
        return dict(role="web", packageId=package, version=version, sha256=digest, ring="internal",
                    runtime=runtime, target=hashlib.sha256(json.dumps(parts).encode()).hexdigest())

    def test_exact_recipe_requires_live_identity_and_matching_worker_report(self):
        self.activate()
        self.submit("add", dict(self.action, fingerprint=self.pin("host")))
        fields = self.recipe()
        with self.assertRaises(PermissionError):
            self.prepare("recipe", fields)
        self.assertNotIn("recipe", self.request()[1])
        for invalid in [dict(ring="third"), dict(role="../"), dict(version="latest"), dict(packageId="https://bad"),
                        dict(version="1.2.4"), dict(sha256="b"*64), dict(target="b"*64), dict(runtime="shell"),
                        dict(command="run"), dict(term="2"), dict(url="https://bad")]:
            with self.subTest(invalid=invalid), self.assertRaises(dashboard.BadInput):
                self.prepare("recipe", dict(fields, **invalid))
        ticket = self.prepare("recipe", fields)
        self.now += servers.FRESH
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=ticket)
        self.assertNotIn("recipe", self.request()[1])
        ticket = self.prepare("recipe", fields)
        self.assertNotIn("recipe", self.request()[1])
        self.call("confirm", ticket=ticket)
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=ticket)
        revision = private_json(self.record)["revision"]
        expected = dict(**self.report, **fields, term=1, revision=revision)
        self.assertEqual(self.request()[1]["recipe"], expected)
        self.assertEqual(self.remote()["Channel"], "stable")
        self.assertEqual(self.request("other")[0], 403)
        self.assertEqual(self.remote()["Recipe status"], "Awaiting worker")
        self.assertEqual(self.request(body=dict(self.report, applied="b"*64))[1]["recipe"], expected)
        self.assertEqual(self.remote()["Recipe status"], "Awaiting worker")
        self.assertEqual(self.request(body=dict(self.report, applied=fields["target"]))[1]["recipe"], expected)
        self.assertEqual(self.remote()["Recipe status"], "Reported healthy")
        self.now += 60
        self.assertEqual(self.request()[1]["recipe"], expected)
        self.assertEqual(self.remote()["Recipe status"], "Reported healthy")
        self.now += servers.FRESH - 60
        self.assertEqual(self.remote()["Enrollment"], "Verified")
        self.assertEqual(self.remote()["Recipe status"], "Awaiting worker")
        self.assertEqual(self.request()[1]["recipe"], expected)
        self.submit("clear", {})
        self.assertNotIn("recipe", self.request()[1])
        self.assertNotIn("Recipe status", self.remote())
        self.assertEqual(self.registry.eligibility()["instances"], [])

    def test_recipe_does_not_transfer_to_new_rings_cert_or_recreated_host(self):
        self.activate()
        self.submit("add", dict(self.action, fingerprint=self.pin("host")))
        self.request()
        fields = self.recipe(runtime="systemd", channel="canary")
        self.submit("recipe", fields)
        original = self.request()[1]["recipe"]
        self.assertEqual(original["runtime"], "systemd")
        self.assertEqual(self.remote()["Channel"], "canary")
        self.submit("rings", dict(rings="internal,third"))
        self.assertNotIn("recipe", self.request()[1])
        self.submit("recipe", fields)
        self.assertGreater(self.request()[1]["recipe"]["revision"], original["revision"])
        self.submit("pin", dict(fingerprint=self.pin("other")))
        self.assertEqual(self.request()[0], 403)
        self.assertNotIn("recipe", self.request("other")[1])
        self.submit("recipe", self.recipe(channel="beta"))
        self.assertEqual(self.remote()["Channel"], "beta")
        self.submit("remove", {})
        self.submit("add", dict(self.action, fingerprint=self.pin("other")))
        self.assertNotIn("recipe", self.request("other")[1])

    def test_pinned_mtls_is_required_and_only_confers_identity(self):
        self.activate()
        with self.assertRaises((ssl.SSLError, ConnectionError, http.client.RemoteDisconnected)):
            self.request(client=None)
        with self.assertRaises((ssl.SSLError, ConnectionError, http.client.RemoteDisconnected)):
            self.request(client="primary")  # Valid certificate, unrelated CA.
        self.assertEqual(self.request()[0], 403)
        self.submit()
        self.assertEqual(self.request()[0], 403)
        log = io.StringIO()
        with redirect_stderr(log):
            self.submit("pin", dict(fingerprint=self.pin("host")))
        self.assertNotIn(self.pin("host"), log.getvalue())
        with self.assertRaises(dashboard.BadInput):
            self.prepare("add", dict(self.action, host="east", fingerprint=self.pin("host")))
        self.assertEqual(self.request("other")[0], 403)  # Same trusted CA but wrong leaf.
        for key in self.report:
            self.assertEqual(self.request(body=dict(self.report, **{key: "wrong"}))[0], 403)
        self.assertNotEqual(self.request(body=dict(self.report, address="https://localhost"))[0], 200)
        self.assertEqual(self.remote()["Enrollment"], "Pending")
        stale = self.prepare("rings", dict(rings="third"))
        self.assertEqual(self.request(), (200, {"status": "verified", "valid_until": self.now + servers.FRESH}))
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=stale)
        self.assertEqual(self.remote()["Enrollment"], "Verified")
        self.assertTrue(self.registry.approved_host("west-one", "west", "first"))
        self.assertFalse(self.registry.approved_host("west-one", "west", "second"))
        self.assertFalse(self.registry.approved_host("west-one", "east", "first"))
        self.assertEqual(self.registry.eligibility()["instances"], [])
        self.assertNotIn("west-one", repr(self.registry.snapshot()))
        for path, method in [("event", "POST"), ("snapshot", "GET"), ("dns-inventory", "GET"), ("capacity", "GET")]:
            self.assertEqual(self.request(path=path, method=method)[0], 403)
        ticket = self.prepare("rings", dict(rings="third"))
        self.now += 60
        self.assertEqual(self.request()[0], 200)
        self.call("confirm", ticket=ticket)
        self.assertEqual(private_json(self.record)["servers"]["west-one"]["proof"]["at"], self.now)
        self.assertFalse(self.registry.approved_host("west-one", "west", "first"))
        self.assertTrue(self.registry.approved_host("west-one", "west", "third"))
        with patch.dict(self.registry.config["listener"], enrollment_ca="f"*64):
            self.assertFalse(self.registry.approved_host("west-one", "west", "third"))
            self.assertEqual(self.remote()["Enrollment"], "Pending")
        with patch.dict(self.registry.config, listener={}):
            self.assertFalse(self.registry.approved_host("west-one", "west", "third"))
        self.now += servers.FRESH
        self.assertEqual(self.remote()["Enrollment"], "Pending")
        self.assertFalse(self.registry.approved_host("west-one", "west", "third"))
        self.assertEqual(self.request()[0], 200)
        self.submit("pin", dict(fingerprint=self.pin("other")))
        self.assertEqual(self.remote()["Enrollment"], "Pending")
        self.assertEqual(self.request()[0], 403)
        self.assertEqual(self.request("other")[0], 200)
        self.submit("remove", {})
        self.assertEqual(self.request("other")[0], 403)


if __name__ == "__main__":
    unittest.main()
