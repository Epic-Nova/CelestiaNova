from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
from http.server import BaseHTTPRequestHandler
from socketserver import UnixStreamServer
from threading import Thread
import tempfile
import unittest
from unittest.mock import Mock, patch

import gateway_rollout as rollout


ZONE = "epicnova.net"
EDGE = "gateway.api.epicnova.net"
SHARED = "auth.api.epicnova.net"
BRANCH = "auth-api.yukichans-empire.zdbnjw.hikarukuns-path.epicnova.net"
ORIGIN = "https://" + BRANCH


class GatewayRolloutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manifest = self.root / "rollout.json"
        self.config = {
            "schema_version": 1, "environment": "production", "deployment": "release", "mode": "direct",
            "zone": ZONE, "zone_id": "f" * 32, "compose_project": "prod-gateway", "public_ip": "198.51.100.42",
            "bind_ip": "10.0.0.42", "ingress_hostname": EDGE, "public_hosts": [SHARED, BRANCH],
            "workspace": ".", "compose_env": "compose.env", "inventory": "inventory.json",
            "cloudflare_credentials": "cloudflare.ini", "certificate_directory": "certificates",
            "acme_email": "operator@example.test", "primary_catalog_url": "https://primary.internal.example.test/catalog",
        }
        self.scope = dict(environment="production", deployment="release")
        roster = {
            "schema_version": 1,
            "shared_routes": [
                {"hostname": SHARED, "service": "auth-api", **self.scope},
                {"hostname": "auth.staging.api.epicnova.net", "service": "auth-api",
                 "environment": "staging", "deployment": "alpha"},
            ],
            "instances": [{"service": "auth-api", "id": "zdbnjw", "host_id": "zdbnjw",
                           "route": {"public_origin": ORIGIN, "upstream": "https://auth.internal.example.test",
                                     **self.scope}}],
        }
        (self.root / "inventory.json").write_text(json.dumps(roster), encoding="utf8")

    def load(self, **overrides):
        self.manifest.write_text(json.dumps({**self.config, **overrides}), encoding="utf8")
        return rollout.load_rollout(self.manifest)

    def test_offline_plan_uses_only_selected_registered_names(self):
        plan = self.load()
        first, *aliases = plan.dns_records()
        self.assertEqual(first, {"name": EDGE, "type": "A", "content": "198.51.100.42",
                                 "proxied": False, "ttl": 300})
        self.assertEqual({row["name"] for row in aliases}, {SHARED, BRANCH})
        self.assertTrue(all(row["type"] == "CNAME" and row["content"] == EDGE for row in aliases))
        self.assertEqual(dict(plan.hosts), {EDGE: 200, SHARED: 200, BRANCH: 401})
        with patch("sys.argv", ["gateway_rollout.py", "plan", str(self.manifest)]), patch("builtins.print") as printed:
            rollout.main()
        self.assertEqual(json.loads(printed.call_args.args[0])["dns_records"], plan.dns_records())
        for invalid in ([SHARED, SHARED], [BRANCH], [SHARED, "auth.staging.api.epicnova.net"], ["elsewhere.example.test"]):
            with self.assertRaises(rollout.RolloutError):
                self.load(public_hosts=invalid)
        with self.assertRaises(rollout.RolloutError):
            self.load(environment="development")

    def test_dns_changes_leave_compatible_records_and_protect_unowned_conflicts(self):
        plan = self.load()
        desired = plan.dns_records()
        state = {row["name"]: {} for row in desired}
        initial = rollout.dns_changes(desired, state, plan.owner)
        self.assertEqual(len(initial["posts"]), 3)
        identifier = "a" * 32
        state[EDGE][identifier] = {"type": "A", "content": "198.51.100.42", "proxied": False,
                                   "comment": "managed outside Celestia"}
        self.assertEqual(len(rollout.dns_changes(desired, state, plan.owner)["posts"]), 2)
        state[EDGE][identifier]["content"] = "198.51.100.43"
        with self.assertRaisesRegex(rollout.RolloutError, "another deployment"):
            rollout.dns_changes(desired, state, plan.owner)
        state[EDGE][identifier]["comment"] = plan.owner
        self.assertEqual(rollout.dns_changes(desired, state, plan.owner)["patches"],
                         [{"id": identifier, "content": plan.public_ip, "proxied": False, "ttl": 300}])
        state[EDGE][identifier]["type"] = "CNAME"
        with self.assertRaisesRegex(rollout.RolloutError, "different type"):
            rollout.dns_changes(desired, state, plan.owner)

    def test_primary_requires_a_healthy_matching_service_identity(self):
        plan = self.load()
        healthy = {"service": "auth-api", "id": "zdbnjw", "public_origin": ORIGIN}
        reply = {"schema_version": 1, **self.scope, "instances": [healthy]}
        with patch.object(rollout, "request_json", return_value=reply) as request:
            rollout.verify_primary(plan)
            self.assertTrue(request.call_args.args[1].endswith("/routing/eligibility"))
            reply["instances"] = [{**healthy, "service": "novacdnservice"}]
            with self.assertRaisesRegex(rollout.RolloutError, "eligible registered replica"):
                rollout.verify_primary(plan)

    def test_dns_readback_requires_an_authoritative_response(self):
        plan = self.load()
        address, alias, _ = plan.dns_records()
        response = f";; flags: qr aa; QUERY: 1, ANSWER: 1\n{alias['name']}. 300 IN CNAME {EDGE}.\n"
        with patch.object(rollout.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, response)) as dig:
            self.assertTrue(rollout.authoritative_answer("ns.example.test", alias, address))
            self.assertIn("+norecurse", dig.call_args.args[0])
            dig.return_value.stdout = response.replace("qr aa", "qr")
            self.assertFalse(rollout.authoritative_answer("ns.example.test", alias, address))

    def test_compose_selects_one_ingress_role_and_passes_scope_and_certificate_version(self):
        for mode, expected in (("direct", "gateway-runtime"), ("host-proxy", "gateway-host-proxy")):
            with self.subTest(mode=mode), patch.object(rollout, "run") as command:
                plan = self.load(mode=mode)
                rollout.compose(plan, ["config", "--quiet"], "digest")
                args, options = command.call_args
                self.assertIn(f"gateway-{mode}.compose.yaml", " ".join(args[0]))
                self.assertEqual(options["env"]["GATEWAY_CATALOG_ENVIRONMENT"], "production")
                self.assertEqual(options["env"]["CELESTIA_GATEWAY_INGRESS_ADDRESS"], "10.0.0.42")
                labels = json.loads(options["input"])["services"]
                self.assertEqual(labels, {expected: {"labels": {"org.epicnova.gateway.certificate-sha256": "digest"}}})

    def test_overlays_are_allowlisted_and_used_for_both_config_and_renewal(self):
        for invalid in ("valve", [False], ["valve", "valve"], ["other"], ["../evil.yml"]):
            with self.assertRaises(rollout.RolloutError):
                self.load(gateway_overlays=invalid)
        with self.assertRaisesRegex(rollout.RolloutError, "direct ingress"):
            self.load(mode="host-proxy", gateway_overlays=["valve"])
        plan = self.load(gateway_overlays=["mesh-control", "valve", "mesh", "policy"])
        self.assertEqual(plan.overlays, tuple(rollout.OVERLAYS))
        with patch.object(rollout, "run") as process:
            for action in (["config"], ["up", "--wait", "gateway-runtime"]):
                rollout.compose(plan, action)
                args = process.call_args.args[0]
                for filename in rollout.OVERLAYS.values():
                    self.assertEqual(args.count(str(rollout.ASSETS / filename)), 1)
        with patch("sys.argv", ["gateway_rollout.py", "plan", str(self.manifest)]), patch("builtins.print") as printed:
            rollout.main()
            self.assertEqual(json.loads(printed.call_args.args[0])["gateway_overlays"], list(plan.overlays))

    def test_protected_runtime_cannot_be_silently_downgraded(self):
        plan = self.load()
        runtime = "f" * 12 + "\n"
        for marker in (*rollout.FEATURES, *rollout.FLAGS, *rollout.MOUNTS.values()):
            with self.subTest(marker=marker), patch.object(rollout, "run", side_effect=[runtime, marker + "\n"]):
                with self.assertRaisesRegex(rollout.RolloutError, "Refusing to remove"):
                    rollout.verify_runtime_features(plan, set())
        chosen = {"valve", "mesh-control", "mesh"}
        live = "NOVA_VALVE_CLUSTER_FILE\nGATEWAY_MESH_CONTROL_URL\nGATEWAY_ROUTING_REQUIRE_REVISION=1\n"
        with patch.object(rollout, "run", side_effect=[runtime, live]) as process:
            rollout.verify_runtime_features(plan, chosen, installed=True)
            self.assertIn("inspect", process.call_args.args[0])
            self.assertIn("unix:///var/run/docker.sock", process.call_args.args[0])
        with patch.object(rollout, "run", side_effect=[runtime, live]):
            with self.assertRaisesRegex(rollout.RolloutError, "missing protections"):
                rollout.verify_runtime_features(plan, chosen | {"policy"}, installed=True)
        with patch.object(rollout, "run", return_value=""):
            with self.assertRaisesRegex(rollout.RolloutError, "missing after rollout"):
                rollout.verify_runtime_features(plan, chosen, installed=True)

    def private(self, name):
        folder = self.root / name
        folder.mkdir(mode=0o700)
        for filename in rollout.MATERIAL[name]:
            file = folder / filename
            file.write_text("test-only")
            file.chmod(0o600)
        return str(folder)

    @unittest.skipUnless(rollout.which("docker") and os.name == "posix", "Docker CLI on POSIX")
    def test_stopped_container_inspection_uses_actual_docker_template(self):
        # Exercise the Docker CLI's actual template implementation without
        # ever touching a running daemon or reading any real container state.
        uid = "a" * 64
        snapshot = {"Id": uid, "Mounts": [{"Destination": "/run/gateway-policy"}], "Config": {"Env": [
            "NOVA_VALVE_CLUSTER_FILE=/run/valve/cluster.json",
            "GATEWAY_MESH_CONTROL_URL=https://test.example/gateway/v1/mesh/control",
            "GATEWAY_ROUTING_REQUIRE_REVISION=1", "GATEWAY_VPN_PORTALS=",
            "GATEWAY_PRIVATE_POOL_WORKER=0", "IGNORED=fixture"]}}

        class Docker(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Api-Version", "1.48")
                self.end_headers()

            def do_GET(self):
                if self.path.endswith("/containers/" + uid + "/json"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(snapshot).encode())
                else:
                    self.send_error(404)

            def log_message(self, *_):
                pass

        path = str(self.root / "fixture.sock")
        with UnixStreamServer(path, Docker) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                fields = subprocess.check_output(
                    ["docker", "--host", "unix://" + path, "inspect", "--type", "container", "--format",
                     rollout.INSPECT, uid], text=True, timeout=10, env=rollout.docker_environment())
                self.assertEqual(set(fields.split()), {"NOVA_VALVE_CLUSTER_FILE", "GATEWAY_MESH_CONTROL_URL",
                                                       "GATEWAY_ROUTING_REQUIRE_REVISION=1", "/run/gateway-policy"})
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_reject_unsafe_effective_configuration(self):
        plan = self.load(gateway_overlays=["mesh-control"])
        service = {"environment": {"GATEWAY_MESH_CONTROL_URL": "https://primary.internal/gateway/v1/mesh/control"},
                   "volumes": [{"type": "bind", "target": "/run/control", "source": self.private("mesh-control"), "read_only": True}]}
        self.assertEqual(rollout.rendered_features(plan, service), {"mesh-control"})
        for value in ("http://primary.internal/gateway/v1/mesh/control", "https://name@host/gateway/v1/mesh/control",
                      "https://primary.internal/unrelated", "https://primary.internal/gateway/v1/mesh/control?query"):
            with self.assertRaises(rollout.RolloutError):
                rollout.rendered_features(plan, dict(service, environment={"GATEWAY_MESH_CONTROL_URL": value}))
        for invalid in ({"GATEWAY_ROLE": "shared"}, {"GATEWAY_PRIVATE_POOL_WORKER": "1"}):
            with self.assertRaises(rollout.RolloutError):
                rollout.rendered_features(self.load(), {"environment": invalid})
        cert = self.root / "mesh-control/client-key.pem"
        cert.chmod(0o644)
        with self.assertRaisesRegex(rollout.RolloutError, "Invalid protected file"):
            rollout.rendered_features(plan, service)
        cert.chmod(0o600)
        service["volumes"][0]["read_only"] = False
        with self.assertRaises(rollout.RolloutError):
            rollout.rendered_features(plan, service)

    @unittest.skipUnless(rollout.which("docker"), "Docker Compose CLI")
    def test_merged_overlay_config_without_daemon(self):
        if subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("Compose CLI not installed")
        plan = self.load(gateway_overlays=list(rollout.OVERLAYS), ca_bundle="root.pem")
        plan.settings.touch()
        settings = self.root / ".runtime"
        settings.mkdir()
        (settings / "auth.env").touch()
        endpoint = "https://primary.example.test/gateway/v1/mesh/control"
        values = {
            "CELESTIA_GATEWAY_RELEASE_DIRECTORY": str(self.root / "release"),
            "CELESTIA_GATEWAY_STATE_DIRECTORY": str(self.root / "state"),
            "CELESTIA_GATEWAY_VERIFIER_TOKEN_FILE": str(self.root / "verifier.token"),
            "GATEWAY_AUTHORITY_URL": "https://authority.internal.example.test",
            "CELESTIA_VALVE_DIRECTORY": self.private("valve"),
            "CELESTIA_CONTROL_ENDPOINT": endpoint,
            "CELESTIA_CONTROL_IDENTITY": self.private("mesh-control"),
            "CELESTIA_GATEWAY_POLICY_DIRECTORY": str(self.root / "policy"),
            "NOVA_GATEWAY_CLUSTER": "test-gateway",
        }
        with patch.dict(os.environ, values):
            data = json.loads(rollout.compose(plan, ["config", "--format", "json"]))
        runtime = data["services"]["gateway-runtime"]
        self.assertEqual(rollout.rendered_features(plan, runtime), set(plan.overlays) | {"private-ca"})
        self.assertEqual(runtime["environment"]["GATEWAY_MESH_CONTROL_URL"], endpoint)
        self.assertEqual(runtime["environment"]["NOVA_VALVE_CLUSTER_FILE"], "/run/valve/cluster.json")
        self.assertTrue(all(not v["bind"].get("create_host_path", False) for v in runtime["volumes"]
                            if v["target"] in rollout.MOUNTS.values()))

    def test_compose_owner_uses_only_the_local_socket_and_rejects_a_different_workspace(self):
        plan = self.load()
        with patch.dict(os.environ, {"DOCKER_CONTEXT": "other", "BUILDKIT_HOST": "tcp://builder.example.test"}):
            with patch.object(rollout, "run", side_effect=[str(plan.workspace) + "\n", "/other/workspace\n"]) as command:
                rollout.verify_compose_owner(plan)
                args, options = command.call_args
                self.assertEqual(args[0][:5], ["docker", "--host", "unix:///var/run/docker.sock", "ps", "-a"])
                self.assertNotIn("DOCKER_CONTEXT", options["env"])
                self.assertNotIn("BUILDKIT_HOST", options["env"])
                with self.assertRaisesRegex(rollout.RolloutError, "different operator workspace"):
                    rollout.verify_compose_owner(plan)

    @unittest.skipUnless(os.name == "posix", "Linux rollout orchestration")
    def test_apply_publishes_only_after_successful_https_and_stable_dns(self):
        plan = replace(self.load(), public_ip="8.8.4.4")
        desired = plan.dns_records()
        before = {row["name"]: {} for row in desired}
        after = {row["name"]: {"a" * 32: row} for row in desired}
        for failure in ("tls", "dns-changed", None):
            with self.subTest(failure=failure), patch.object(rollout, "which", return_value="/usr/bin/tool"):
                events = Mock()
                provider = events.Cloudflare.return_value
                provider.nameservers.return_value = ["ns.example.test"]
                provider.snapshot.side_effect = [before, after if failure == "dns-changed" else before, after]
                events.compose.return_value = json.dumps({"services": {"gateway-runtime": {"user": "1000:1000"}}})
                events.certificate_material.return_value = "cert-sha"
                if failure == "tls":
                    events.verify_ingress.side_effect = rollout.RolloutError("Bad TLS")
                with patch.multiple(rollout, **{name: getattr(events, name) for name in
                           ("Cloudflare", "compose", "verify_compose_owner", "verify_primary", "certificate_material",
                            "verify_ingress", "verify_public_dns", "verify_runtime_features")}):
                    if failure:
                        with self.assertRaises(rollout.RolloutError):
                            rollout.apply(plan)
                        provider.publish.assert_not_called()
                    else:
                        rollout.apply(plan)
                        provider.publish.assert_called_once()
                        names = [item[0] for item in events.mock_calls]
                        self.assertEqual(events.verify_runtime_features.call_count, 3)
                        events.verify_runtime_features.assert_called_with(plan, set(), installed=True)
                        self.assertLess(names.index("verify_runtime_features"), names.index("certificate_material"))
                        self.assertLess(names.index("verify_primary"), names.index("certificate_material"))
                        self.assertLess(names.index("certificate_material"), names.index("verify_ingress"))
                        self.assertLess(names.index("verify_ingress"), names.index("Cloudflare().publish"))
                        self.assertLess(names.index("Cloudflare().publish"), names.index("verify_public_dns"))


if __name__ == "__main__":
    unittest.main()
