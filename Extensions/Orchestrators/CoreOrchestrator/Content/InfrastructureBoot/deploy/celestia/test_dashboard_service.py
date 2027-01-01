"""Loopback mTLS operator calls against the live Primary. Auth and DNS are simulated."""
import base64
from contextlib import ExitStack
import hashlib
import http.client
import json
import os
import ssl
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from dashboard_origin import Origin
from dashboard_sites import BLOCK
from server_registry import write_json
import test_mesh_control as mesh


SECOND = "c9ca2ec0-d329-48b6-a459-42a42108cd76"
BLUE = "mesh:auth-api:blue"
DOMAIN = "web.customer.test"
SITE = "site:" + DOMAIN


class DashboardServiceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.file = self.root / "dashboard.json"
        self.cfg = {
            "schema_version": 1,
            "networks": {
                "first": {"party": "first", "label": "Operator", "owner": "First company"},
                "third": {"party": "third", "label": "Customer", "owner": "Owner"},
                "partner": {"party": "second", "label": "Partner", "owner": "Other team"},
            },
            "operators": {
                mesh.OWNER: {"networks": ["first", "third"], "sites": ["third"]},
                SECOND: {"networks": ["partner"], "sites": ["partner", "third"]},
            },
            "sites": {"root": str(self.root / "sites"), "zones": {
                "customer.test": {"network": "third", "subdomains": True, "nameservers": ["ns.example.test"],
                                   "addresses": ["192.0.2.100"]},
                "partner.test": {"network": "partner", "nameservers": ["ns.example.test"],
                                  "addresses": ["192.0.2.101"]},
            }},
        }
        (self.root / "sites").mkdir(mode=0o700)
        write_json(self.file, self.cfg)
        with patch.dict(os.environ, CELESTIA_DASHBOARD_FILE=str(self.file)):
            mesh.ControlTests.setUp(self)
        self.acl["operators"][SECOND] = []
        write_json(Path(self.server.control.path), self.acl)

    def call(self, operation, status=200, **payload):
        return mesh.ControlTests.call(self, dict(action="dashboard", op=operation, **payload), status)

    def other(self):
        return patch.dict(self.auth.claims, sub=["authenticatable_id:" + SECOND, "account_id:" + SECOND])

    def propose(self, rid, command, status=200, **fields):
        return self.call("prepare", status, id=rid, command=command, inputs=fields)

    def apply(self, rid, command, **fields):
        preview = self.propose(rid, command, **fields)
        self.assertTrue(preview["preview"])
        return self.call("confirm", ticket=preview["ticket"])

    def test_scoped_networks_and_personal_tickets(self):
        owner = self.call("view")
        self.assertEqual({row["id"] for row in owner["networks"]}, {"first", "third"})
        self.assertEqual({row["id"] for row in owner["resources"]}, {BLUE, "onboarding:third"})
        self.assertNotIn("partner", json.dumps(owner))
        self.assertNotIn("green", json.dumps(owner))
        self.propose(BLUE, "weight", 400, weight="101")
        self.propose(BLUE, "weight", 400, weight="12", extra="injected")
        self.propose(BLUE, "kill", 403)
        self.propose("mesh:auth-api:green", "offline", 409)
        self.call("view", 400, account=SECOND)
        self.call("view", 409, cursor=100)
        one = self.propose(BLUE, "weight", weight="25")["ticket"]
        race = self.propose(BLUE, "weight", weight="88")["ticket"]
        with self.other():
            other = self.call("view")
            self.assertEqual({row["id"] for row in other["networks"]}, {"partner"})
            self.assertEqual([row["id"] for row in other["resources"]], ["onboarding:partner"])
            self.assertNotIn("customer.test", json.dumps(other))
            self.assertNotIn("auth-api", json.dumps(other))
            self.call("confirm", 409, ticket=one)
            self.propose(BLUE, "weight", 409, weight="90")
            mesh.ControlTests.call(self, {"action": "list"}, 403)
        with patch.dict(self.auth.claims, jti=SECOND):
            self.call("confirm", 409, ticket=one)
        with patch.dict(self.auth.claims, Roles=[]):
            self.call("confirm", 403, ticket=one)
        self.assertIn("25", self.call("confirm", ticket=one)["message"])
        self.call("confirm", 409, ticket=one)
        self.call("confirm", 409, ticket=race)
        self.assertEqual(mesh.ControlTests.call(self, {"action": "list"})["targets"][0]["weight"], 25)

    def test_string_or_mapping_cannot_grant_partial_network_access(self):
        for invalid in ({"networks": "firstprivate"}, {"networks": {"first": False}},
                        {"sites": "third"}, {"profiles": ["unlisted"]}):
            with self.subTest(invalid=invalid), patch.dict(self.cfg["operators"][mesh.OWNER], invalid):
                write_json(self.file, self.cfg)
                self.call("view", 403)

    def test_owner_mail_credential_bound_to_live_admin_session(self):
        self.cfg["networks"]["internal"] = dict(party="internal", label="Core")
        self.cfg["operators"][mesh.OWNER].update(networks=["internal"], management=True, mail=True,
                                                 owner_routes=True, packages=True)
        self.cfg["packages"] = {"stalwart": "sha256:" + 64*"d"}
        write_json(self.file, self.cfg)
        domain, secret = "mail.example.test", "X"*43
        rid = "managed:mail:" + domain
        view = {domain:dict(present=True, users=["alice"], revision="a"*64)}
        success = dict(message="Changed mailbox password.", credential=secret)
        with patch("dashboard.management", side_effect=[view, success]) as worker:
            proposal = self.propose(rid, "mail.user-password", user="alice")
            self.assertNotIn(secret, json.dumps(proposal))
            ticket = proposal["ticket"]
            with self.other():
                self.assertNotIn(domain, json.dumps(self.call("view")))
                self.propose(rid, "mail.user-password", 409, user="alice")
                self.call("confirm", 409, ticket=ticket)
            with patch.dict(self.auth.claims, jti=SECOND):
                self.call("confirm", 409, ticket=ticket)
            with patch.dict(self.auth.claims, Roles=[]):
                self.call("confirm", 403, ticket=ticket)
            worker.assert_called_once_with(mesh.OWNER, mail="view")
            self.assertEqual(self.call("confirm", ticket=ticket), success)
            self.call("confirm", 409, ticket=ticket)
            self.assertEqual(worker.call_count, 2)

    def test_revocation_and_lost_primary(self):
        ticket = self.propose(BLUE, "offline")["ticket"]
        self.cfg["operators"][mesh.OWNER]["networks"] = ["third"]
        write_json(self.file, self.cfg)
        self.call("confirm", 409, ticket=ticket)
        self.assertNotIn("auth-api", json.dumps(self.call("view")))
        self.cfg["operators"][mesh.OWNER]["networks"].append("first")
        write_json(self.file, self.cfg)
        ticket = self.propose(BLUE, "weight", weight="70")["ticket"]
        self.acl["operators"][mesh.OWNER][0]["actions"] = []
        write_json(Path(self.server.control.path), self.acl)
        self.call("confirm", 403, ticket=ticket)
        self.assertEqual(mesh.ControlTests.call(self, {"action": "list"})["targets"][0]["weight"], 100)
        ticket = self.propose("onboarding:third", "site.create", domain=DOMAIN, name="Customer")["ticket"]
        lease = Path(self.server.control.registry.config["lease_file"])
        write_json(lease, {"primary": "p2", "term": 3, "expires_at": int(time.time()) + 60})
        self.call("view", 503)
        self.call("confirm", 503, ticket=ticket)
        self.assertFalse((self.root / "sites" / DOMAIN).exists())

    def test_keyforge_root_authorization_and_revalidation(self):
        authority = self.root / "pki/authority"
        authority.mkdir(mode=0o700, parents=True)
        authority.parent.chmod(0o700)
        cert = Path(self.env["GATEWAY_MESH_CA_FILE"]).read_bytes()
        (authority / "ca.pem").write_bytes(cert)
        (authority / "ca.pem").chmod(0o600)
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.decode())).hexdigest()
        self.cfg["keys"] = dict(root=str(self.root), pki=str(authority.parent), roots={"first": digest})
        self.cfg["operators"][mesh.OWNER]["keys"] = True
        self.cfg["operators"][SECOND]["keys"] = True
        write_json(self.file, self.cfg)
        write_json(self.root / "policy.json", dict(networks={"first": {
            mesh.OWNER: ["network-admin"], SECOND: ["network-admin"]}}))
        item, = [r for r in self.call("view")["resources"] if r["section"] == "certificates"]
        self.assertNotIn("BEGIN CERTIFICATE", json.dumps(item))
        with self.other():
            self.assertNotIn("certificates", json.dumps(self.call("view")))
            self.call("download", 409, id=item["id"], command="download", inputs={})
        self.propose(item["id"], "download", 403)
        self.call("download", 400, id=item["id"], command="download", inputs={"path": "example"})
        result = self.call("download", id=item["id"], command="download", inputs={})
        self.assertEqual(result["filename"], "root-ca.pem")
        self.assertTrue(base64.b64decode(result["data"], validate=True) == cert)
        write_json(self.root / "policy.json", dict(networks={"first": {}}))
        self.call("download", 409, id=item["id"], command="download", inputs={})

    def stage(self, contents):
        for offset in range(0, len(contents), BLOCK):
            chunk = base64.b64encode(contents[offset:offset+BLOCK]).decode()
            result = self.call("upload", id=SITE, total=len(contents), offset=offset, data=chunk, format="html")
            self.assertEqual(result["offset"], min(len(contents), offset + BLOCK))
        digest = hashlib.sha256(contents).hexdigest()
        self.assertEqual(result["artifact"], digest)
        self.apply(SITE, "site.stage", artifact=digest)
        return digest

    @patch("dashboard_sites.verify")
    def test_end_to_end_release(self, dns):
        scope = ExitStack()
        self.addCleanup(scope.close)
        origin = scope.enter_context(Origin(self.file, port=0))
        runner = threading.Thread(target=origin.serve_forever, daemon=True)
        runner.start()
        scope.callback(runner.join)
        scope.callback(origin.shutdown)

        def fetch(status):
            client = http.client.HTTPConnection("127.0.0.1", origin.server_port, timeout=3)
            try:
                client.request("GET", "/", headers={"Host": DOMAIN})
                response = client.getresponse()
                self.assertEqual(response.status, status)
                return response.read()
            finally:
                client.close()

        self.apply("onboarding:third", "site.create", domain=DOMAIN, name="Customer")
        self.assertIn(SITE, {row["id"] for row in self.call("view")["resources"]})
        with self.other():
            self.assertNotIn(DOMAIN, json.dumps(self.call("view")))
            self.call("upload", 403, id=SITE, total=1, offset=0, format="html", data="YQ==")
        initial = b"<h1>One</h1>" + b" " * BLOCK
        first = self.stage(initial)
        self.propose(SITE, "site.publish", 403)
        self.apply(SITE, "site.verify")
        fetch(404)
        self.apply(SITE, "site.publish")
        self.assertEqual(fetch(200), initial)
        self.stage(b"<h1>Two</h1>")
        self.assertEqual(fetch(200), initial)
        self.apply(SITE, "site.publish")
        self.assertEqual(fetch(200), b"<h1>Two</h1>")
        self.apply(SITE, "site.rollback", release=first)
        self.assertEqual(fetch(200), initial)
        self.apply(SITE, "site.suspend")
        fetch(404)
        self.assertGreaterEqual(dns.call_count, 4)


if __name__ == "__main__":
    unittest.main()
