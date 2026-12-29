"""Loopback integration: Fleet traffic client, mTLS registry, Rust ingress, three TLS fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from test_ingress import eventually

REPO = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(REPO/"Tools/DeploymentKit"))
sys.path.insert(0, str(REPO/"Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/celestia"))
from fleet_traffic import Traffic
from server_registry import RegistryServer, write_json
from topology import Topology


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_GET(self):
        node = self.server
        assert self.headers["Host"] == "localhost"
        if self.path == "/gateway/v1/status":
            self.send_response(200)
            for name, value in node.identity.items():
                self.send_header(name, value)
            if node.duplicate:
                self.send_header(node.duplicate, node.identity[node.duplicate])
            body = json.dumps({"schema_version": node.schema, "status": "ready"}).encode()
            node.probed.set()
        else:
            cluster = None
            if self.path in ("/gateway/v1/query", "/gateway/v1/command"):
                if "X-Nova-Workload-Cluster" in node.identity:
                    cluster = [node.identity["X-Nova-Workload-Cluster"]]
            assert self.headers.get_all("X-Nova-Workload-Cluster") == cluster
            if self.path in ("/hold", "/gateway/v1/command"):
                node.entered.set()
                assert node.release.wait(12)
            self.send_response(200)
            body = json.dumps(node.slot).encode()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET


def serve(stack, server):
    stack.enter_context(server)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    stack.callback(server.shutdown)
    return f"https://127.0.0.1:{server.server_port}"


def certificate(root, name):
    key, cert = str(root/(name+".key")), str(root/(name+".crt"))
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN="+name, "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
                    "-addext", "basicConstraints=critical,CA:false", "-keyout", key, "-out", cert],
                   capture_output=True, check=True, timeout=5)
    return cert, key


def run(root, stack, host, library, *, shared):
    scope = dict(environment="development", deployment="testing")
    service = "novagatewayservice"
    server_cert, server_key = certificate(root, "server")
    agent_cert, agent_key = certificate(root, "agent")
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(agent_cert).read_text())).hexdigest()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(server_cert, server_key)
    client = ssl.create_default_context(cafile=server_cert)
    gateways, instances, targets = {}, [], []
    for slot in ("primary", "blue", "green"):
        node = gateways[slot] = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        gateway = dict(role="primary" if slot == "primary" else "replica", shard="core")
        if shared:
            # The first slot has the same deployment, shard and role but different
            # storage. It must not be used by the ingress or replaced by green.
            gateway.update(role="shared", workload_cluster="other" if slot == "primary" else "live-eu")
        node.identity = {"X-Nova-Gateway-Role": gateway["role"], "X-Nova-Shard": "core",
                         "X-Nova-Environment": scope["environment"], "X-Nova-Deployment": scope["deployment"]}
        if shared:
            node.identity["X-Nova-Workload-Cluster"] = gateway["workload_cluster"]
            node.identity["X-Nova-Workload-Ready"] = "1"
        node.slot, node.duplicate, node.schema = slot, False, 1
        node.entered, node.release, node.probed = threading.Event(), threading.Event(), threading.Event()
        node.socket = tls.wrap_socket(node.socket, server_side=True)
        origin = serve(stack, node)
        route = dict(**scope, upstream=origin,
                     public_origin=f"https://{service}.sakuras-playtime.{slot}.satorus-laboratory.epicnova.net")
        instances.append(dict(service=service, id=slot, host_id=slot, name=slot, probe="gateway", route=route,
                              registry=dict(manager="server-a", role="edge"), gateway=gateway))
        targets.append(dict(group="test", id=slot, host_id=slot, origin=origin, primary=gateway["role"] == "primary"))

    lease = str(root/"lease.json")
    write_json(Path(lease), dict(primary="p1", term=4, expires_at=int(time.time())+60))
    write_json(root/"instances.json", dict(schema_version=1, instances=instances))
    write_json(root/"registry.json", dict(**scope, node="p1", state_dir=str(root), bootstrap_term=4, lease_file=lease))
    with patch.dict(os.environ, CELESTIA_GATEWAY_PROBE_HOST="localhost", SSL_CERT_FILE=server_cert,
                    CELESTIA_STATUS_INSTANCES_FILE=str(root/"instances.json"),
                    CELESTIA_SERVER_REGISTRY_CONFIG=str(root/"registry.json")):
        topology = Topology(None, **scope)
    listener = RegistryServer(topology.registry, dict(address="127.0.0.1", port=0, cert=server_cert, key=server_key,
        ca_file=agent_cert, peers={fingerprint: dict(kind="host", host="server-a", roles=["edge"])}))
    origins = {"p1": serve(stack, listener)}
    # Exercise the real host protocol. The process and port bindings are the
    # already running TLS fixtures instead of site-specific Docker hooks.
    slots = dict(service=service, slots=list(gateways))
    traffic = Traffic(dict(host="server-a", lease_file=lease, primaries=origins, traffic_hook="prebound",
        cert=agent_cert, key=agent_key, ca_file=server_cert, traffic_registry=dict(origins=origins, roles={"edge": slots})), "edge")
    primary, blue, green = (dict(version=v) for v in ("1.0.0", "1.0.0", "1.0.1"))
    for item in (primary, blue):
        traffic.prepare(item)
        traffic.activate(item)
    traffic.prepare(green)
    assert traffic.phase(green) == "warming"

    # No account exchanges in this test. Reserve a separate, deliberately
    # non-listening origin so a misrouted request cannot reach the registry.
    verifier = stack.enter_context(socket.socket())
    verifier.bind(("127.0.0.1", 0))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hosts = ["localhost"]
    token = root/"authority"
    token.write_text("z"*43)
    config = root/"pool.json"
    group = dict(**scope, name="test", shard="core", snapshot=str(root/"snapshot.json"), hosts=hosts, default=True)
    if shared:
        group["workload_cluster"] = "live-eu"
    write_json(config, dict(listen=f"127.0.0.1:{port}", workers=3, hosts=hosts, max_connections=48, max_per_target=1,
                           timeout_ms=10000, ca=server_cert, certificate=server_cert, key=server_key,
                           verifier=f"https://127.0.0.1:{verifier.getsockname()[1]}", verifier_token_file=str(token), groups=[group], targets=targets))
    for node in gateways.values():
        node.probed.clear()  # Ignore registry health probes completed before the listener started.
    edge = stack.enter_context(subprocess.Popen([host, library], env=dict(os.environ, NOVA_INGRESS_CONFIG=str(config)),
                                               stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    stack.callback(edge.stdin.close)
    assert edge.stdout.readline().strip() == b"started"

    def request(path="/"):
        command = path in ("/gateway/v1/query", "/gateway/v1/command")
        headers = {"Host": "localhost", "X-Nova-Workload-Cluster": "unauthorized"}
        if command:
            headers["Authorization"] = "Bearer workload"
        with closing(http.client.HTTPSConnection("localhost", port, context=client, timeout=12)) as conn:
            conn.request("POST" if command else "GET", path, headers=headers)
            assert conn.sock.version() == "TLSv1.3"
            reply = conn.getresponse()
            body = reply.read()
            return reply.status, json.loads(body) if body else None

    def reject(action):
        try:
            action()
        except RuntimeError as error:
            assert "HTTP 503" in str(error), error
        else:
            raise AssertionError("Registry accepted a mismatched successor")

    for node in gateways.values():
        assert node.probed.wait(2)
    eventually(lambda: request("/gateway/v1/query") == (200, "blue" if shared else "primary"))
    first, old, candidate = gateways.values()
    with ThreadPoolExecutor(2) as workers, ExitStack() as unblock:
        for node in gateways.values():
            unblock.callback(node.release.set)
        pinned = None
        if not shared:
            pinned = workers.submit(request, "/gateway/v1/command")
            assert first.entered.wait(2)
        eventually(lambda: request() == (200, "blue"))
        blue["due"] = primary["due"] = int(time.time()) + 300
        # Reject a cross-role or cross-cluster replacement and every mismatch independently,
        # even though all HTTPS targets return status=ready.
        reject(lambda: traffic.activate(green, primary))
        mismatches = {"X-Nova-Gateway-Role": "primary", "X-Nova-Shard": "other",
                      "X-Nova-Environment": "production", "X-Nova-Deployment": "release"}
        if shared:
            mismatches["X-Nova-Workload-Cluster"] = "other"
            mismatches["X-Nova-Workload-Ready"] = "0"
        for key, wrong in mismatches.items():
            with patch.dict(candidate.identity, {key: wrong}):
                reject(lambda: traffic.activate(green, blue))
        with patch.object(candidate, "duplicate", "X-Nova-Workload-Cluster" if shared else "X-Nova-Shard"):
            reject(lambda: traffic.activate(green, blue))
        with patch.object(candidate, "schema", 2):
            reject(lambda: traffic.activate(green, blue))
        assert traffic.phase(green) == "warming"
        assert request() == (200, "blue")
        active = workers.submit(request, "/gateway/v1/command" if shared else "/hold")
        assert old.entered.wait(2)
        assert request()[0] == 503  # No authorization yet for the idle green process.
        blue["due"] = int(time.time()) + 3  # Short synthetic deadline, no changes to production policy.
        start = time.monotonic()
        traffic.activate(green, blue)
        eventually(lambda: request("/gateway/v1/query" if shared else "/") == (200, "green"))
        elapsed = (time.monotonic()-start)*1000
        if shared:
            candidate.release.set()
            assert request("/gateway/v1/command") == (200, "green")
        assert (pinned is None or not pinned.done()) and not active.done()
        old.release.set()
        assert active.result() == (200, "blue")
        time.sleep(max(0, blue["due"]-time.time()) + 0.1)
        with patch.dict(candidate.identity, {"X-Nova-Shard": "other"}):
            reject(lambda: traffic.drain(blue, green))
        if shared:
            with patch.dict(candidate.identity, {"X-Nova-Workload-Ready": "0"}):
                reject(lambda: traffic.drain(blue, green))
        assert traffic.phase(blue) == "ready"
        traffic.drain(blue, green)
        assert traffic.phase(blue) == "draining"
        eventually(lambda: request() == (200, "green"))
        assert all(request() == (200, "green") for _ in range(10))
        traffic.stopped(blue)
        assert traffic.phase(green) == "ready"
        if pinned is not None:
            first.release.set()
            assert pinned.result() == (200, "primary")
        else:
            eventually(lambda: request("/gateway/v1/command") == (200, "green"))
    mode = "shared workload handover" if shared else "primary pinning"
    print(f"PASS mTLS Fleet activation to first green TLS response {elapsed:.1f} ms, "
          f"identity gates, {mode}, in-flight completion, deadline and drain")


if __name__ == "__main__":
    os.umask(0o077)
    for shared in (False, True):
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            run(Path(work), stack, *sys.argv[1:], shared=shared)
