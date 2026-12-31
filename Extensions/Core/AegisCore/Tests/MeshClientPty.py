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
import os
from pathlib import Path
import ssl
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, "Extensions/Core/CanvasCore/Tests")
sys.path.insert(0, "Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia")
from ClientMenuPty import client, modules, prepare
import test_mesh_control as control

F2, F6 = b"\x1bOQ", b"\x1b[17~"
TAB, BACKTAB, ENTER, BACK, DOWN, RIGHT = b"\t", b"\x1b[Z", b"\r", b"\x1b", b"\x1b[B", b"\x1b[C"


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
        discovery = "/api/auth/v1/discovery/endpoints"
        if self.path == discovery + "?page=1&per_page=1":
            self.reply({"schema_version": 1, "route_binding": 1, "dashboard": {"version": 1, "sections": [
                {"id": "roles", "label": "Roles", "operations": [
                    {"operation": "roles.list", "label": "List roles", "kind": "list"},
                    {"operation": "roles.detail", "label": "Role detail", "kind": "detail", "resultPath": "data"}]}]}})
            return
        if self.path in (discovery + "/roles.list", discovery + "/roles.detail"):
            op = self.path.rsplit("/", 1)[-1]
            if op == "roles.list" and not self.server.release["contract"].wait(5):
                self.send_error(503)
                return
            self.reply({"schema_version": 1, "data": {"operation": op, "method": "GET",
                        "path": "/api/auth/v1/roles/detail", "authentication": "required", "required": [],
                        "optional": [], "returns": {"content_type": "application/json"}}})
            return
        if self.path == "/api/auth/v1/roles/detail":
            assert self.headers[control.AUTH_HEADER] == "roles.detail"
            self.reply({"data": "Approved role"})
            return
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
        action = message.get("op", message["action"])
        if action == "upload":
            self.server.blocks.append((time.monotonic(), message["offset"], sha256(raw).digest()))
            if len(self.server.blocks) == 1:
                # Match ValveCore's Gateway response before forwarding anything.
                self.send(b'{"version":1,"schema_version":1,"error":{"code":"rate_limited"}}', 429)
                return
        self.server.actions.append(action)
        # Keep the HTTP response back until the busy UI has rendered. This
        # makes focus traversal deterministic even on a very fast loopback.
        if not self.server.release[action].wait(4):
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


def denied_session(root, binaries, server, ca):
    """The token still names an admin. Current Auth membership must win."""
    prepare(root, binaries, transport=True)
    config = {"schema_version": 1, "local_dev_gateway": f"https://127.0.0.1:{server.server_port}", "networks": []}
    (root / "Configs/networks.json").write_text(json.dumps(config))
    with patch.dict(server.auth.claims, Roles=[]), client(root, mesh=True, width=118, trust_file=ca) as see:
        see("Local development")
        see("ABCDE-23456", DOWN + ENTER)
        server.approved.set()
        page = see("The Network Administrator role is required")
        assert "Dashboard" not in page and "Manage network traffic" not in page
        see("Local development", F6 + BACK)
        see("ShutdownModule", BACK)
    assert not server.actions
    server.approved.clear()


