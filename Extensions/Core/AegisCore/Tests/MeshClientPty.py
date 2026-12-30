"""Linux client test. Run from CelestiaNova after a Production build.

The real native login client, HTTP transport, Mesh controls and private Primary
operate against an isolated loopback Auth/Gateway fixture. No external accounts,
software installs or browser launches are needed.
"""
import base64
from hashlib import sha256
import http.client
import http.server
import json
from pathlib import Path
import ssl
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, "Extensions/Core/CanvasCore/Tests")
sys.path.insert(0, "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia")
from ClientMenuPty import client, modules, prepare
import test_mesh_control as control


def encoded(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class Gateway(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if self.headers.get(control.AUTH_HEADER):
            self.send_header(control.AUTH_HEADER, self.headers[control.AUTH_HEADER])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply(self, body):
        self.send(json.dumps(body).encode())

    def do_GET(self):
        assert self.headers["Authorization"] == "Bearer " + control.TOKEN
        assert self.path == "/api/auth/v1/network-admin/mesh/snapshot"
        assert self.headers[control.AUTH_HEADER] == "network-admin.mesh.snapshot"
        self.reply({"instances": [], "policy": {"minimum_quorum": 1}})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        message = json.loads(raw or b"{}")
        if self.path == "/api/auth/v1/native-login/device-authorization":
            assert not self.headers.get("Authorization")
            assert message["client_id"] == "celestia-native" and message["code_challenge_method"] == "S256"
            self.server.challenge = message["code_challenge"]
            self.reply({"device_code": "a" * 43, "user_code": "ABCDE-23456", "expires_in": 600,
                        "interval": 5, "verification_uri": "http://127.0.0.1:4321/network/device/"})
            return
        if self.path == "/api/auth/v1/native-login/device-token":
            assert not self.headers.get("Authorization")
            assert message["device_code"] == "a" * 43
            assert encoded(sha256(message["code_verifier"].encode()).digest()) == self.server.challenge
            if not self.server.approved.wait(6):
                self.send_error(403)
                return
            self.reply({"access_token": control.TOKEN, "token_type": "Bearer", "expires_in": 300})
            return
        assert self.headers["Authorization"] == "Bearer " + control.TOKEN
        if self.path == "/api/auth/v1/authentication/validate":
            self.reply({"valid": True, "payload": self.server.auth.claims})
            return
        if self.path == "/api/auth/v1/authentication/logout":
            self.reply({"status": "revoked"})
            return
        assert self.path == control.PATH
        self.server.actions.append(message["action"])
        # Keep the HTTP response back until the busy UI has rendered. This
        # makes focus traversal deterministic even on a very fast loopback.
        if not self.server.release[message["action"]].wait(4):
            self.send_error(503)
            return
        conn = http.client.HTTPSConnection("127.0.0.1", self.server.primary.server_port, timeout=3,
                                           context=self.server.peer)
        try:
            conn.request("POST", control.PATH, raw, {"Authorization": self.headers["Authorization"],
                                                      "Content-Type": "application/json"})
            result = conn.getresponse()
            self.send(result.read(), result.status)
        finally:
            conn.close()


def run(root, binaries, server, ca):
    prepare(root, binaries, transport=True)
    modules(root, binaries, [
        "Core/MeshCore", "Core/NexusCore", "Services/CoreService", "Core/SyncForge", "Core/ContentForge",
        "Orchestrators/CoreOrchestrator", "Orchestrators/Hosting/DockerOrchestrator",
        "Orchestrators/Hosting/Frameworks/LaravelOrchestrator", "Core/Agents/PHPAgent",
        "Core/Agents/NodeAgent", "Core/Agents/ComposerAgent",
    ])
    config = {"schema_version": 1, "local_dev_gateway": f"https://127.0.0.1:{server.server_port}", "networks": []}
    (root / "Configs/networks.json").write_text(json.dumps(config))
    with client(root, mesh=True, width=118, trust_file=ca) as see:
        see("Local development")
        see("ABCDE-23456", b"\x1b[B\r")
        server.approved.set()
        see("Manage network traffic")
        see("Load targets", b"\x1b[B\x1b[B\r")
        see("Waiting for the elected", b"\x1b[B\r")
        server.release["list"].set()
        see("Review weight")
        # Move to the weight editor, erase 100, enter 25 and review.
        see("Waiting for the elected", b"\x1b[B\x1b[B\x05\x7f\x7f\x7f25\t\r")
        server.release["prepare"].set()
        see("Confirm weight 25")
        assert server.actions == ["list", "prepare"]
        assert server.primary.control.registry.snapshot()["instances"][0]["weight"] == 100
        see("Waiting for the elected", b"\x1b[B\x1b[C\r")
        server.release["confirm"].set()
        see("Primary applied weight")
        assert server.actions == ["list", "prepare", "confirm"]
        see("Local development", b"\x1b")
        see("ShutdownModule", b"\x1b")
    assert server.primary.control.registry.snapshot()["instances"][0]["weight"] == 25


if __name__ == "__main__":
    with control.fixture() as (env, primary, auth, acl), tempfile.TemporaryDirectory() as work:
        listener = acl["listener"]
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(listener["cert"], listener["key"])
        ca = env["GATEWAY_MESH_CA_FILE"]
        peer = ssl.create_default_context(cafile=ca)
        peer.load_cert_chain(env["GATEWAY_MESH_CERT_FILE"], env["GATEWAY_MESH_KEY_FILE"])
        bearer = "e30." + encoded(json.dumps(auth.claims).encode()) + ".fixture"
        with control.BoundedHTTPServer(("127.0.0.1", 0), Gateway, tls) as server, patch.object(control, "TOKEN", bearer):
            server.primary, server.auth, server.peer = primary, auth, peer
            server.actions = []
            server.approved = threading.Event()
            server.release = {name: threading.Event() for name in ("list", "prepare", "confirm")}
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                run(Path(work), Path("Binaries"), server, ca)
            finally:
                server.shutdown()
                worker.join()
    print("Mesh sign-in, traffic review and explicit confirmation passed.")
