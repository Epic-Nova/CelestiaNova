import base64
import http.server
import json
import os
import secrets
from pathlib import Path
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import xmlrpc.client

BINARY = Path(sys.argv.pop(1)).resolve()
INSTANCE = "auth-api-local"
AUDIENCE = "celestianova.instance.auth-api-local"
CLIENT_ID = "12345678-1234-4234-8234-123456789012"
CLIENT_SECRET = secrets.token_urlsafe(24)

def available_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]

def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate(): return
        time.sleep(.03)
    raise AssertionError("bounded fixture condition did not complete")

class AuthHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def respond(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        fixture = self.server.fixture
        if self.path == "/api/v1/oauth/token":
            expected = "Basic " + base64.b64encode((CLIENT_ID + ":" + CLIENT_SECRET).encode()).decode()
            data = urllib.parse.parse_qs(body.decode())
            if self.headers.get("Authorization") != expected or data.get("scope") != ["mesh.registry.write"] or data.get("audience") != [AUDIENCE]:
                return self.respond(401, {"error": "invalid_client"})
            return self.respond(200, {"access_token": "synthetic-agent-machine-token", "expires_in": 300, "token_type": "Bearer"})
        if self.path == "/api/v1/celestia-instances/heartbeat":
            data = json.loads(body)
            if self.headers.get("Authorization") != "Bearer synthetic-agent-machine-token": return self.respond(401, {})
            fixture.heartbeats.append(data)
            if fixture.heartbeat_malformed:
                body = b"<html>unexpected fixture response</html>"
                self.send_response(200); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
                return
            return self.respond(200, {"status": "accepted", "heartbeat_ttl_seconds": 45})
        if self.path != "/api/v1/celestia-instances/authorize-remote": return self.respond(404, {})
        data = json.loads(body)
        fixture.authorizations.append(data)
        if fixture.unavailable: return self.respond(503, {"error": "unavailable"})
        if self.headers.get("X-Celestia-Client-Id") != CLIENT_ID or self.headers.get("X-Celestia-Client-Secret") != CLIENT_SECRET: return self.respond(401, {"error": "invalid_client"})
        token = self.headers.get("Authorization", "")
        if token == "Bearer read-token" and data["action"] == "restart": return self.respond(403, {"error": "forbidden"})
        if token not in {"Bearer read-token", "Bearer control-token", "Bearer wrong-audience", "Bearer wrong-instance", "Bearer expired-token"} or (fixture.revoked and token == "Bearer control-token"):
            return self.respond(401, {"error": "invalid_token"})
        return self.respond(200, {"active": True, "instance_id": "novaverse-local" if token == "Bearer wrong-instance" else INSTANCE,
            "action": data["action"], "scope": "celestia.remote." + data["action"],
            "aud": "celestianova.instance.novaverse-local" if token == "Bearer wrong-audience" else AUDIENCE,
            "exp": int(time.time()) + (-1 if token == "Bearer expired-token" else 60), "subject": "synthetic-operator-client"})

class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

class SupervisorHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_POST(self):
        fixture = self.server.fixture
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        params, method = xmlrpc.client.loads(body)
        if fixture.supervisor_failed:
            self.send_response(503); self.send_header("Content-Length", "0"); self.end_headers(); return
        with fixture.lock:
            if not params or params[0] != "php":
                data = xmlrpc.client.dumps(xmlrpc.client.Fault(10, "unknown fixture program")).encode()
            elif method == "supervisor.getProcessInfo":
                data = xmlrpc.client.dumps(({"name": "php", "state": 20 if fixture.process_state == "RUNNING" else 0,
                    "statename": fixture.process_state, "pid": fixture.pid, "start": fixture.started, "now": int(time.time()),
                    "description": "synthetic-private-command-must-not-leak"},), methodresponse=True).encode()
            elif method == "supervisor.stopProcess":
                fixture.stops += 1
                if fixture.delayed_stop:
                    fixture.process_state = "STOPPING"
                    def finish_stop():
                        with fixture.lock: fixture.process_state = "STOPPED"
                    timer = threading.Timer(.9, finish_stop); timer.daemon = True; timer.start()
                    # Simulate a stop accepted by Supervisor followed by a lost
                    # RPC response while the process is still in its grace period.
                    self.close_connection = True
                    return
                fixture.process_state = "STOPPED"
                data = xmlrpc.client.dumps((True,), methodresponse=True).encode()
            elif method == "supervisor.startProcess":
                if fixture.process_state == "STOPPING":
                    fixture.early_starts += 1
                    data = xmlrpc.client.dumps(xmlrpc.client.Fault(20, "still stopping")).encode()
                    self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
                    return
                fixture.starts += 1; fixture.pid += 1; fixture.started = int(time.time()); fixture.process_state = "RUNNING"
                data = xmlrpc.client.dumps((True,), methodresponse=True).encode()
            else:
                data = xmlrpc.client.dumps(xmlrpc.client.Fault(10, "unexpected method")).encode()
        self.send_response(200); self.send_header("Content-Type", "text/xml"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

class AgentSecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="celestia-agent-fixture-")
        cls.root = Path(cls.temporary.name)
        cls.lock = threading.Lock(); cls.authorizations = []; cls.heartbeats = []
        cls.revoked = False; cls.unavailable = False; cls.supervisor_failed = False; cls.delayed_stop = False; cls.early_starts = 0; cls.heartbeat_malformed = False
        cls.pid = os.getpid(); cls.started = int(time.time()) - 20; cls.process_state = "RUNNING"; cls.starts = 0; cls.stops = 0
        cls.auth = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AuthHandler); cls.auth.fixture = cls
        cls.rpc = UnixServer(str(cls.root / "supervisor.sock"), SupervisorHandler); cls.rpc.fixture = cls
        cls.threads = [threading.Thread(target=service.serve_forever, daemon=True) for service in (cls.auth, cls.rpc)]
        for worker in cls.threads: worker.start()
        cls.credential = cls.root / "client.json"
        cls.credential.write_text(json.dumps({"instance_id": INSTANCE, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "audience": AUDIENCE}))
        cls.credential.chmod(0o400)
        cls.port = available_port()
        cls.config = {"instance_id": INSTANCE, "listen_host": "127.0.0.1", "port": cls.port,
            "auth_api_base": f"http://127.0.0.1:{cls.auth.server_port}", "credential_file": str(cls.credential),
            "supervisor_socket": str(cls.root / "supervisor.sock"), "managed_programs": ["php"], "local_mode": True}
        cls.config_path = cls.root / "agent.json"; cls.config_path.write_text(json.dumps(cls.config))
        cls.process = subprocess.Popen([str(BINARY), "--config", str(cls.config_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def listening():
            if cls.process.poll() is not None: raise AssertionError("agent exited before listener was available")
            try:
                with socket.create_connection(("127.0.0.1", cls.port), timeout=.1): return True
            except OSError: return False
        wait_until(listening)
    @classmethod
    def tearDownClass(cls):
        if cls.process.poll() is None: cls.process.send_signal(signal.SIGTERM)
        output, error = cls.process.communicate(timeout=15)
        for secret in (CLIENT_SECRET.encode(), b"read-token", b"control-token", b"synthetic-agent-machine-token"):
            if secret in output + error: raise AssertionError("credential material leaked to process output")
        for service in (cls.auth, cls.rpc): service.shutdown(); service.server_close()
        for worker in cls.threads: worker.join(timeout=2)
        cls.temporary.cleanup()
    def setUp(self):
        type(self).revoked = False; type(self).unavailable = False; type(self).supervisor_failed = False; type(self).delayed_stop = False
    def request(self, path, token="read-token", method="GET", body=None):
        headers = {"Content-Type": "application/json"}
        if token: headers["Authorization"] = "Bearer " + token
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}" + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=8) as response: return response.status, json.loads(response.read())
        except urllib.error.HTTPError as response: return response.code, json.loads(response.read())
    def test_01_real_handshake_status_and_private_metadata(self):
        status, identity = self.request("/api/v1/instance")
        self.assertEqual(status, 200); self.assertEqual(identity["instance_id"], INSTANCE); self.assertEqual(identity["audience"], AUDIENCE)
        self.assertEqual(identity["allowed_actions"], [{"id": "restart-php", "scope": "celestia.remote.restart", "program": "php"}])
        status, report = self.request("/api/v1/status")
        self.assertEqual(status, 200); self.assertEqual(report["processes"][0]["state"], "RUNNING"); self.assertGreater(report["metrics"]["agent_rss_kib"], 0)
        for private in (CLIENT_SECRET, "read-token", "synthetic-private-command", str(self.credential)):
            self.assertNotIn(private, json.dumps(report))
    def test_02_bearer_scope_audience_expiry_and_instance_denials(self):
        before = len(self.authorizations)
        self.assertEqual(self.request("/api/v1/status", token=None)[0], 401)
        self.assertEqual(len(self.authorizations), before)
        self.assertEqual(self.request("/api/v1/status", token="wrong-audience")[0], 403)
        self.assertEqual(self.request("/api/v1/status", token="wrong-instance")[0], 403)
        self.assertEqual(self.request("/api/v1/status", token="expired-token")[0], 401)
        stops = self.stops
        self.assertEqual(self.request("/api/v1/actions/restart-php", method="POST", body={})[0], 403)
        self.assertEqual(self.stops, stops)
    def test_03_no_arbitrary_actions_payloads_or_positive_action_cache(self):
        stops = self.stops
        self.assertEqual(self.request("/api/v1/actions/exec", token="control-token", method="POST", body={})[0], 404)
        self.assertEqual(self.request("/api/v1/actions/restart-php", token="control-token", method="POST", body={"command": "not-allowed"})[0], 400)
        self.assertEqual(self.stops, stops)
        status, result = self.request("/api/v1/actions/restart-php", token="control-token", method="POST", body={})
        self.assertEqual(status, 202); self.assertEqual(result["state"], "queued")
        def completed(): return self.request("/api/v1/progress")[1]["last_action"]["state"] == "completed"
        wait_until(completed)
        self.assertGreater(self.stops, stops)
        before = self.stops; type(self).revoked = True
        self.assertEqual(self.request("/api/v1/actions/restart-php", token="control-token", method="POST", body={})[0], 401)
        self.assertEqual(self.stops, before)
        status, audit = self.request("/api/v1/logs")
        self.assertEqual(status, 200); self.assertEqual(audit["source"], "agent-audit")
        self.assertNotIn(CLIENT_SECRET, json.dumps(audit)); self.assertNotIn("control-token", json.dumps(audit))
        self.assertTrue(all(set(record) <= {"measured_at", "action_id", "state", "code"} for record in audit["entries"]))
    def test_04_dependency_failure_never_fake_connected_or_executes(self):
        type(self).unavailable = True; stops = self.stops
        self.assertEqual(self.request("/api/v1/status")[0], 503)
        self.assertEqual(self.request("/api/v1/actions/restart-php", token="control-token", method="POST", body={})[0], 503)
        self.assertEqual(self.stops, stops)
        type(self).unavailable = False; type(self).supervisor_failed = True
        status, report = self.request("/api/v1/status")
        self.assertEqual(status, 200); self.assertEqual(report["status"], "degraded"); self.assertEqual(report["allowed_actions"], [])
    def test_05_actual_registry_heartbeat_and_no_tokens_in_body(self):
        wait_until(lambda: len(self.heartbeats) > 0)
        heartbeat = self.heartbeats[0]
        self.assertEqual(heartbeat["instance_id"], INSTANCE); self.assertEqual(heartbeat["mesh_endpoint"], "http://127.0.0.1:9181")
        self.assertTrue(all(set(call) == {"instance_id", "action"} for call in self.authorizations))
        for secret in (CLIENT_SECRET, "read-token", "control-token", "synthetic-agent-machine-token"):
            self.assertNotIn(secret, json.dumps(self.authorizations + self.heartbeats))
    def test_06_duplicate_authorization_rejected_before_backend(self):
        before = len(self.authorizations)
        with socket.create_connection(("127.0.0.1", self.port), timeout=2) as connection:
            connection.sendall(b"GET /api/v1/status HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer read-token\r\nAuthorization: Bearer control-token\r\n\r\n")
            self.assertIn(b"400 Bad Request", connection.recv(4096))
        self.assertEqual(len(self.authorizations), before)
    def test_05_unexpected_200_html_does_not_claim_registration(self):
        before = len(self.heartbeats)
        type(self).heartbeat_malformed = True
        try:
            wait_until(lambda: len(self.heartbeats) > before and self.request("/api/v1/status")[1]["registration"]["status"] == "unavailable", timeout=18)
        finally:
            type(self).heartbeat_malformed = False
    def test_07_unsafe_credential_permissions_fail_closed(self):
        credential = self.root / "world-readable.json"; credential.write_text(self.credential.read_text()); credential.chmod(0o644)
        config = dict(self.config, credential_file=str(credential), port=available_port())
        path = self.root / "unsafe.json"; path.write_text(json.dumps(config))
        result = subprocess.run([str(BINARY), "--config", str(path)], capture_output=True, timeout=3)
        self.assertNotEqual(result.returncode, 0); self.assertNotIn(CLIENT_SECRET.encode(), result.stdout + result.stderr)
    def test_08_lost_stop_response_waits_for_real_stopped_before_restoration(self):
        type(self).delayed_stop = True
        before = self.pid; early = self.early_starts
        self.assertEqual(self.request("/api/v1/actions/restart-php", token="control-token", method="POST", body={})[0], 202)
        wait_until(lambda: self.request("/api/v1/progress")[1]["last_action"]["state"] == "completed", timeout=5)
        self.assertEqual(self.process_state, "RUNNING"); self.assertNotEqual(self.pid, before)
        self.assertEqual(self.early_starts, early)
    def test_09_agent_shutdown_restores_an_already_stopping_application(self):
        type(self).delayed_stop = True
        before = self.pid
        self.assertEqual(self.request("/api/v1/actions/restart-php", token="control-token", method="POST", body={})[0], 202)
        wait_until(lambda: self.process_state == "STOPPING")
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(timeout=5)
        self.assertEqual(self.process.returncode, 0)
        self.assertEqual(self.process_state, "RUNNING"); self.assertNotEqual(self.pid, before)

if __name__ == "__main__": unittest.main(verbosity=2)
