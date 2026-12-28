from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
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
                            "verify_ingress", "verify_public_dns")}):
                    if failure:
                        with self.assertRaises(rollout.RolloutError):
                            rollout.apply(plan)
                        provider.publish.assert_not_called()
                    else:
                        rollout.apply(plan)
                        provider.publish.assert_called_once()
                        names = [item[0] for item in events.mock_calls]
                        self.assertLess(names.index("verify_primary"), names.index("certificate_material"))
                        self.assertLess(names.index("certificate_material"), names.index("verify_ingress"))
                        self.assertLess(names.index("verify_ingress"), names.index("Cloudflare().publish"))
                        self.assertLess(names.index("Cloudflare().publish"), names.index("verify_public_dns"))


if __name__ == "__main__":
    unittest.main()
