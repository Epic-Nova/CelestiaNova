"""Loopback-only fixture: real TLS, registry and operator transactions, simulated Auth."""
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from mesh_control import ADMIN, AUTH_HEADER, AUTH_OPERATION, PATH, serve_control
from server_registry import BoundedHTTPServer, Registry, write_json
from test_server_registry import HOST, OPERATOR, instance
from topology import Topology

OWNER = "255d89a9-1256-4491-b4fd-d708660e2bd0"
TOKEN = "fixture.operator.signature"
CLAIMS = {
    "sub": ["authenticatable_id:" + OWNER, "account_id:" + OWNER],
    "token_use": "operator_account", "client_id": "celestia-native",
    "aud": ["com.epicnova.operator"], "Scopes": ["operator.network.access"],
    "Roles": [ADMIN], "jti": "b1445e44-022e-46a9-8e41-a651d48cb997",
}


class Auth(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if (self.path != "/api/v1/authentication/validate" or self.headers.get(AUTH_HEADER) != AUTH_OPERATION
                or self.headers.get("Authorization") != "Bearer " + TOKEN
                or body != b"{}"):
            self.send_error(401)
            return
        body = json.dumps({"valid": True, "payload": self.server.claims}).encode()
        self.send_response(200)
        self.send_header(AUTH_HEADER, AUTH_OPERATION)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def identity_files(root, name):
    key, cert = str(root / (name + ".key")), str(root / (name + ".crt"))
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=" + name,
                    "-addext", "subjectAltName=IP:127.0.0.1,DNS:gateway.example.test" if name == "gateway" else "subjectAltName=IP:127.0.0.1", "-days", "1",
                    "-addext", "basicConstraints=critical,CA:TRUE" if name == "issuer" else "basicConstraints=critical,CA:FALSE",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign" if name == "issuer" else "keyUsage=critical,digitalSignature",
                    *(["-CA", str(root / "issuer.crt"), "-CAkey", str(root / "issuer.key")] if name != "issuer" else []),
                    "-keyout", key, "-out", cert], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=5)
    return cert, key


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        root = Path(work)
        issuer, _ = identity_files(root, "issuer")
        origin, origin_key = identity_files(root, "origin")
        gateway, key = identity_files(root, "gateway")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(origin, origin_key)
        auth = stack.enter_context(BoundedHTTPServer(("127.0.0.1", 0), Auth, tls))
        auth.claims = dict(CLAIMS, exp=int(time.time()) + 300)
        worker = threading.Thread(target=auth.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join)
        stack.callback(auth.shutdown)
        inventory, lease = root / "inventory.json", root / "lease.json"
        write_json(inventory, {"schema_version": 1, "instances": [instance("blue"), instance("green")]})
        write_json(lease, {"primary": "p1", "term": 2, "expires_at": int(time.time()) + 600})
        with patch.dict(os.environ, CELESTIA_STATUS_INSTANCES_FILE=str(inventory),
                        CELESTIA_SERVER_REGISTRY_CONFIG=""):
            topology = Topology(lambda: None, "development", "testing")
        topology.observe_instance = lambda *args: "1.0.0"
        registry = Registry({"node": "p1", "environment": "development", "deployment": "testing",
                             "state_dir": work, "lease_file": str(lease), "bootstrap_term": 2}, topology)
        for row in registry.snapshot()["instances"]:
            msg = {"action": "warm", "id": row["id"], "version": "1.0.0", "role": "web",
                   "service": "auth-api", "term": 2, "instance_revision": 1,
                   "boot_id": ("b" if row["id"] == "blue" else "c") * 32}
            warm = registry.event(HOST, msg)
            registry.event(HOST, dict(msg, action="activate", instance_revision=warm["instance_revision"]))
        path = root / "operator.json"
        pin = sha256(ssl.PEM_cert_to_DER_cert(Path(gateway).read_text())).hexdigest()
        config = {"schema_version": 1, "environment": "development", "deployment": "testing",
                  "auth_origin": "https://127.0.0.1:" + str(auth.server_port), "auth_ca_file": issuer,
                  "gateway_fingerprints": [pin],
                  "operators": {OWNER: [{"service": "auth-api", "id": "blue", "network": "first",
                                         "actions": ["offline", "restore", "weight"]}]},
                  "listener": {"address": "127.0.0.1", "port": 0, "cert": origin, "key": origin_key, "ca_file": issuer}}
        write_json(path, config)
        with patch.dict(os.environ, CELESTIA_MESH_CONTROL_FILE=str(path)):
            server = stack.enter_context(serve_control(registry))
        env = {"GATEWAY_MESH_CONTROL_URL": "https://127.0.0.1:" + str(server.server_port) + PATH,
               "GATEWAY_MESH_CA_FILE": issuer, "GATEWAY_MESH_CERT_FILE": gateway, "GATEWAY_MESH_KEY_FILE": key}
        yield env, server, auth, config


class ControlTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.env, self.server, self.auth, self.acl = stack.enter_context(fixture())
        self.tls = ssl.create_default_context(cafile=self.env["GATEWAY_MESH_CA_FILE"])
        self.tls.load_cert_chain(self.env["GATEWAY_MESH_CERT_FILE"], self.env["GATEWAY_MESH_KEY_FILE"])

    def call(self, body, expected=200, token=TOKEN, path=PATH):
        conn = http.client.HTTPSConnection("127.0.0.1", self.server.server_port, timeout=3, context=self.tls)
        try:
            conn.request("POST", path, body if isinstance(body, str) else json.dumps(body),
                         {"Content-Type": "application/json", "Authorization": "Bearer " + token})
            reply = conn.getresponse()
            self.assertEqual(expected, reply.status)
            return json.loads(reply.read())
        finally:
            conn.close()

    def prepare(self, operation, **options):
        listing = self.call({"action": "list"})
        self.assertEqual(len(listing["targets"]), 1)
        self.assertNotIn("boot_id", listing["targets"][0])
        return {"action": "prepare", "term": listing["term"], "operation": operation,
                "service": "auth-api", "id": "blue", "instance_revision": listing["targets"][0]["instance_revision"],
                **options}

    def test_match_gateway_bearer_size_limit(self):
        token = TOKEN.ljust(7793, "a")
        for value, expected in ((token, 200), (token + "x", 403)):
            # Auth would accept both sizes. The control listener must reject the second.
            with patch.object(sys.modules[__name__], "TOKEN", value):
                self.call({"action": "list"}, expected, token=value)

    def test_apply_and_replay(self):
        for op, args in [("weight", {"weight": 20}), ("offline", {}), ("restore", {})]:
            command = self.prepare(op, **args)
            preview = self.call(command)
            self.assertEqual(preview["proposal"], command)
            confirm = {"action": "confirm", "ticket": preview["ticket"]}
            applied = self.call(confirm)
            self.assertEqual(applied["applied"], op)
            self.assertEqual(applied["weight"], 20)
            self.assertEqual(applied["state"], "offline" if op == "offline" else "ready")
            self.call(confirm, 409)
            self.call(command, 409)

    def test_auth_acl_and_session_are_rechecked(self):
        preview = self.call(self.prepare("offline"))
        confirm = {"action": "confirm", "ticket": preview["ticket"]}
        for stale in ({"exp": 1}, {"client_id": "other"}, {"Roles": []}, {"token_use": "service"},
                      {"aud": ["wrong"]}, {"Scopes": ["different"]}):
            with patch.dict(self.auth.claims, stale):
                self.call(confirm, 403)
        with patch.dict(self.auth.claims, {"jti": OWNER}):
            self.call(confirm, 409)
        self.acl["operators"][OWNER][0]["actions"] = []
        write_json(Path(self.server.control.path), self.acl)
        self.call(confirm, 403)
        self.assertEqual(self.call({"action": "list"})["targets"][0]["state"], "ready")
        self.acl["gateway_fingerprints"] = ["0" * 64]
        write_json(Path(self.server.control.path), self.acl)
        self.call({"action": "list"}, 403)

    def test_rejects_bad_payload_wrong_target_and_wrong_peer(self):
        cmd = self.prepare("offline")
        self.call(dict(cmd, id="green"), 403)
        self.call(dict(cmd, operation="kill"), 403)
        self.call(dict(cmd, operation="exec"), 403)
        self.call(dict(cmd, shell=True), 400)
        for bad in (False, 0, 101, 2.5):
            self.call(dict(cmd, operation="weight", weight=bad), 400)
        self.call('{"action":"list","action":"list"}', 400)
        self.call({"action": "list"}, 403, token="invalid.access.token")
        self.call({"action": "list"}, 403, path="/v1/server-registry/event")
        self.tls = ssl.create_default_context(cafile=self.env["GATEWAY_MESH_CA_FILE"])
        with self.assertRaises((OSError, http.client.HTTPException)):
            self.call({"action": "list"})

    def test_expired_ticket_loss_of_spare_and_election(self):
        registry = self.server.control.registry
        cmd = self.prepare("offline")
        ticket = self.call(cmd)["ticket"]
        expiry, *record = self.server.control.tickets[ticket]
        self.server.control.tickets[ticket] = (expiry - 60, *record)
        self.call({"action": "confirm", "ticket": ticket}, 409)
        ticket = self.call(cmd)["ticket"]
        green = registry.snapshot()["instances"][1]
        registry.event(OPERATOR, dict(green, action="offline", term=2))
        self.call({"action": "confirm", "ticket": ticket}, 409)
        self.call(cmd, 409)
        write_json(Path(registry.config["lease_file"]), {"primary": "p2", "term": 3, "expires_at": int(time.time()) + 60})
        self.call({"action": "list"}, 503)

    def test_scoped_networks_never_authorize_operator_calls(self):
        path = Path(self.acl["listener"]["cert"]).with_name("network-directory.json")
        current = dict(id="dev", name="Dev", party="first", environment="development", deployment="testing",
                       shard="infra.auth-api", gateway="https://dev.network.epicnova.net", permissions=["studio.read"])
        partner = dict(current, id="partner", name="Studio", party="second", gateway="https://studio.network.epicnova.net")
        third = dict(partner, id="agency", party="third", gateway="https://agency.network.epicnova.net", permissions=[])
        doc = dict(local="dev", networks=[current, partner, third], schema=2)
        write_json(path, doc)
        listing = dict(action="dashboard", op="networks")
        probe = dict(listing, op="network-check")
        self.call(listing, 403)
        self.call(dict(listing, gateway=partner["gateway"]), 400)
        claims = self.auth.claims
        claims.update(client_id=OWNER, token_use="portal_account", Scopes=["portal.network.read"],
                      aud=["com.epicnova.portal"], Permissions=[], Roles=[])
        self.assertEqual(len(self.call(listing)["networks"]), 1)
        self.call({"action":"list"}, 403)
        self.call(probe, 403)
        claims["Permissions"] = ["studio.read", "com.epicnova.permissions.environments.development",
                                 "com.epicnova.permissions.deployments.testing", "com.epicnova.permissions.shards.infra.auth-api"]
        result = self.call(listing)
        self.assertEqual([row["id"] for row in result["networks"]], ["dev","partner"])
        self.assertNotIn("permissions", str(result))
        claims["Roles"] = [ADMIN]
        self.assertEqual(len(self.call(listing)["networks"]), 3)
        self.call({"action":"list"}, 403)
        claims.update(parent_jti=OWNER, Environment="development", Deployment="testing",
                      Shard="infra.auth-api", Network="partner")
        self.call(probe, 403)
        claims["Network"] = "dev"
        self.assertEqual(self.call(probe)["active"]["id"],"dev")
        self.call(listing, 403)
        claims["Roles"] = []
        claims["Permissions"].remove("studio.read")
        self.call(probe, 403)
        claims["Roles"] = [ADMIN]
        claims["Deployment"] = "release"
        self.call(probe, 403)
        write_json(path, dict(doc, networks=[current, dict(partner, gateway="https://outside.test")]))
        self.call(probe, 503)

if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        with fixture() as (env, server, auth, acl):
            print(json.dumps({"env": env, "bearer": TOKEN}), flush=True)
            sys.stdin.readline()
    else:
        unittest.main()