def local_dashboard(root, binaries, server, ca):
    """The local planner has no MeshCore. The Gateway dashboard must still work."""
    prepare(root, binaries, transport=True)
    config = {"schema_version": 1, "local_dev_gateway": f"https://127.0.0.1:{server.server_port}", "networks": []}
    (root / "Configs/networks.json").write_text(json.dumps(config))
    with client(root, mesh=True, width=118, trust_file=ca) as see:
        see("Local development")
        see("ABCDE-23456", b"\x1b[B\r")
        server.approved.set()
        page = see("Dashboard")
        assert "Refresh Mesh nodes" not in page and "Manage network traffic" not in page
        # A second service exists, but this operator only has a grant for blue.
        page = see("Network topology", F6)
        assert "green" not in page
        see("Host", TAB)
        # A filter may not recover a service which was never granted.
        see("Nothing matches", b"/green")
        see("auth-api", BACK)
        see("Select a resource", BACK)
        see("Network topology", F2)
        server.release["view"].clear()
        see("Waiting for the Primary", b"r")
        server.release["view"].set()
        see("Network topology")
        see("Select a resource", F2)
        see("Routing weight", TAB * 4 + RIGHT + TAB + ENTER)
        # Escape backs out of the editor first. It must not issue a change or disconnect.
        see("Cancelled. No changes were confirmed.", BACK)
        see("Dashboard", BACK)
        # Withhold the first operation's contract while the operator selects
        # another item. A late reply must not open the obsolete form.
        see("Network topology", F6)
        see("Select a resource", F2)
        see("Auth or CDN to load", F6)
        see("Select and open an operation", ENTER)
        see("Waiting for the gateway", TAB * 4 + ENTER)
        see("Role detail", BACKTAB + RIGHT)
        server.release["contract"].set()
        see("The selection changed while loading")
        see("GET roles.detail", TAB + ENTER)
        see("Approved role", TAB + ENTER)
        see("Dashboard", BACK)
        see("Local development", BACK)
        see("ShutdownModule", BACK)
    assert server.actions == ["view", "view", "view"]
    server.actions.clear()
    server.approved.clear()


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
        see("Load targets", TAB + ENTER)
        see("Waiting for the elected", ENTER)
        server.release["list"].set()
        see("Review weight")
        # Replace the weight, then verify the review has no side effects.
        see("Waiting for the elected", TAB + b"\x1525" + TAB + ENTER)
        server.release["prepare"].set()
        see("Confirm weight 25")
        assert server.actions == ["list", "prepare"]
        assert server.primary.control.registry.snapshot()["instances"][0]["weight"] == 100
        see("Waiting for the elected", TAB + ENTER)
        server.release["confirm"].set()
        see("Primary applied weight")
        assert server.actions == ["list", "prepare", "confirm"]
        see("Refresh Mesh nodes", BACK)
        # Open the shared, generated dashboard through the same login. Select
        # the weight form on the first resource, then review and confirm.
        see("Network topology", F6)
        see("Browse services", DOWN + ENTER)
        see("All servers", ENTER)
        see("Network topology", F2)
        see("Open controls", DOWN + ENTER)
        see("Open action", ENTER)
        assert server.actions == ["list", "prepare", "confirm", "view"]
        see("Routing weight", RIGHT + TAB + ENTER)
        see("Waiting for the Primary", b"\x1545" + TAB * 2 + ENTER)
        see("Confirm change")
        assert server.primary.control.registry.snapshot()["instances"][0]["weight"] == 25
        see("weight 45", TAB + ENTER)
        assert server.actions == ["list", "prepare", "confirm", "view", "prepare", "confirm"]
        see("Refresh Mesh nodes", BACK)
        sites(root, see, server)
        certificate(root, ca, see, server)
        empty_menus(root, see, server)
        see("Local development", b"\x1b")
        see("ShutdownModule", b"\x1b")
    assert server.primary.control.registry.snapshot()["instances"][0]["weight"] == 45


def sites(root, see, server):
    # The account now has a third-party site grant. Its first-party backend
    # should no longer appear in this dashboard.
    folder = root / "sites"
    folder.mkdir(mode=0o700)
    domain = "example.test"
    settings = {"schema_version": 1,
                "operators": {control.OWNER: {"networks": ["customer"], "sites": ["customer"]}},
                "networks": {"customer": {"party": "third", "label": "Client"}}}
    settings["sites"] = {"root": str(folder), "zones": {domain: {
        "network": "customer", "subdomains": True, "nameservers": ["ns.example.test"],
        "addresses": ["192.0.2.1"]}}, "integrations": {
            "legal_url": "https://portal.example.test/legal/",
            "account_url": "https://portal.example.test/network/?account-settings=open"}}
    control.write_json(root / "dashboard.json", settings)
    see("Network topology", F6)
    see("Select a resource", F2)
    see("Project name", TAB * 5 + ENTER)
    see("Confirm change", b"example.test\tExample" + TAB * 2 + ENTER)
    assert not (folder / domain).exists()
    see("Site created", TAB + ENTER)
    assert (folder / domain / "site.json").is_file()
    see("Refresh Mesh nodes", b"\x1b")
    page = root / "index.html"
    page.write_text("<html><body>" + ("x" * 12300) + "</body></html>")
    see("Network topology", F6)
    see("Select a resource", F2)
    see("Example", TAB * 3 + RIGHT)
    see("Add Nova login", TAB + RIGHT + TAB + ENTER)
    # Enable Legal while leaving Login off. A blank page selects the default.
    see("Waiting to retry this block", str(page).encode() + TAB + RIGHT + TAB * 5 + ENTER)
    # A long preview exposes confirmation only on the last page.
    see("Read more")
    see("Confirm change", TAB + ENTER)
    see("Release staged", TAB * 2 + ENTER)
    assert not (folder / domain / "current").exists()
    digest = json.loads((folder / domain / "site.json").read_text())["candidate"]
    html = (folder / domain / "releases" / digest / "index.html").read_text()
    assert 'data-nova="legal"' in html and 'data-nova="account"' not in html
    assert server.actions.count("upload") == 2
    limited, first, second = server.blocks
    assert limited[1:] == first[1:] and first[1] == 0 and second[1] == 10752
    # Request arrival times include TLS setup and scheduler jitter.
    assert first[0] - limited[0] >= .98 and second[0] - first[0] >= .09
    see("Refresh Mesh nodes", b"\x1b")


