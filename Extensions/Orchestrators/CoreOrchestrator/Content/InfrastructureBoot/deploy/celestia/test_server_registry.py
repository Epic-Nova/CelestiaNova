"""Registry invariants, no network resources or deployment credentials required."""
import datetime as dt
import http.client
import hashlib
import json
import socket
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from daemon import StatusServer, StatusHandler, native_command, observe_native
from server_registry import Registry, RegistryHandler, private_json, serve_registry, write_json
from topology import Topology


HOST = {"kind": "host", "host": "server-a", "roles": ["web"]}
OPERATOR = {"kind": "operator"}


def instance(key):
    return {"service": "auth-api", "id": key, "host_id": key, "probe": "auth", "name": key,
            "registry": {"manager": "server-a", "role": "web", "site": "west"},
            "route": {"environment": "development", "deployment": "testing",
                      "public_origin": f"https://auth-api.sakuras-playtime.{key}.satorus-laboratory.epicnova.net",
                      "upstream": f"https://{key}.example.test"}}


class RegistryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.inventory = self.root / "inventory.json"
        self.inventory.write_text(json.dumps({"schema_version": 1, "instances": [instance("blue"), instance("green")]}))
        self.lease = self.root / "lease.json"
        self.clock = Mock(return_value=1000)
        self.elect("p1", 7)
        self.t = self.topology("p1")
        self.r = self.t.registry

    def elect(self, primary, term):
        write_json(self.lease, {"primary": primary, "term": term, "expires_at": self.clock() + 60})

    def topology(self, node):
        directory = self.root / node
        directory.mkdir(mode=0o700, exist_ok=True)
        config = directory / "config.json"
        write_json(config, {"node": node, "environment": "development", "deployment": "testing",
                           "state_dir": str(directory), "lease_file": str(self.lease), "bootstrap_term": 7})
        with patch.dict(os.environ, CELESTIA_STATUS_INSTANCES_FILE=str(self.inventory),
                        CELESTIA_SERVER_REGISTRY_CONFIG=str(config)):
            result = Topology(Mock(), "development", "testing")
        result.registry.clock = self.clock
        result.observe = Mock(return_value="1.0.0")
        return result

    def event(self, row, action, actor=HOST, **extra):
        data = dict(service="auth-api", role="web", id=row["id"], term=7, action=action,
                    boot_id=row["boot_id"], instance_revision=row["instance_revision"])
        return self.r.event(actor, {**data, **extra})

    def first(self):
        blue = self.r.snapshot()["instances"][0]
        pending = self.event(blue, "warm", boot_id="a" * 32, version="1.0.0")
        self.assertEqual(self.t.routing_eligibility()["instances"], [])
        return self.event(pending, "activate")

    def test_dns_preview_requires_an_authorized_reader_on_the_primary(self):
        blue = self.first()
        request = Mock(command="GET", path="/v1/server-registry/dns-inventory")
        request.connection.getpeercert.return_value = b"certificate"
        request.server.registry = self.r
        fingerprint = hashlib.sha256(b"certificate").hexdigest()
        for kind in ("host", "replica", "unknown"):
            request.server.peers = {fingerprint: {"kind": kind}}
            with self.assertRaises(PermissionError):
                RegistryHandler.request_data(request)
        request.server.peers = {fingerprint: {"kind": "dns-reader"}}
        preview = RegistryHandler.request_data(request)
        self.assertEqual(preview["instances"], [{
            "service": "auth-api", "id": "blue", "host_id": "blue", "environment": "development",
            "deployment": "testing", "hostname": "auth-api.sakuras-playtime.blue.satorus-laboratory.epicnova.net",
        }])
        self.assertEqual(set(preview), {"schema_version", "term", "revision", "instances"})
        self.event(blue, "offline", OPERATOR)
        self.assertEqual(self.r.dns_inventory()["instances"], [])
        self.elect("p2", 8)
        with self.assertRaises(PermissionError):
            self.r.dns_inventory()

    def test_dns_preview_omits_partner_routes(self):
        data = instance("partner")
        data["registry"]["network"] = "second"
        self.inventory.write_text(json.dumps({"schema_version": 1, "instances": [data]}))
        self.elect("partner", 7)
        self.t = self.topology("partner")
        self.r = self.t.registry
        self.first()
        self.assertEqual(len(self.r.eligibility()["instances"]), 1)
        self.assertEqual(self.r.dns_inventory()["instances"], [])

    def test_persistent_slot_identity_offline_address_transfer_and_tombstone(self):
        blue = self.first()
        self.assertEqual(self.t.routing_eligibility()["instances"][0]["weight"], 10)
        assigned = self.event(blue, "address", OPERATOR, address="10.0.0.4")
        moved = self.event(assigned, "address", OPERATOR, address="10.0.0.7")
        self.assertEqual(moved["id"], assigned["id"])
        green = self.r.snapshot()["instances"][1]
        with self.assertRaises(ValueError):
            self.event(green, "address", OPERATOR, address="10.0.0.7")
        offline = self.event(moved, "offline", OPERATOR)
        self.assertEqual(self.t.routing_eligibility()["instances"], [])
        self.assertEqual(self.t.current[0]["health"], "unhealthy")
        self.assertEqual(offline["last_contact"], 1000)
        with self.assertRaises(ValueError):
            self.event(offline, "kill", OPERATOR, stopped=False)
        with self.assertRaises(ValueError):
            self.event(offline, "kill", OPERATOR, stopped=True)
        requested = self.event(offline, "kill", OPERATOR, confirm=offline["boot_id"])
        with self.assertRaises(PermissionError):
            self.event(requested, "killed", OPERATOR, stopped=True)
        retired = self.event(requested, "killed", HOST, stopped=True)
        self.r = self.topology("p1").registry
        self.assertEqual(self.r.snapshot()["instances"][0]["state"], "retired")
        self.assertEqual(self.t.current, [])
        self.assertEqual(self.event(green, "address", OPERATOR, address="10.0.0.7")["address"], "10.0.0.7")
        for prior in (offline, blue, retired):
            with self.assertRaises(PermissionError):
                self.event(prior, "activate")

    def test_fenced_changes_and_scope(self):
        blue = self.first()
        with self.assertRaises(PermissionError):
            self.event(blue, "offline")
        for peer in ({**HOST, "host": "other"}, {**HOST, "roles": ["dns"]}, {"kind": "replica"}):
            with self.assertRaises(PermissionError):
                self.event(blue, "inspect", peer)
        for fields in ({"boot_id": "b" * 32}, {"term": 6}, {"instance_revision": 1}):
            with self.assertRaises(PermissionError):
                self.event(blue, "offline", OPERATOR, **fields)
        with self.assertRaises(ValueError):
            self.event(blue, "weight", OPERATOR, weight=True)
        self.clock.return_value += 61
        with self.assertRaises(PermissionError):
            self.t.routing_eligibility()
        self.elect("p1", 6)
        with self.assertRaises(PermissionError):
            self.r.snapshot()

    def test_replica_never_probes_nor_writes_and_rejects_replayed_or_expired_inputs(self):
        self.first()
        replica = self.topology("p2")
        path = self.root / "p2/replica.json"
        old = self.r.snapshot()
        write_json(path, old)
        self.assertEqual(replica.routing_eligibility(), self.t.routing_eligibility())
        forged = json.loads(json.dumps(old))
        forged["instances"][0]["weight"] = 1
        write_json(path, forged)
        with self.assertRaises(ValueError):
            replica.routing_eligibility()
        write_json(path, old)
        replica.refresh(*replica.instances[0])
        replica.observe.assert_not_called()
        with self.assertRaises(PermissionError):
            replica.registry.snapshot(primary=True)
        with self.assertRaises(PermissionError):
            replica.registry.event(HOST, {"action": "inspect"})
        self.event(old["instances"][0], "offline", OPERATOR)
        write_json(path, self.r.snapshot())
        self.assertEqual(replica.routing_eligibility()["instances"], [])
        for bad in (old, {**old, "deployment": "release"}, {**old, "primary": "other"}):
            write_json(path, bad)
            with self.assertRaises((ValueError, PermissionError)):
                self.topology("p2").registry.snapshot()
        write_json(path, self.r.snapshot())
        self.clock.return_value += 16
        with self.assertRaises(ValueError):
            replica.registry.snapshot()
        self.r.renew()
        self.assertGreater(private_json(self.r.path)["valid_until"], self.clock())

    def test_handoff_requires_explicit_fence_reprobes_and_rejects_old_writer(self):
        self.first()
        previous = self.r.snapshot()
        replica = self.topology("p2")
        write_json(self.root / "p2/replica.json", previous)
        replica.registry.snapshot()
        self.elect("p2", 8)
        with self.assertRaises(PermissionError):
            self.r.snapshot(primary=True)
        with self.assertRaises(OSError):
            replica.registry.snapshot(primary=True)
        write_json(self.root / "p2/handoff.json", {"from": "p1", "term": 7, "revision": previous["revision"],
                                                    "to": "p2", "next_term": 8})
        self.assertEqual(replica.routing_eligibility()["instances"], [])
        replica.refresh(*replica.instances[0])
        self.assertEqual(replica.routing_eligibility()["instances"][0]["id"], "blue")
        self.assertEqual(replica.registry.snapshot()["term"], 8)

    def test_slow_probe_does_not_block_reads_or_commit_after_term_change(self):
        row = self.r.snapshot()["instances"][0]
        warming = self.event(row, "warm", boot_id="a" * 32, version="1.0.0")
        start, resume = threading.Event(), threading.Event()

        def wait(*args):
            start.set()
            resume.wait(2)

        errors = []

        def activate():
            try:
                self.event(warming, "activate")
            except PermissionError:
                errors.append("fenced")

        self.t.observe.side_effect = wait
        worker = threading.Thread(target=activate)
        worker.start()
        self.assertTrue(start.wait(1))
        self.assertEqual(self.t.routing_eligibility()["instances"], [])
        self.elect("p2", 8)
        resume.set()
        worker.join(timeout=3)
        self.assertEqual(errors, ["fenced"])

    def test_mesh_and_registry_must_share_identity_and_lease(self):
        path = self.root / "sync.json"
        with patch.dict(os.environ, CELESTIA_MESH_SYNC_CONFIG=str(path)):
            write_json(path, self.r.config)
            self.assertEqual(self.topology("p1").registry.node, "p1")
            for key in ("node", "environment", "deployment", "state_dir", "lease_file"):
                write_json(path, {**self.r.config, key: "different"})
                with self.assertRaisesRegex(ValueError, key):
                    self.topology("p1")

    def test_mesh_is_required_for_native_readiness_when_configured(self):
        health = {"status": "ok", "service": "celestianova-daemon"}
        extensions = [{"id": "novaapiservice", "loaded": True}, {"id": "meshcore", "loaded": False}]
        snapshot = {"generatedAtUtc": dt.datetime.now(dt.timezone.utc).isoformat(), "extensions": extensions}
        with patch.dict(os.environ, CELESTIA_MESH_SYNC_CONFIG="/etc/celestia/mesh.json"):
            with patch("daemon.read_native_json", side_effect=[health, snapshot, health, snapshot]):
                with self.assertRaises(ValueError):
                    observe_native()
                extensions[1]["loaded"] = True
                self.assertEqual(observe_native(), snapshot["generatedAtUtc"])

    def test_managed_gateway_requires_enrolled_tls_role_and_shard(self):
        target = instance("blue")
        target.update(probe="gateway", service="novagatewayservice")
        route = target["route"]
        route["public_origin"] = route["public_origin"].replace("auth-api.", "novagatewayservice.")
        identity = {"role": "replica", "shard": "com.epicnova.shard.core"}
        for update in ({}, {"gateway": {"role": "replica"}}, {"gateway": dict(identity, role="unknown")},
                       {"gateway": dict(identity, shard="bad/name")},
                       {"gateway": dict(identity, role="shared")},
                       {"gateway": dict(identity, workload_cluster="lab")},
                       {"gateway": dict(identity, role="shared", workload_cluster="bad/name")},
                       {"gateway": identity, "route": dict(route, upstream="http://gateway-runtime:8090")}):
            self.inventory.write_text(json.dumps({"schema_version": 1, "instances": [dict(target, **update)]}))
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.topology("p1")
        for role in ("replica", "primary", "shared"):
            target["gateway"] = dict(identity, role=role)
            if role == "shared":
                target["gateway"]["workload_cluster"] = "lab"
            self.inventory.write_text(json.dumps({"schema_version": 1, "instances": [target]}))
            registry = self.topology("p1").registry
            if role == "replica":
                registry.snapshot()
            else:
                # The same inventory slot cannot silently change its authority.
                with self.assertRaises(ValueError):
                    registry.snapshot()

    def test_gateway_probe_override_and_optional_meshcore(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertNotIn("meshcore", native_command())
            os.environ["CELESTIA_MESH_SYNC_CONFIG"] = "/etc/celestia/mesh.json"
            self.assertEqual(native_command()[-2:], ["--load-extension", "meshcore"])
            for bad in ("", "user@host", "bad\\r\\n", "a..b", "https://foo", "-alpha"):
                os.environ["CELESTIA_GATEWAY_PROBE_HOST"] = bad
                with self.assertRaises(ValueError):
                    Topology(Mock(), "development", "testing")
            os.environ["CELESTIA_GATEWAY_PROBE_HOST"] = "gateway.example.test"
            topology = Topology(Mock(), "development", "testing")
            with patch("topology.http.client.HTTPConnection") as connector:
                client = connector.return_value
                client.getresponse.return_value = Mock(status=200, read=Mock(return_value=b'{"status":"ready"}'))
                topology.observe("gateway", None)
                client.request.assert_called_once_with("GET", "/gateway/v1/status",
                    headers={"Accept": "application/json", "Host": "gateway.example.test"})
                topology.observe("auth", None)
                client.request.assert_called_with("GET", "/up", headers={"Accept": "application/json"})

    def test_host_address_scope(self):
        row = self.r.snapshot()["instances"][0]
        peer = {**HOST, "address_networks": ["10.40.0.0/24"]}
        for ip in ("10.41.0.1", "127.0.0.1", "::ffff:10.40.0.2"):
            with self.assertRaises((ValueError, PermissionError)):
                self.event(row, "warm", peer, address=ip, boot_id="a" * 32, version="1.0.0")
        warm = self.event(row, "warm", peer, address="10.40.0.3", boot_id="a" * 32, version="1.0.0")
        active = self.event(warm, "activate")
        updated = self.event(active, "restart", peer, address="10.40.0.4", previous_boot="a" * 32,
                             boot_id="b" * 32, version="1.0.0")
        self.assertEqual(updated["address"], "10.40.0.4")
        self.assertEqual(updated["id"], row["id"])

    def test_additional_slot_requires_exact_operator_admission(self):
        self.first()
        old = self.r.snapshot()
        self.inventory.write_text(json.dumps({"schema_version": 1,
                                             "instances": [instance(x) for x in ("blue", "green", "white")]}))
        r = self.topology("p1").registry
        with self.assertRaises(OSError):
            r.snapshot()
        write_json(r.directory / "admission.json", {"primary": "p1", "term": 7, "revision": old["revision"],
                                                    "add": [["auth-api", "white"]]})
        new = r.snapshot()
        self.assertEqual(new["instances"][:2], old["instances"])
        self.assertEqual(new["instances"][2]["state"], "empty")

    def test_probes_batch_but_cannot_overwrite_changed_instances(self):
        row = self.first()
        observations = [(("auth-api", "blue"), (7, row["instance_revision"]), "unhealthy", None, 1000)]
        self.event(row, "weight", OPERATOR, weight=40)
        rev = self.r.snapshot()["revision"]
        self.r.commit_observations(observations)
        self.assertEqual(self.r.snapshot()["revision"], rev)
        self.assertEqual(self.r.snapshot()["instances"][0]["health"], "healthy")

    def test_ramp_fallback_within_window_and_expiry_even_if_new_version_fails(self):
        blue = self.first()
        self.clock.return_value += 34
        self.elect("p1", 7)
        self.t.refresh(*self.t.instances[0])
        green = self.r.snapshot()["instances"][1]
        warm = self.event(green, "warm", boot_id="b" * 32, version="1.1.0")
        self.event(warm, "activate", previous={"id": "blue", "boot_id": blue["boot_id"], "due": 1080})
        self.assertEqual([x["weight"] for x in self.r.eligibility()["instances"]], [100, 10])
        self.clock.return_value = 1066
        for pair in self.t.instances:
            self.t.refresh(*pair)
        self.assertEqual([x["id"] for x in self.r.eligibility()["instances"]], ["green"])
        self.t.observe.side_effect = OSError("successor down")
        self.t.refresh(*self.t.instances[1])
        self.assertEqual([x["id"] for x in self.r.eligibility()["instances"]], ["blue"])
        self.assertEqual(self.r.eligibility()["valid_until"], 1080)
        self.clock.return_value = 1080
        self.assertEqual(self.r.eligibility()["instances"], [])

    def test_overlapping_upgrades_retire_intermediate_slot_first(self):
        self.inventory.write_text(json.dumps({"schema_version": 1,
                                             "instances": [instance(x) for x in ("blue", "green", "white")]}))
        self.t = self.topology("p1")
        self.r = self.t.registry
        self.first()
        for i, boot in ((1, "b"), (2, "c")):
            slots = self.r.snapshot()["instances"]
            warm = self.event(slots[i], "warm", boot_id=boot * 32, version=f"1.{i}.0")
            self.event(warm, "activate", previous={**slots[i-1], "due": 1001})
        self.clock.return_value = 1002
        blue, green, white = self.r.snapshot()["instances"]
        with self.assertRaises(ValueError):
            self.event(blue, "drain", active=green)
        draining = self.event(green, "drain", active=white)
        self.event(draining, "stop")
        blue = self.r.snapshot()["instances"][0]
        self.assertEqual(blue["replacement"], white["boot_id"])
        self.assertEqual(self.event(blue, "drain", active=white)["state"], "draining")

    def test_parallel_probes_commit_as_one_snapshot(self):
        slots = [instance(f"node-{index}") for index in range(128)]
        for row in slots:
            del row["registry"]["role"]
        self.inventory.write_text(json.dumps({"schema_version": 1, "instances": slots}, separators=(",", ":")))
        topology = self.topology("p1")
        registry = topology.registry
        self.assertEqual(registry.eligibility()["instances"], [])
        probes = [((row["service"], row["id"]), registry.observation(row), "healthy", None, 1000)
                  for row in slots]
        with patch("server_registry.write_json", wraps=write_json) as publish:
            registry.commit_observations(probes)
            publish.assert_called_once()
        self.assertEqual(len(registry.eligibility()["instances"]), 128)
        replica = self.topology("p2").registry
        write_json(replica.replica, registry.snapshot())
        with patch.object(replica, "_check", wraps=replica._check) as validate:
            for _ in range(5):
                self.assertEqual(replica.eligibility(), registry.eligibility())
            validate.assert_called_once()
        self.clock.return_value += 16
        with self.assertRaises(ValueError):
            replica.eligibility()

    def test_slow_client_does_not_block_routing(self):
        with StatusServer(("127.0.0.1", 0), StatusHandler) as server:
            server.worker = Mock(poll=Mock(return_value=None))
            server.topology = self.t
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            worker.start()
            try:
                with socket.create_connection(server.server_address, 1) as stalled:
                    stalled.sendall(b"GET /catalog ")
                    client = http.client.HTTPConnection(*server.server_address, timeout=1)
                    try:
                        client.request("GET", "/routing/eligibility")
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.loads(response.read())["instances"], [])
                    finally:
                        client.close()
            finally:
                server.shutdown()
                worker.join()

    def test_private_files_and_exclusive_writer(self):
        with serve_registry(self.r):
            with self.assertRaises(BlockingIOError):
                with serve_registry(self.r):
                    self.fail("simultaneous writer")
        self.lease.chmod(0o644)
        with self.assertRaises(ValueError):
            self.r.snapshot()


if __name__ == "__main__":
    unittest.main()
