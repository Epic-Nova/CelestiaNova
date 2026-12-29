"""Real mTLS traffic hook, application readiness, replica ACLs and host journaling."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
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
import uuid

KIT = Path(__file__).resolve().parents[1]
PRIMARY = KIT.parents[1] / "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia"
sys.path.insert(0, str(KIT))
sys.path.insert(0, str(PRIMARY))

from fleet_common import call, elected
from fleet_host import Host
from fleet_runtime import Runtime
from server_registry import RegistryServer, write_json
from topology import Topology


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/up" and self.server.ready else 503)
        self.end_headers()

    def log_message(self, *args):
        pass


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL required")
class FleetTraffic(unittest.TestCase):
    def serve(self, server):
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return "https://127.0.0.1:" + str(server.server_port)

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = self.root = Path(work.name)
        port_ca = root / "trusted.pem"
        self.clients, fps = {}, {}
        for peer in ("server", "manager", "replica", "other"):
            cert, key = root / (peer + ".crt"), root / (peer + ".key")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-days", "1", "-subj", "/CN=" + peer, "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", key, "-out", cert], check=True, capture_output=True, timeout=5)
            with port_ca.open("ab") as out:
                out.write(cert.read_bytes())
            self.clients[peer] = {"cert": str(cert), "key": str(key), "ca_file": str(port_ca)}
            fps[peer] = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        self.servers = []
        entries = []
        for slot in ("blue", "green"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Health)
            server.ready = True
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(**{"certfile": self.clients["server"]["cert"],
                                       "keyfile": self.clients["server"]["key"]})
            server.socket = context.wrap_socket(server.socket, server_side=True)
            self.servers.append(server)
            entries.append({"service": "auth-api", "id": slot, "host_id": slot, "name": slot, "probe": "auth",
                            "registry": {"manager": "server-a", "role": "web"},
                            "route": {"environment": "development", "deployment": "testing",
                                      "public_origin": f"https://auth-api.sakuras-playtime.{slot}.satorus-laboratory.epicnova.net",
                                      "upstream": self.serve(server)}})
        write_json(root / "inventory.json", {"schema_version": 1, "instances": entries})
        write_json(root / "config.json", {"node": "p1", "state_dir": str(root), "environment": "development",
                                          "deployment": "testing", "bootstrap_term": 4,
                                          "lease_file": str(root / "lease.json")})
        write_json(root / "lease.json", {"primary": "p1", "term": 4, "expires_at": int(time.time()) + 60})
        with patch.dict(os.environ, CELESTIA_STATUS_INSTANCES_FILE=str(root / "inventory.json"),
                        CELESTIA_SERVER_REGISTRY_CONFIG=str(root / "config.json"), SSL_CERT_FILE=str(port_ca)):
            self.topology = Topology(Mock(), "development", "testing")
        self.registry = self.topology.registry
        self.origin = self.serve(RegistryServer(self.registry, {
            **self.clients["server"], "address": "127.0.0.1", "port": 0,
            "peers": {fps["manager"]: {"kind": "host", "host": "server-a", "roles": ["web"]},
                      fps["replica"]: {"kind": "replica", "node": "p2"}}}))
        self.hook = root / "hook"
        self.hook.write_text('#!/bin/sh\nset -eu\ntest "$#" = 6\necho "$1 $5" >> "$(dirname "$0")/calls"\n')
        self.hook.chmod(0o700)
        self.cfg = {**self.clients["manager"], "root": str(root / "host"), "runtime": "docker", "host": "server-a",
                    "traffic_hook": str(self.hook), "traffic_registry": {
                        "origins": {"p1": self.origin}, "roles": {"web": {"service": "auth-api", "slots": ["blue", "green"]}}}}
        runtime = self.runtime = Runtime(self.cfg)
        runtime.start = Mock(side_effect=lambda item: item.update(handle=uuid.uuid4().hex))
        runtime.wait_ready = Mock()
        runtime.alive = runtime.healthy = Mock(return_value=True)
        runtime.stopped = Mock(return_value=False)
        runtime.stop = Mock()
        self.host = Host(self.cfg, runtime, Mock())
        self.plan = {"target": "one", "host": "server-a", "role": "web", "version": "1.0.0",
                     "sha256": "a" * 64, "packageId": "net.web", "featureSeconds": 7200, "released": int(time.time())}
        self.host.registry = Mock(return_value=self.plan)
        self.host.stage = Mock(side_effect=lambda plan: dict(plan, id=uuid.uuid4().hex))
        self.job = {"action": "reconcile", "role": "web", "host": "server-a"}
        self.cfg.update(lease_file=str(root / "lease.json"), primaries={"p1": self.origin})

    def targets(self):
        return [r["id"] for r in self.topology.routing_eligibility()["instances"]]

    def test_patch_switch_and_explicit_retirement(self):
        self.assertEqual(self.targets(), [])
        first = self.host.execute(self.job, Mock())["active"]
        self.assertEqual(self.targets(), ["blue"])
        self.assertIn("activate blue", (self.root / "calls").read_text())
        self.plan.update(version="1.0.1", target="two")
        second = self.host.execute(self.job, Mock())["active"]
        self.assertEqual(self.targets(), ["green"])
        self.assertNotEqual(first["routing"]["boot_id"], second["routing"]["boot_id"])
        self.assertNotIn("boot_id", json.dumps(self.topology.routing_eligibility()))
        self.assertNotIn("manager", json.dumps(self.topology.current))
        retire = dict(self.job, action="retire", old=first["id"])
        self.servers[1].ready = False
        with self.assertRaises(RuntimeError):
            self.host.execute(retire, Mock())
        self.runtime.stop.assert_not_called()
        self.servers[1].ready = True
        self.host.execute(retire, Mock())
        self.runtime.stop.assert_called_once()
        self.assertIn("drain blue", (self.root / "calls").read_text())
        self.assertEqual(self.registry.snapshot()["instances"][0]["state"], "empty")

    def test_failed_probe_rolls_back_without_authorizing_candidate(self):
        self.host.execute(self.job, Mock())
        self.plan.update(version="1.1.0", target="two")
        self.servers[1].ready = False
        with self.assertRaises(RuntimeError):
            self.host.execute(self.job, Mock())
        self.assertEqual(self.targets(), ["blue"])
        self.assertEqual(self.registry.snapshot()["instances"][1]["state"], "empty")
        self.runtime.stop.assert_called_once()
        self.servers[1].ready = True
        self.host.execute(self.job, Mock())
        rows = self.topology.routing_eligibility()["instances"]
        self.assertEqual([r["id"] for r in rows], ["blue", "green"])
        self.assertLess(rows[-1]["weight"], 100)

    def test_exclusive_local_lease(self):
        path = self.root / "lease.json"
        self.assertEqual(elected(self.cfg), ("p1", 4))
        with patch("fleet_common.call") as external:
            path.chmod(0o644)
            with self.assertRaises(PermissionError):
                elected(self.cfg)
            write_json(path, {"primary": "p1", "term": 4, "expires_at": 1})
            with self.assertRaises(RuntimeError):
                elected(self.cfg)
            path.unlink()
            with self.assertRaises(OSError):
                elected(self.cfg)
            external.assert_not_called()

    def test_active_shutdown_needs_operator_request_and_host_confirmation(self):
        active = self.host.execute(self.job, Mock())["active"]
        retire = dict(self.job, action="retire", old=active["id"])
        with self.assertRaises(PermissionError):
            self.host.execute(retire, Mock())
        self.runtime.stop.assert_not_called()
        row = self.registry.snapshot()["instances"][0]
        operator = {"kind": "operator"}
        offline = self.registry.event(operator, {**row, "action": "offline", "term": 4})
        self.registry.event(operator, {**offline, "action": "kill", "term": 4, "confirm": row["boot_id"]})
        self.assertEqual(self.targets(), [])
        with self.assertRaises(RuntimeError):
            self.host.execute(retire, Mock())
        self.assertEqual(self.registry.snapshot()["instances"][0]["state"], "retiring")
        self.runtime.stopped.return_value = True
        self.assertEqual(self.host.execute(retire, Mock()), {"retired": active["id"]})
        self.assertEqual(self.registry.snapshot()["instances"][0]["state"], "retired")
        with self.assertRaises(PermissionError):
            self.host.execute(self.job, Mock())

    def test_failed_restart_retries_same_boot_without_routing_during_warmup(self):
        first = self.host.execute(self.job, Mock())["active"]
        self.runtime.stopped.return_value = True
        self.runtime.restart = Mock(side_effect=[RuntimeError("test"), None])
        with self.assertRaisesRegex(RuntimeError, "test"):
            self.host.execute(self.job, Mock())
        self.assertEqual(self.targets(), [])
        warming = self.registry.snapshot()["instances"][0]
        restarted = self.host.execute(self.job, Mock())["active"]
        self.assertNotEqual(first["routing"]["boot_id"], restarted["routing"]["boot_id"])
        self.assertEqual(warming["boot_id"], restarted["routing"]["boot_id"])
        self.assertEqual(self.targets(), ["blue"])

    def test_transport_peer_pinning_for_replica_and_host(self):
        url = "/v1/server-registry/snapshot"
        snapshot = call(self.clients["replica"], self.origin, url, mutual=True)
        self.assertEqual(snapshot["term"], 4)
        self.assertEqual(snapshot["primary"], "p1")
        for peer in ("manager", "other"):
            with self.assertRaisesRegex(RuntimeError, "403"):
                call(self.clients[peer], self.origin, url, mutual=True)
        with self.assertRaises(OSError):
            call(self.clients["manager"], self.origin, url)
        for peer in ("replica", "other"):
            with self.assertRaisesRegex(RuntimeError, "403"):
                call(self.clients[peer], self.origin, "/v1/server-registry/event", {}, mutual=True)


if __name__ == "__main__":
    unittest.main()