def certificate(root, ca, see, server):
    pem = Path(ca).read_bytes()
    (root / "authority").mkdir(mode=0o700)
    path = root / "authority/ca.pem"
    path.write_bytes(pem)
    path.chmod(0o600)
    fingerprint = sha256(ssl.PEM_cert_to_DER_cert(pem.decode())).hexdigest()
    control.write_json(root / "policy.json", {"resources": {}, "networks": {
        "internal": {control.OWNER: ["network-admin"]}}})
    control.write_json(root / "dashboard.json", {"schema_version": 1,
        "operators": {control.OWNER: {"networks": ["internal"], "keys": True}},
        "networks": {"internal": {"party": "internal", "label": "Private"}},
        "keys": {"root": str(root), "pki": str(root), "roots": {"internal": fingerprint}}})
    see("Network topology", F6)
    see("Select a resource", F2)
    see("a new file under", TAB * 5 + ENTER)
    see("CelestiaDownloads/root-ca.pem", TAB + ENTER)
    saved = root / "CelestiaDownloads/root-ca.pem"
    assert saved.read_bytes() == pem and saved.stat().st_mode & 0o777 == 0o600
    assert server.actions[-1] == "download"
    see("Refresh Mesh nodes", b"\x1b")


def empty_menus(root, see, server):
    # Navigation grants expose public help text only. The previous network's
    # certificate and its download command must disappear on the next view.
    control.write_json(root / "dashboard.json", {"schema_version": 1,
        "operators": {control.OWNER: {"networks": ["internal"], "menus": ["vpn", "certificates"]}},
        "networks": {"internal": {"party": "internal", "label": "Private"}}})
    before = len(server.actions)
    page = see("Network topology", F6)
    assert "Internal root CA" not in page
    page = see("No assigned resources", F2)
    assert "Internal root CA" not in page
    rendered = see("No personal WireGuard", TAB + RIGHT)
    assert "Open action" not in rendered and "Internal root CA" not in rendered
    assert server.actions[before:] == ["view"]
    see("Refresh Mesh nodes", b"\x1b")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work, patch.dict(
            os.environ, CELESTIA_DASHBOARD_FILE=str(Path(work) / "dashboard.json")), control.fixture() as (
            env, primary, auth, acl):
        control.write_json(Path(work) / "dashboard.json", {"schema_version": 1,
            "operators": {control.OWNER: {"networks": ["first"]}},
            "networks": {"first": {"party": "first", "label": "Epic Nova"}}})
        listener = acl["listener"]
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(listener["cert"], listener["key"])
        ca = env["GATEWAY_MESH_CA_FILE"]
        peer = ssl.create_default_context(cafile=ca)
        peer.load_cert_chain(env["GATEWAY_MESH_CERT_FILE"], env["GATEWAY_MESH_KEY_FILE"])
        bearer = "e30." + encoded(json.dumps(auth.claims).encode()) + ".fixture"
        with control.BoundedHTTPServer(("127.0.0.1", 0), Gateway, tls) as server, patch.object(control, "TOKEN", bearer):
            server.primary, server.auth, server.peer = primary, auth, peer
            server.actions, server.blocks = [], []
            server.approved = threading.Event()
            server.release = {name: threading.Event() for name in (
                "list", "prepare", "confirm", "view", "upload", "download", "contract")}
            for key in ("view", "upload", "download"):
                server.release[key].set()
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                binaries = Path(os.environ.get("CELESTIA_TEST_BINARIES", "Binaries"))
                denied_session(Path(work) / "denied", binaries, server, ca)
                local_dashboard(Path(work) / "local", binaries, server, ca)
                run(Path(work), binaries, server, ca)
            finally:
                server.shutdown()
                worker.join()
    print("Mesh sign-in, scoped topology, shared menus, empty VPN view and explicit confirmation passed.")
