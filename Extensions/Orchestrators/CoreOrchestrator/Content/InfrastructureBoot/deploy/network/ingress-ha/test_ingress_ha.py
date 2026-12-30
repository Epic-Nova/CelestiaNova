"""Loopback only. Two independent L4 listeners and two TLS 1.3 ingress fixtures."""
import argparse
import asyncio
from contextlib import ExitStack, closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import time

from regional_edge import probe, select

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


class FixtureServer(ThreadingHTTPServer):
    def get_request(self):
        stream, peer = super().get_request()
        try:
            stream.settimeout(4)
            reported = None
            if not self.via_rust:
                # The same immutable HAProxy config runs with either backend.
                # Read only the PROXY v1 line, never bytes from the ClientHello.
                with stream.makefile("rb", buffering=0) as reader:
                    header = reader.readline(108)
                if header != b"PROXY UNKNOWN\r\n":
                    fields = header[:-2].split(b" ")
                    if (len(header) > 107 or not header.endswith(b"\r\n") or len(fields) != 6
                            or fields[:2] != [b"PROXY", b"TCP4"] or fields[3] != b"127.0.0.1"
                            or not all(field.isdigit() for field in fields[4:])):
                        raise OSError("Invalid PROXY preface")
                    reported = fields[2]
            connection = self.tls.wrap_socket(stream, server_side=True)
            connection.reported = reported
            return connection, peer
        except BaseException:
            stream.close()
            raise


