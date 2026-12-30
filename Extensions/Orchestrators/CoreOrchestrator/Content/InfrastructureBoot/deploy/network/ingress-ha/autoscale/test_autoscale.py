"""Loopback mTLS registry and gateway probes with synthetic ingress samples."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoscale
from observer import LoadServer
from server_registry import RegistryServer, write_json
from topology import Topology


SCOPE = dict(environment="development", deployment="testing")
POOL = dict(**SCOPE, region="fra", group="live", shard="core", workload_cluster="live-shared")
PEER = dict(kind="autoscaler", **POOL,
            base=[["a"], ["b"]], reserve=[["c", "green"]])
SERVICE = "novagatewayservice"


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path in {"/", "/hold"}:
            self.server.entered.set()
            if self.path == "/hold":
                self.server.release.wait(10)
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.server.slot)))
            self.end_headers()
            self.wfile.write(self.server.slot.encode())
            return
        self.send_response(200 if self.path == "/gateway/v1/status" else 404)
        for key, value in {"Gateway-Role": "shared", "Environment": "development", "Deployment": "testing",
                           "Shard": "core", "Workload-Cluster": POOL["workload_cluster"],
                           "Workload-Ready": self.server.writable}.items():
            self.send_header("X-Nova-" + key, value)
        self.send_header("X-Nova-Pressure", str(self.server.pressure))
        body = b'{"schema_version":1,"status":"ready"}'
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def certificate(root, name):
    key, cert = str(root/(name+".key")), str(root/(name+".crt"))
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN="+name, "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
                    "-addext", "basicConstraints=critical,CA:false", "-keyout", key, "-out", cert],
                   capture_output=True, check=True, timeout=5)
    return cert, key


class Fixture(unittest.TestCase):
    live = False

    def serve(self, server):
        self.enterContext(server)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return "https://127.0.0.1:" + str(server.server_port)

    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = int(time.time()) - 35 if self.live else 1000
        if not self.live:
            self.enterContext(patch("autoscale.time")).time.side_effect = lambda: self.now
        server_cert, server_key = certificate(root, "registry")
        agent_cert, agent_key = certificate(root, "agent")
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(agent_cert).read_text())).hexdigest()
        self.gateways = {}
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(server_cert, server_key)
        entries = []
        slots = ["a", "b", "c", "green"] + (["remote"] if self.live else [])
        for slot in slots:
            if self.live or not self.gateways:
                node = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
                node.writable, node.slot, node.pressure = "1", slot, 0
                node.entered, node.release = threading.Event(), threading.Event()
                node.socket = context.wrap_socket(node.socket, server_side=True)
                origin = self.serve(node)
            self.gateways[slot] = node
            public = f"https://{SERVICE}.sakuras-playtime.{slot}.satorus-laboratory.epicnova.net"
            entries.append(dict(service=SERVICE, id=slot, host_id=slot, name=slot, probe="gateway",
                                gateway=dict(role="shared", shard="core", workload_cluster=POOL["workload_cluster"]),
                                registry=dict(manager=slot if slot != "green" else "c", role="edge",
                                              site="iad" if slot == "remote" else "fra"),
                                route=dict(**SCOPE, upstream=origin, public_origin=public)))
        self.gateway = self.gateways["c"]
        self.lease = root/"lease.json"
        write_json(self.lease, dict(primary="p1", term=4, expires_at=self.now + 600))
        write_json(root/"instances.json", dict(schema_version=1, instances=entries))
        write_json(root/"registry.json", dict(**SCOPE, node="p1", state_dir=str(root), bootstrap_term=4,
                                             lease_file=str(self.lease)))
        with patch.dict(os.environ, SSL_CERT_FILE=server_cert, CELESTIA_STATUS_INSTANCES_FILE=str(root/"instances.json"),
                        CELESTIA_SERVER_REGISTRY_CONFIG=str(root/"registry.json")):
            self.topology = Topology(None, **SCOPE)
        self.registry = self.topology.registry
        self.registry.clock = lambda: self.now
        server = RegistryServer(self.registry, dict(address="127.0.0.1", port=0, ca_file=agent_cert,
                                cert=server_cert, key=server_key, peers={fingerprint: PEER}))
        self.cfg = dict(**POOL, registry=self.serve(server), enabled=True,
                        ca_file=server_cert, cert=agent_cert, key=agent_key, state_dir=str(root),
                        observers=[str(root/"left.json"), str(root/"right.json")],
                        policy=dict(up_samples=2, down_samples=3, cooldown_seconds=30))
        for index, slot in enumerate(s for s in slots if s != "green"):
            self.host(slot, "warm", boot_id=f"{index+1:032x}", version="1.0.0")
            self.host(slot, "activate")
        self.now += 35
        if self.live:
            self.registry.clock = time.time
        self.refresh()

    def refresh(self):
        for entry, upstream in self.topology.instances:
            self.topology.refresh(entry, upstream)

    def observe_remote(self):
        cert, key = certificate(self.root, "collector")
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(cert).read_text())).hexdigest()
        args = dict(address="127.0.0.1", port=0, telemetry_dir=str(self.root), peer_sha256=pin,
                    cert=self.cfg["ca_file"], key=str(self.root/"registry.key"), ca_file=cert)
        server = LoadServer(args)
        self.cfg["observer_client"] = dict(cert=cert, key=key, ca_file=self.cfg["ca_file"])
        self.cfg["observers"] = [self.serve(server)]
        return server, args

    def host(self, slot, action, **fields):
        row = next(r for r in self.registry.snapshot()["instances"] if r["id"] == slot)
        return self.registry.event(dict(kind="host", host=row["manager"], roles=["edge"]),
                                   {**row, "action": action, "term": 4, **fields})

    def change(self, action, slot="c"):
        view = self.registry.capacity(PEER)
        return dict(action=action, id=slot, generation=view["generation"], term=view["term"])

    def sample(self, forecast=0, *, db_unavailable=(), circuit_open=()):
        self.now += 2
        self.refresh()
        view = self.registry.capacity(PEER)
        for index, file in enumerate(self.cfg["observers"]):
            rows = []
            for key, target in view["targets"].items():
                eligible = target["state"] == "ready" and target["healthy"]
                ready = not index or key not in db_unavailable
                rows.append(dict(**POOL, id=key, active=0, limit=10, pressure_percent=0, eligible=eligible,
                                 workload_ready=ready, workload_eligible=eligible and ready and key not in circuit_open,
                                 forecast_active=forecast if index else 0))
            write_json(Path(file), dict(schema_version=1, observed=self.now, region="fra", targets=rows))
        return autoscale.tick(self.cfg)["result"]

    def routes(self):
        return {r["id"] for r in self.registry.eligibility()["instances"]}


class AutoscaleTests(Fixture):
    def test_authenticated_observer_forwards_only_fresh_load_fields(self):
        self.sample()
        snap = autoscale.private_json(self.cfg["observers"][0])
        snap["targets"][0]["debug"] = "filtered"
        snap.update(observed=int(time.time()), debug="filtered")
        write_json(self.root/"ingress.json", snap)
        server, args = self.observe_remote()
        with self.assertRaises(ValueError):
            LoadServer(args | {"address": "0.0.0.0"})
        data, = autoscale.collect(self.cfg)
        self.assertNotIn("debug", data)
        self.assertNotIn("debug", data["targets"][0])
        self.assertTrue(all(data["targets"][0][k] == v for k, v in POOL.items()))
        server.peer = "f"*64
        with self.assertRaises(ValueError):
            autoscale.collect(self.cfg)
        server.peer = args["peer_sha256"]
        write_json(self.root/"ingress.json", snap | {"observed": 1})
        with self.assertRaises(ValueError):
            autoscale.collect(self.cfg)

    def test_sustained_idle_park_cooldown_forecast_resume_and_replay(self):
        self.assertEqual(self.routes(), {"a", "b", "c"})
        self.assertEqual(self.sample(), "sampling")
        self.assertEqual(autoscale.tick(self.cfg)["result"], "duplicate")
        self.assertEqual(self.sample(), "sampling")
        self.assertEqual(self.sample(), "standby")
        self.assertEqual(self.routes(), {"a", "b"})
        stale = self.change("resume")
        self.assertEqual(self.sample(8), "cooldown")
        self.now += 30
        self.assertEqual(self.sample(8), "sampling")
        self.assertEqual(self.sample(8), "resume")
        self.assertEqual(self.routes(), {"a", "b", "c"})
        with self.assertRaises(ValueError):
            autoscale.Authority(self.cfg).call(stale)
        self.assertEqual(self.sample(), "hold")

    def test_first_party_permissions_lease_and_recheck(self):
        registry = self.registry
        for wrong in [dict(region="iad"), dict(shard="other"), dict(workload_cluster="other"),
                      dict(environment="production"), dict(deployment="release"),
                      dict(reserve=[["a"]]), dict(base=[["a"]])]:
            with self.assertRaises(ValueError):
                registry.capacity(PEER | wrong)
        change = self.change("standby")
        with self.assertRaises(PermissionError):
            registry.capacity({"kind": "operator"}, change)
        with self.assertRaises(ValueError):
            registry.capacity(PEER, change | {"id": "a"})
        with self.assertRaises(ValueError):
            registry.capacity(PEER, change | {"action": "kill"})
        with self.assertRaises(PermissionError):
            registry.event(PEER, dict(term=4, action="inspect", service=SERVICE, id="c"))
        self.gateway.writable = "0"
        with self.assertRaises(ValueError):
            autoscale.Authority(self.cfg).call(change)
        self.gateway.writable = "1"
        registry.capacity(PEER, change)
        self.gateway.writable = "0"
        with self.assertRaises(ValueError):
            autoscale.Authority(self.cfg).call(self.change("resume"))
        self.assertEqual(self.routes(), {"a", "b"})
        write_json(self.lease, dict(primary="p1", term=4, expires_at=self.now))
        with self.assertRaises(ValueError):
            autoscale.tick(self.cfg)

    def test_operator_offline_cannot_be_undone_and_missing_base_blocks_scale_in(self):
        row = self.host("b", "inspect")
        self.registry.event({"kind": "operator"}, {**row, "term": 4, "action": "offline"})
        with self.assertRaises(ValueError):
            self.registry.capacity(PEER, self.change("standby"))
        self.assertEqual(self.sample(), "no-healthy-reserve")
        self.assertEqual(self.routes(), {"a", "c"})

    def test_bad_base_can_wake_but_cannot_park_a_reserve(self):
        self.registry.capacity(PEER, self.change("standby"))
        row = self.host("b", "inspect")
        self.registry.event({"kind": "operator"}, {**row, "term": 4, "action": "offline"})
        self.assertEqual(self.sample(), "sampling")
        self.assertEqual(self.sample(), "resume")
        self.assertEqual(self.routes(), {"a", "c"})

    def test_db_failure_blocks_parking_and_only_a_writable_reserve_can_wake(self):
        self.assertEqual(self.sample(db_unavailable=["a"]), "no-healthy-reserve")
        self.assertEqual(self.sample(circuit_open=["b"]), "no-healthy-reserve")
        self.assertEqual(self.routes(), {"a", "b", "c"})
        self.registry.capacity(PEER, self.change("standby"))
        for _ in range(3):
            self.assertEqual(self.sample(db_unavailable=["a", "c"]), "no-healthy-reserve")
        self.assertEqual(self.routes(), {"a", "b"})
        self.assertEqual(self.sample(db_unavailable=["a"]), "resume")
        self.assertEqual(self.routes(), {"a", "b", "c"})

    def test_same_id_and_group_never_mix_environments_or_workload_clusters(self):
        self.sample()
        snap = autoscale.private_json(self.cfg["observers"][0])
        for key, value in [("environment", "production"), ("deployment", "release"),
                           ("shard", "wrong"), ("workload_cluster", None), ("workload_cluster", "other")]:
            with self.subTest(key=key):
                bad = [snap["targets"][0] | {key: value}, *snap["targets"][1:]]
                write_json(Path(self.cfg["observers"][0]), snap | {"targets": bad})
                with self.assertRaises(ValueError):
                    autoscale.tick(self.cfg)
                write_json(Path(self.cfg["observers"][0]), snap)
                with self.assertRaises(ValueError):
                    autoscale.tick(self.cfg | {key: value})
        del snap["targets"][0]["workload_ready"]
        write_json(Path(self.cfg["observers"][0]), snap)
        with self.assertRaises(KeyError):
            autoscale.tick(self.cfg)

    def test_file_backed_cluster_does_not_require_a_database_probe(self):
        self.registry.capacity(PEER, self.change("standby"))
        self.sample(8)
        samples = [autoscale.private_json(f) for f in self.cfg["observers"]]
        for sample in samples:
            for row in sample["targets"]:
                row.update(workload_cluster=None, workload_ready=True)
        view = self.registry.capacity(PEER) | {"workload_cluster": None}
        policy = autoscale.settings(self.cfg)
        _, action, slot = autoscale.pressure(self.cfg | {"workload_cluster": None}, view, samples, self.now, policy)
        self.assertEqual((action, slot), ("resume", "c"))

    def test_park_would_overload_the_remaining_pool(self):
        self.sample()
        left, right = [autoscale.private_json(f) for f in self.cfg["observers"]]
        for row in right["targets"]:
            if row["id"] == "c":
                row.update(limit=100, active=25)
        right["targets"].append(dict(id="other", region="iad", group="live", eligible=True))
        view = self.registry.capacity(PEER)
        _, _, result = autoscale.decide(self.cfg, view, [left, right], self.now, None)
        self.assertEqual(result, "hold")

    def test_slot_replaced_while_parked(self):
        self.registry.capacity(PEER, self.change("standby"))
        old = self.host("c", "inspect")
        self.host("green", "warm", boot_id="d"*32, version="1.1.0")
        with self.assertRaises(ValueError):
            self.registry.capacity(PEER)
        active = self.host("green", "activate", previous={**old, "due": self.now})
        self.host("c", "drain", active=active)
        self.host("c", "stop")
        self.assertEqual(self.routes(), {"a", "b", "green"})
        self.assertEqual(self.registry.capacity(PEER)["targets"]["green"]["tier"], "reserve")

    def test_bad_samples_and_scope_are_rejected(self):
        self.assertEqual(self.sample(), "sampling")
        snapshot = autoscale.private_json(self.cfg["observers"][0])
        for bad in [{"observed": self.now - 11}, {"observed": self.now + 1}, {"targets": []},
                    {"targets": snapshot["targets"] * 2}]:
            write_json(Path(self.cfg["observers"][0]), snapshot | bad)
            with self.assertRaises((ValueError, KeyError)):
                autoscale.tick(self.cfg)
        write_json(Path(self.cfg["observers"][0]), snapshot)
        with self.assertRaises(ValueError):
            autoscale.tick(self.cfg | {"environment": "production"})
        self.assertEqual(self.routes(), {"a", "b", "c"})
        self.assertEqual(autoscale.tick({"enabled": False})["result"], "disabled")


if __name__ == "__main__":
    unittest.main()
