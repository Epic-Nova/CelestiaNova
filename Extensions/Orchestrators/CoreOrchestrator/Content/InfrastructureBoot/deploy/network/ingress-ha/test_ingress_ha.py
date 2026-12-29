"""Loopback only. Two independent L4 listeners and two TLS 1.3 ingress fixtures."""
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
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

ROOT = Path(__file__).resolve().parent
CFG = ROOT / "haproxy.cfg"
DNS = ROOT / "gateway-dns.example.json"
GATEWAY = "gateway.api.epicnova.net"
AUTH = "auth.api.epicnova.net"
DENIED = "unpublished.example.test"


def eventually(predicate):
    end = time.monotonic() + 10
    while not predicate():
        if time.monotonic() > end:
            raise AssertionError("L4 listeners did not converge")
        time.sleep(0.08)


class Fixture(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        assert self.connection.version() == "TLSv1.3"
        assert self.connection.sni == self.headers["host"]
        if self.path == "/gateway/v1/status":
            assert self.connection.sni == GATEWAY
            ready = self.server.ready
            self.server.probes.append(ready)
            data = {"status": "ready" if ready else "starting"}
        else:
            data = {"node": self.server.node}
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(root, stack):
    pool = json.loads((ROOT.parent / "gateway-pool.example.json").read_text())
    assert pool["hosts"] == [GATEWAY, AUTH] and pool["max_connections"] >= 448
    zone = json.loads(DNS.read_text())["zones"][0]
    records = zone["records"]
    addresses = {r["value"] for r in records if r["type"] == "A" and r["name"] == "gateway.api"}
    assert len(addresses) == 2 and zone["name"] == "epicnova.net"
    assert any(r["type"] == "CNAME" and r["name"] == "auth.api" and r["value"] == GATEWAY for r in records)
    if len(sys.argv) > 1:
        plan = json.loads(subprocess.check_output([sys.argv[1], "plan", DNS], timeout=10))
        text = plan["zones"]["epicnova.net.zone"]
        assert all(f"gateway.api 60 IN A {ip}\n" in text for ip in addresses)

    cert, key = root / "test.pem", root / "test.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN=" + GATEWAY, "-keyout", key, "-out", cert,
                    "-addext", f"subjectAltName=DNS:{GATEWAY},DNS:{AUTH},DNS:{DENIED}"], check=True)
    client = ssl.create_default_context(cafile=str(cert))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(cert, key)
    tls.set_servername_callback(lambda conn, name, ctx: setattr(conn, "sni", name))

    def backend(name):
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
        server.node, server.ready, server.probes = name, True, []
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        return server

    a, b = backend("a"), backend("b")

    def frontend():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, CELESTIA_L4_CA=str(cert), CELESTIA_L4_LISTEN=f"127.0.0.1:{port}",
                   CELESTIA_RUST_INGRESS_A=f"127.0.0.1:{a.server_port}",
                   CELESTIA_RUST_INGRESS_B=f"127.0.0.1:{b.server_port}")
        subprocess.run(["haproxy", "-c", "-f", CFG], env=env, check=True, timeout=5)
        proc = stack.enter_context(subprocess.Popen(["haproxy", "-db", "-f", CFG], env=env))
        stack.callback(proc.terminate)
        return port, proc

    def request(port, name=GATEWAY, hold=None):
        conn = http.client.HTTPSConnection(name, context=client, timeout=3)
        conn._create_connection = lambda *args: socket.create_connection(("127.0.0.1", port), timeout=3)
        try:
            conn.request("GET", "/who")
            reply = conn.getresponse()
            assert reply.status == 200 and conn.sock.version() == "TLSv1.3"
            return json.load(reply)["node"]
        finally:
            if hold is None:
                conn.close()
            else:
                hold.enter_context(closing(conn))

    first, proc = frontend()
    second, other = frontend()
    eventually(lambda: len(a.probes) >= 2 and len(b.probes) >= 2)
    assert proc.poll() is None and other.poll() is None
    for listener in (first, second):
        with ExitStack() as held:
            assert {request(listener, AUTH, held), request(listener)} == {"a", "b"}
        try:
            request(listener, DENIED)
        except (ssl.SSLEOFError, ConnectionResetError):
            pass
        else:
            raise AssertionError("Unpublished SNI reached the backend")
    a.ready = False
    eventually(lambda: a.probes.count(False) >= 6)
    for listener in (first, second):
        with ExitStack() as held:
            assert [request(listener, AUTH, held), request(listener)] == ["b", "b"]
    proc.terminate()
    proc.wait(timeout=3)
    assert request(second, AUTH) == "b"
    print("PASS dual L4, TLS 1.3 passthrough, SNI, leastconn, health and independent entry")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work, ExitStack() as resources:
        run(Path(work), resources)
