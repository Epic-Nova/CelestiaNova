import json
import signal
import socket
import subprocess
import time
import unittest
from datetime import datetime, timedelta, timezone

import test_agent as base

TOKEN = "synthetic-scoped-status-reporter-token"
KEYS = ["runtime", "auth_database", "restrictions_database", "application_database", "redis", "signing",
        "password_provider", "mail_transport", "mail_queue", "mail_worker", "supervisor"]

class ReporterHandler(base.AuthHandler):
    def do_GET(self):
        fixture = self.server.fixture
        if self.path != "/api/v1/service-health": return self.respond(404, {})
        fixture.health_reads.append(self.headers.get("Authorization"))
        if self.headers.get("Authorization") != "Bearer synthetic-health-token": return self.respond(401, {})
        if fixture.mode == "unavailable": return self.respond(503, {})
        now = datetime.now(timezone.utc) - timedelta(seconds=120 if fixture.mode == "stale" else 0)
        timestamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        components = {key: {"status": "healthy", "measured_at": timestamp, "duration_ms": 3,
                           "observation": "probe_succeeded", "details": {"private": "synthetic-private-health-detail"}} for key in KEYS}
        if fixture.mode == "mail-failed": components["mail_worker"]["status"] = "unhealthy"
        return self.respond(200, {"service": "auth-api", "status": "healthy", "measured_at": timestamp,
                                  "duration_ms": 7, "components": components, "secret": "synthetic-private-health-detail"})
    def do_POST(self):
        fixture = self.server.fixture
        if self.path == "/api/v1/oauth/token":
            import base64
            import urllib.parse
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data = urllib.parse.parse_qs(body.decode())
            expected = "Basic " + base64.b64encode((base.CLIENT_ID + ":" + base.CLIENT_SECRET).encode()).decode()
            if self.headers.get("Authorization") != expected: return self.respond(401, {})
            if data.get("scope") == ["service.health.read"] and data.get("audience") == ["celestianova"]:
                fixture.health_grants.append(data)
                if fixture.mode == "token-failed": return self.respond(503, {})
                return self.respond(200, {"access_token": "synthetic-health-token"})
            if data.get("scope") == ["mesh.registry.write"] and data.get("audience") == [base.AUDIENCE]:
                return self.respond(200, {"access_token": "synthetic-agent-machine-token"})
            return self.respond(400, {})
        if self.path == "/api/status/health-report":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            if self.headers.get("X-Auth-Api-Reporter-Token") != TOKEN: return self.respond(401, {})
            fixture.reports.append(body)
            if fixture.mode == "bad-ack": return self.respond(200, {"message": "unexpected"})
            return self.respond(200, {"message": "Health report processed.", "data": [{"reference": "auth-api"}]})
        return super().do_POST()

base.AuthHandler = ReporterHandler

class HealthReporterTest(unittest.TestCase):
    request = base.AgentSecurityTest.request
    @classmethod
    def setUpClass(cls):
        cls.mode = "healthy"; cls.health_reads = []; cls.health_grants = []; cls.reports = []
        base.AgentSecurityTest.setUpClass.__func__(cls)
        cls.process.send_signal(signal.SIGTERM); cls.process.communicate(timeout=5)
        cls.reporter_file = cls.root / "reporter.json"
        cls.reporter_file.write_text(json.dumps({"reporter_token": TOKEN})); cls.reporter_file.chmod(0o400)
        cls.config["health_reporter"] = {"enabled": True,
            "status_feed_url": f"http://127.0.0.1:{cls.auth.server_port}/api/status/health-report",
            "status_credential_file": str(cls.reporter_file)}
    def run_report(self, mode):
        cls = type(self); cls.mode = mode; cls.reports.clear(); cls.health_grants.clear(); cls.health_reads.clear()
        cls.process_state = "STOPPED" if mode == "token-failed" else "RUNNING"
        cls.config_path.write_text(json.dumps(cls.config))
        cls.process = subprocess.Popen([str(base.BINARY), "--config", str(cls.config_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def reported():
            try: return bool(cls.reports) and self.request("/api/v1/status")[1]["health_reporter"]["measured_at"] is not None
            except (OSError, KeyError): return False
        base.wait_until(reported)
        return cls.reports[-1]["services"][0], self.request("/api/v1/status")[1]
    def tearDown(self):
        if self.process.poll() is None: self.process.send_signal(signal.SIGTERM)
        output, error = self.process.communicate(timeout=5)
        for private in (TOKEN, base.CLIENT_SECRET, "synthetic-health-token"):
            self.assertNotIn(private.encode(), output + error)
    @classmethod
    def tearDownClass(cls):
        for service in (cls.auth, cls.rpc): service.shutdown(); service.server_close()
        cls.temporary.cleanup()
    def test_success_scoped_grant_real_timestamps_fixed_feed_and_sanitized_snapshot(self):
        report, status = self.run_report("healthy")
        self.assertEqual(report["level"], "operational")
        self.assertEqual(set(report), {"reference", "level", "last_reported_at", "avg_response_ms", "sub_services"})
        self.assertEqual(len(report["sub_services"]), 11)
        self.assertEqual({row["reference"] for row in report["sub_services"]}, {"auth-api-" + key.replace("_", "-") for key in KEYS})
        self.assertEqual(report["last_reported_at"], status["auth_health"]["measured_at"])
        self.assertTrue(status["health_reporter"]["fetch_succeeded"])
        self.assertTrue(status["health_reporter"]["publish_succeeded"])
        self.assertEqual(self.health_reads, ["Bearer synthetic-health-token"])
        for private in (TOKEN, base.CLIENT_SECRET, "synthetic-health-token", "synthetic-private-health-detail"):
            self.assertNotIn(private, json.dumps(status)); self.assertNotIn(private, json.dumps(report))
    def test_partial_mail_failure_is_degraded_not_total_outage(self):
        report, _ = self.run_report("mail-failed")
        self.assertEqual(report["level"], "degraded")
        self.assertEqual(next(row for row in report["sub_services"] if row["reference"] == "auth-api-mail-worker")["level"], "outage")
    def test_source_failure_still_publishes_unknown_without_auth_dependency(self):
        report, status = self.run_report("unavailable")
        self.assertEqual(report["level"], "degraded")
        self.assertTrue(all(row["level"] == "unknown" for row in report["sub_services"]))
        self.assertFalse(status["health_reporter"]["fetch_succeeded"])
        self.assertTrue(status["health_reporter"]["publish_succeeded"])
    def test_stale_source_does_not_become_fresh_healthy(self):
        report, _ = self.run_report("stale")
        self.assertEqual(report["level"], "degraded")
        self.assertTrue(all(row["level"] == "unknown" for row in report["sub_services"]))
    def test_stopped_php_reports_measured_runtime_outage_without_token(self):
        report, status = self.run_report("token-failed")
        self.assertEqual(report["level"], "outage")
        self.assertEqual(next(row for row in report["sub_services"] if row["reference"] == "auth-api-runtime")["level"], "outage")
        self.assertTrue(status["health_reporter"]["publish_succeeded"])
        self.assertEqual(self.health_reads, [])
    def test_unexpected_success_body_never_claims_publication(self):
        _, status = self.run_report("bad-ack")
        self.assertFalse(status["health_reporter"]["publish_succeeded"])

if __name__ == "__main__": unittest.main(verbosity=2)