class Fixture(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        assert self.connection.version() == "TLSv1.3"
        assert self.connection.sni == ("localhost" if self.server.via_rust else self.headers["host"])
        if self.path == "/gateway/v1/status":
            assert self.headers["host"] == GATEWAY
            ready = self.server.ready
            self.server.probes.append(ready)
            data = {"status": "ready" if ready else "starting", "schema_version": 1}
        else:
            if not self.server.via_rust:
                assert self.connection.reported == b"127.0.0.2"
            data = {"node": self.server.node}
        body = json.dumps(data).encode()
        self.send_response(200)
        if self.server.via_rust:
            self.send_header("X-Nova-Shard", "core")
            self.send_header("X-Nova-Gateway-Role", "primary")
            self.send_header("X-Nova-Environment", "production")
            self.send_header("X-Nova-Deployment", "release")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def rust_ingress(command, stack, root, cert, key, backend):
    # Each real plugin has its own one-member pool, isolating the L4 checks.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hosts = [GATEWAY, AUTH]
    name = backend.node
    snapshot, token, cfg = [root / (name + suffix) for suffix in (".json", ".token", ".cfg")]
    token.write_text("z" * 43)
    token.chmod(0o600)
    cfg.write_text(json.dumps(dict(
        listen=f"127.0.0.1:{port}", trusted_proxies=["127.0.0.1"], hosts=hosts, workers=2, max_connections=512, max_per_target=16,
        timeout_ms=1000, certificate=str(cert), key=str(key), ca=str(cert),
        verifier="https://localhost:1", verifier_token_file=str(token),
        regional=dict(local="fra", spill_percent=75, slow_ms=120,
                      verifier_regions={"https://localhost:1": "fra"}, groups={"live": ["fra"]}),
        groups=[dict(name="live", environment="production", deployment="release", shard="core",
                     default=True, hosts=hosts, snapshot=str(snapshot))],
        targets=[dict(group="live", id=name, host_id=name, primary=True, region="fra",
                      origin=f"https://localhost:{backend.server_port}")],
    )))
    cfg.chmod(0o600)
    stop = threading.Event()

    def publish():
        rev = 0
        while not stop.is_set():
            now = int(time.time())
            rev += 1
            row = dict(id=name, host_id=name, service="novagatewayservice", state="ready",
                       health="healthy", observed=now, activated=now-60, weight=100, due=0,
                       replacement=None)
            temp = snapshot.with_suffix(".tmp")
            temp.write_text(json.dumps(dict(schema_version=1, term=1, revision=rev, primary="p1",
                environment="production", deployment="release", valid_until=now+14, instances=[row])))
            temp.chmod(0o600)
            temp.replace(snapshot)
            stop.wait(1)

    thread = threading.Thread(target=publish, daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(stop.set)
    eventually(snapshot.exists)
    env = dict(os.environ, NOVA_INGRESS_CONFIG=str(cfg))
    runner = stack.enter_context(subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    assert runner.stdout.readline() == b"started\n"
    return port


def run(root, stack, args):
    pool = json.loads((ROOT.parent / "gateway-pool.example.json").read_text())
    assert pool["hosts"] == [GATEWAY, AUTH] and pool["max_connections"] >= 448
    zone = json.loads(DNS.read_text())["zones"][0]
    records = zone["records"]
    addresses = {r["value"] for r in records if r["type"] == "A" and r["name"] == "gateway.api"}
    assert len(addresses) == 2 and zone["name"] == "epicnova.net"
    assert any(r["type"] == "CNAME" and r["name"] == "auth.api" and r["value"] == GATEWAY for r in records)
    if args.plan:
        plan = json.loads(subprocess.check_output([args.plan, "plan", DNS], timeout=10))
        text = plan["zones"]["epicnova.net.zone"]
        assert all(f"gateway.api 60 IN A {ip}\n" in text for ip in addresses)

    cert, key = root / "test.pem", root / "test.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN=" + GATEWAY, "-keyout", key, "-out", cert,
                    "-addext", f"subjectAltName=DNS:{GATEWAY},DNS:{AUTH},DNS:{DENIED},DNS:localhost",
                    "-addext", "basicConstraints=critical,CA:false"], check=True)
    client = ssl.create_default_context(cafile=str(cert))
    client.minimum_version = ssl.TLSVersion.TLSv1_3
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(cert, key)
    tls.set_servername_callback(lambda conn, name, ctx: setattr(conn, "sni", name))

    def backend(name):
        server = stack.enter_context(FixtureServer(("127.0.0.1", 0), Fixture))
        server.node, server.ready, server.probes = name, True, []
        server.via_rust = bool(args.rust)
        server.tls = tls
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        return server

    a, b = backend("a"), backend("b")
    ports = [rust_ingress(args.rust, stack, root, cert, key, server) if args.rust else server.server_port
             for server in (a, b)]

    def frontend():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, CELESTIA_L4_CA=str(cert), CELESTIA_L4_LISTEN=f"127.0.0.1:{port}",
                   CELESTIA_RUST_INGRESS_A=f"127.0.0.1:{ports[0]}",
                   CELESTIA_RUST_INGRESS_B=f"127.0.0.1:{ports[1]}")
        subprocess.run(["haproxy", "-c", "-f", CFG], env=env, check=True, timeout=5)
        proc = stack.enter_context(subprocess.Popen(["haproxy", "-db", "-f", CFG], env=env))
        stack.callback(proc.terminate)
        return port, proc

    def request(port, name=GATEWAY, hold=None):
        conn = http.client.HTTPSConnection(name, context=client, timeout=3)
        conn._create_connection = lambda *args: socket.create_connection(
            ("127.0.0.1", port), timeout=3, source_address=("127.0.0.2", 0))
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

    if args.rust:
        # A connection from a trusted proxy IP must carry the preface.
        for port in ports:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
                    with client.wrap_socket(sock, server_hostname=GATEWAY):
                        raise AssertionError("Raw TLS was accepted from a trusted proxy address")
            except (ssl.SSLEOFError, ConnectionResetError):
                pass
    first, proc = frontend()
    second, other = frontend()
    manifest = json.loads((ROOT / "regions.example.json").read_text())
    local = replace(select(manifest, "fra-a", False), address="127.0.0.1")
    eventually(lambda: len(a.probes) >= 4 and len(b.probes) >= 4)
    eventually(lambda: asyncio.run(probe(local, client, first)))
    # A missing VIP must withdraw the whole announcement even with working unicast.
    assert not asyncio.run(probe(replace(local, vip="127.0.0.2"), client, first))
    assert not asyncio.run(probe(local, ssl.create_default_context(), first))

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

    def only_b(listener):
        try:
            with ExitStack() as held:
                return [request(listener, AUTH, held), request(listener)] == ["b", "b"]
        except (OSError, AssertionError):
            return False

    for listener in (first, second):
        eventually(lambda: only_b(listener))
    proc.terminate()
    proc.wait(timeout=3)
    assert request(second, AUTH) == "b"
    assert not asyncio.run(probe(local, client, first))
    assert asyncio.run(probe(local, client, second))
    b.ready = False
    eventually(lambda: not asyncio.run(probe(local, client, second)))
    b.ready = True
    eventually(lambda: asyncio.run(probe(local, client, second)))
    print("PASS dual L4, PROXY v1, TLS 1.3 passthrough, SNI, leastconn, health and independent entry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", nargs="?", help="CoreDNSPlanTestHost")
    parser.add_argument("--rust", nargs=2, metavar=("INGRESS_HOST", "PLUGIN"))
    with tempfile.TemporaryDirectory() as work, ExitStack() as resources:
        run(Path(work), resources, parser.parse_args())
