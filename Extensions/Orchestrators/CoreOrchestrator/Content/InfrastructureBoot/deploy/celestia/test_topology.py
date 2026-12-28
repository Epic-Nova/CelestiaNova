import json
import os
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from topology import PROBE_MAX_AGE_SECONDS, PROBE_TIMEOUT_SECONDS, Topology


def auth_instance(instance_id, upstream, *, production=False):
    branch = f"yukichans-empire.{instance_id}.hikarukuns-path" if production else f"sakuras-playtime.{instance_id}.satorus-laboratory"
    return {
        "service": "auth-api", "id": instance_id, "name": instance_id, "host_id": instance_id, "probe": "auth",
        "route": {
            "environment": "production" if production else "development",
            "deployment": "release" if production else "testing",
            "public_origin": f"https://auth-api.{branch}.epicnova.net",
            "upstream": upstream,
        },
    }


class RoutingEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.clock = Mock(return_value=0)
        self.first = auth_instance("local-auth-1", "http://auth-api:8080")
        self.second = auth_instance("local-auth-2", "https://replica.example.test:443")

    def topology(self, *instances):
        with tempfile.TemporaryDirectory() as directory:
            inventory = pathlib.Path(directory) / "instances.json"
            inventory.write_text(json.dumps({"schema_version": 1, "instances": instances}), encoding="utf-8")
            with patch.dict(os.environ, {"CELESTIA_STATUS_INSTANCES_FILE": str(inventory)}):
                return Topology(Mock(), "development", "testing", clock=self.clock)

    def test_each_replica_uses_its_own_verified_probe_and_is_withdrawn_on_failure(self):
        production = auth_instance("production-auth", "https://release.example.test", production=True)
        topology = self.topology(self.first, self.second, production)
        self.assertEqual(topology.routing_eligibility()["instances"], [])
        self.assertEqual(len(topology.instances), 2)

        with patch("topology.http.client.HTTPConnection") as http, patch("topology.http.client.HTTPSConnection") as https:
            http.return_value.getresponse.return_value.status = 200
            https.return_value.getresponse.return_value.status = 200
            topology.refresh(*topology.instances[0])
            topology.refresh(*topology.instances[1])
            http.assert_called_once_with("auth-api", 8080, timeout=PROBE_TIMEOUT_SECONDS)
            https.assert_called_once_with("replica.example.test", 443, timeout=PROBE_TIMEOUT_SECONDS, context=topology.tls)
            self.assertTrue(topology.tls.check_hostname)
            for client in (http.return_value, https.return_value):
                client.request.assert_called_once_with("GET", "/up", headers={"Accept": "application/json"})
                client.close.assert_called_once_with()

            self.assertEqual([item["id"] for item in topology.routing_eligibility()["instances"]],
                             ["local-auth-1", "local-auth-2"])
            https.return_value.getresponse.return_value.status = 302
            topology.refresh(*topology.instances[1])
            self.assertEqual(https.call_count, 2)

        self.assertEqual(topology.routing_eligibility(), {
            "schema_version": 1, "environment": "development", "deployment": "testing",
            "instances": [{"service": "auth-api", "id": "local-auth-1", "host_id": "local-auth-1",
                           "public_origin": self.first["route"]["public_origin"]}],
        })
        self.assertEqual([(item["id"], item["health"]) for item in topology.current],
                         [("local-auth-1", "healthy"), ("local-auth-2", "unhealthy")])


    def test_site_is_scoped_probed_and_kept_out_of_api_routes(self):
        site = {
            "service": "website-novaverse", "id": "local-novaverse-1", "host_id": "compose", "name": "Novaverse",
            "probe": "website", "environment": "development", "deployment": "testing",
            "public_origin": "http://127.0.0.1:4331", "health_origin": "http://novaverse-status:8080",
            "health_path": "/up", "dependencies": ["auth-api"],
        }
        topology = self.topology(site, {**site, "id": "release-site", "deployment": "release"})
        self.assertEqual(topology.website_services[site["service"]]["layer"], "edge")
        with patch("topology.http.client.HTTPConnection") as http:
            http.return_value.getresponse.return_value.status = 200
            topology.refresh(*topology.instances[0])
            http.assert_called_once_with("novaverse-status", 8080, timeout=PROBE_TIMEOUT_SECONDS)
            http.return_value.request.assert_called_once_with("GET", "/up", headers={"Accept": "application/json"})
        self.assertEqual(topology.current[0]["health"], "healthy")
        self.assertEqual(topology.current[0]["public_origin"], site["public_origin"])
        self.assertNotIn("health_origin", topology.current[0])
        self.assertEqual(topology.routing_eligibility()["instances"], [])
        with self.assertRaises(ValueError):
            self.topology({**site, "public_origin": "https://example.test@malicious.test"})

    def test_healthy_observations_expire_independently_and_legacy_rows_are_ineligible(self):
        legacy = {"service": "auth-api", "id": "legacy-auth", "name": "Legacy", "host_id": "fixture", "probe": "auth"}
        topology = self.topology(self.first, self.second, legacy)
        with patch.object(topology, "observe"):
            topology.refresh(*topology.instances[0])
            topology.refresh(*topology.instances[2])
            self.clock.return_value = 5
            topology.refresh(*topology.instances[1])

        self.clock.return_value = PROBE_MAX_AGE_SECONDS
        self.assertEqual([item["id"] for item in topology.routing_eligibility()["instances"]], ["local-auth-2"])
        self.assertEqual(topology.current[0]["health"], "unknown")
        self.clock.return_value += 5
        self.assertEqual(topology.routing_eligibility()["instances"], [])

    def test_a_blocked_probe_does_not_hold_the_other_replica(self):
        topology = self.topology(self.first, self.second)
        first_started = threading.Event()
        release_first = threading.Event()
        second_finished = threading.Event()

        def observe(_, upstream):
            if upstream.scheme == "http":
                first_started.set()
                release_first.wait(5)
            return None

        refresh = topology.refresh

        def record(entry, upstream):
            refresh(entry, upstream)
            if upstream.scheme == "https":
                second_finished.set()

        with patch.object(topology, "observe", side_effect=observe), patch.object(topology, "refresh", side_effect=record):
            runner = threading.Thread(target=topology.run)
            runner.start()
            try:
                self.assertTrue(first_started.wait(2))
                self.assertTrue(second_finished.wait(2))
                self.assertEqual([item["id"] for item in topology.routing_eligibility()["instances"]], ["local-auth-2"])
            finally:
                topology.stopping.set()
                release_first.set()
                runner.join(timeout=2)
                self.assertFalse(runner.is_alive())

    def test_invalid_identity_and_origins_are_rejected_at_load(self):
        with self.assertRaises(ValueError):
            self.topology(auth_instance("cmd-workstation", "https://replica.example.test"))
        for upstream in (
            "http://replica.example.test:8080", "https://replica.example.test/redirect",
            self.first["route"]["public_origin"], "https://replica.example.test:65536",
        ):
            with self.subTest(upstream=upstream), self.assertRaises(ValueError):
                self.topology(auth_instance("local-auth-2", upstream))

        for key, value in (("id", "invalid.instance"), ("host_id", "different-host"), ("service", "novacdnservice")):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.topology(dict(self.first, **{key: value}))


if __name__ == "__main__":
    unittest.main()
