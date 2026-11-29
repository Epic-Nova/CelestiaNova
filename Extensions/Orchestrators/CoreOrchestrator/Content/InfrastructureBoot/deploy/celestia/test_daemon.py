import datetime as dt
import http.client
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from daemon import CATALOG_LIMIT, MAX_AGE_SECONDS, StatusHandler, StatusServer, observe_native


HEALTH = {"status": "ok", "service": "celestianova-daemon"}


class ReadinessTests(unittest.TestCase):
    def snapshot(self, age=0, loaded=True):
        observed = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=age)
        return {
            "generatedAtUtc": observed.isoformat(),
            "extensions": {"extensions": [{
                "id": "novaapiservice", "loaded": loaded, "descriptorPath": "/private/descriptor.json",
            }]},
        }

    def test_accepts_fresh_native_status_and_keeps_only_the_observation_time(self):
        snapshot = self.snapshot()
        with patch("daemon.read_native_json", side_effect=[HEALTH, snapshot]):
            self.assertEqual(observe_native(), snapshot["generatedAtUtc"])

    def test_fails_closed_for_stale_or_missing_provider_observations(self):
        for snapshot in (self.snapshot(age=MAX_AGE_SECONDS + 2), self.snapshot(loaded=False)):
            with self.subTest(snapshot=snapshot):
                with patch("daemon.read_native_json", side_effect=[HEALTH, snapshot]):
                    with self.assertRaises(ValueError):
                        observe_native()

    def test_rejects_a_different_service_or_an_unreachable_daemon(self):
        for result in ({"status": "ok", "service": "different-service"}, OSError()):
            with self.subTest(result=result):
                with patch("daemon.read_native_json", side_effect=[result]):
                    with self.assertRaises((ValueError, OSError)):
                        observe_native()


class CatalogBridgeTests(unittest.TestCase):
    def request(self, path, native_response, topology=None):
        with StatusServer(("127.0.0.1", 0), StatusHandler) as server:
            server.worker = SimpleNamespace(poll=lambda: None)
            server.selection = ("development", "testing")
            server.auth_prefix = "auth"
            server.topology = topology or SimpleNamespace(current=[], optional_services={}, website_services={})
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                with patch("daemon.read_native_json", return_value=native_response) as native:
                    client.request("GET", path)
                    response = client.getresponse()
                    result = response.status, response.read()
                    if path == "/catalog":
                        native.assert_called_once_with("/catalog", CATALOG_LIMIT)
                    else:
                        native.assert_not_called()
                    return result
            finally:
                client.close()
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())

    def test_forwards_only_the_native_catalog(self):
        catalog = {"schema_version": 1, "data": {"services": []}}
        status, payload = self.request("/catalog", catalog)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), {"schema_version": 1, "data": {"services": [], "instances": []}})
        self.assertEqual(self.request("/api/v1/status", catalog)[0], 404)

    def test_invalid_or_overlong_catalog_is_unavailable(self):
        for catalog in (
            {"schema_version": False},
            {"schema_version": 1, "data": {"services": [{"description": "x" * CATALOG_LIMIT}]}},
        ):
            with self.subTest(catalog_type=type(catalog["schema_version"])):
                status, payload = self.request("/catalog", catalog)
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(payload), {"error": "catalog_unavailable"})

    def test_projects_the_storage_instance_without_public_data_endpoints(self):
        service = {"id": "novastorageservice", "name": "Storage API", "version": "0.1.0", "environment": "development",
                   "deployment": "testing", "layer": "artifacts", "dependencies": ["auth-api", "novacdnservice"], "endpoints": []}
        instance = {"service": service["id"], "id": "local-storage-1", "name": "Storage API 1", "health": "healthy"}
        topology = SimpleNamespace(current=[instance], optional_services={"storage": service}, website_services={})
        status, payload = self.request("/catalog", {"schema_version": 1, "data": {"services": []}}, topology)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["data"], {"services": [dict(service, health="healthy")], "instances": [instance]})

    def test_routing_eligibility_is_an_exact_bridge_route_independent_of_public_catalog(self):
        snapshot = {"schema_version": 1, "environment": "development", "deployment": "testing", "instances": []}
        topology = SimpleNamespace(routing_eligibility=lambda: snapshot)
        self.assertEqual(self.request("/routing/eligibility", None, topology), (200, json.dumps(
            snapshot, separators=(",", ":")
        ).encode()))
        self.assertEqual(self.request("/routing/eligibility?deployment=release", None, topology)[0], 404)


if __name__ == "__main__":
    unittest.main()
