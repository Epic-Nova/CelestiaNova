"""Cross-repository TLS test. Run with the arguments in the ingress README."""
import base64
import contextlib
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

from test_ingress import eventually, write


class Laravel(BaseHTTPRequestHandler):
    """Adapt local TLS to a persistent Laravel kernel with an in-memory schema."""
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path.startswith(("/api/v1/internal/", "/api/v1/discovery/")):
            assert self.headers["X-Infra-Authority"] == self.server.authority
        else:
            assert "X-Infra-Authority" not in self.headers
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        message = dict(method=self.command, path=self.path, headers=dict(self.headers), body=body.decode())
        with self.server.lock:
            print(json.dumps(message), file=self.server.php.stdin, flush=True)
            result = json.loads(self.server.php.stdout.readline())
        data = json.dumps(result["body"]).encode()
        self.send_response(result["status"])
        for header, values in result["headers"].items():
            if header in ("content-type", "x-epic-nova-auth-operation", "allow"):
                for value in values:
                    self.send_header(header, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


def start(stack, args, **kwargs):
    proc = stack.enter_context(subprocess.Popen(args, **kwargs))

    def stop():
        if proc.stdin:
            proc.stdin.close()
        else:
            proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise

    stack.callback(stop)
    return proc


def local_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(root, stack, ingress, library, gateway, auth):
    sock = root/"redis.sock"
    start(stack, [os.getenv("REDIS_SERVER", "redis-server"), "--port", "0", "--unixsocket", str(sock),
                  "--unixsocketperm", "700", "--dir", str(root), "--save", "", "--appendonly", "no"],
          stdout=subprocess.DEVNULL)
    eventually(sock.is_socket)
    env = dict(PATH=os.environ["PATH"], HOME=str(root), APP_ENV="testing", APP_DEBUG="false",
               APP_KEY="base64:"+base64.b64encode(os.urandom(32)).decode(), CACHE_STORE="array",
               DB_CONNECTION="sqlite", DB_DATABASE=":memory:", LOG_CHANNEL="null",
               SESSION_DRIVER="array", QUEUE_CONNECTION="sync", NOVA_FIXTURE_DIR=str(root))
    for name in ("CONFIG", "PACKAGES", "SERVICES", "ROUTES", "EVENTS"):
        env["APP_"+name+"_CACHE"] = str(root/(name+".php"))
    php = start(stack, [os.getenv("PHP", "php"), str(Path(__file__).with_name("AuthKernelFixture.php").resolve())],
                cwd=auth, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    credentials = json.loads(php.stdout.readline())
    host = "gateway.example.test"
    cert, key = str(root/"test.crt"), str(root/"test.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN=localhost", "-addext",
                    f"subjectAltName=DNS:localhost,DNS:{host},IP:127.0.0.1", "-addext",
                    "basicConstraints=critical,CA:false", "-keyout", key, "-out", cert], check=True)
    private = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    private.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=cert)
    adapter = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Laravel))
    adapter.php, adapter.lock, adapter.authority = php, threading.Lock(), credentials["authority"]
    adapter.socket = private.wrap_socket(adapter.socket, server_side=True)
    threading.Thread(target=adapter.serve_forever, daemon=True).start()
    stack.callback(adapter.shutdown)
    verifier = f"https://127.0.0.1:{adapter.server_port}"
    token = str(root/"authority")
    groups, targets = [], []
    for name, environment, deployment in [("live", "production", "release"),
                                          ("lab", credentials["environment"], credentials["deployment"])]:
        group = dict(name=name, environment=environment, deployment=deployment, shard=credentials["shard"],
                     snapshot=str(root/(name+".json")), hosts=[host], default=name=="live")
        groups.append(group)
        port = local_port()
        targets.append(dict(group=name, id=name, host_id=name, primary=True, origin=f"https://localhost:{port}"))
        native_env = dict(LD_LIBRARY_PATH=os.getenv("LD_LIBRARY_PATH", ""), GATEWAY_TLS_CERT_FILE=cert,
                          GATEWAY_TLS_KEY_FILE=key, GATEWAY_DEFAULT_HOST=host, GATEWAY_PORT=str(port),
                          GATEWAY_CATALOG_ENVIRONMENT=environment, GATEWAY_CATALOG_DEPLOYMENT=deployment,
                          GATEWAY_SHARD=group["shard"], GATEWAY_ROLE="primary", SSL_CERT_FILE=cert,
                          GATEWAY_STATE_DIRECTORY=str(root/name), INFRA_AUTHORITY_TOKEN_FILE=token,
                          GATEWAY_AUTHORITY_URL=verifier, GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED="1")
        proc = start(stack, [gateway], env=native_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert proc.stdout.readline().strip() == b"ready"

    def snapshot(group, revision, healthy):
        now = int(time.time())
        row = dict(id=group["name"], host_id=group["name"], service="novagatewayservice", state="ready",
                   health="healthy" if healthy else "unknown", observed=now, activated=now-60, due=0, weight=100)
        write(Path(group["snapshot"]), dict(schema_version=1, primary="p1", term=1, revision=revision,
              environment=group["environment"], deployment=group["deployment"], valid_until=now+15, instances=[row]))

    for group in groups:
        snapshot(group, 1, True)
    port = local_port()
    cfg = root/"config.json"
    write(cfg, dict(listen=f"127.0.0.1:{port}", hosts=[host], workers=3, max_connections=64, max_per_target=8,
                    timeout_ms=4000, ca=cert, certificate=cert, key=key, verifier=verifier,
                    verifier_token_file=token, groups=groups, targets=targets))
    edge = start(stack, [ingress, library], env=dict(os.environ, NOVA_INGRESS_CONFIG=str(cfg)),
                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert edge.stdout.readline().strip() == b"started"

    def request(path="/gateway/v1/status", bearer=None, payload=None):
        conn = http.client.HTTPSConnection(host, port, context=client, timeout=5)
        conn._create_connection = lambda *args: socket.create_connection(("127.0.0.1", port), timeout=5)
        with contextlib.closing(conn):
            headers = {"Host": host, "Content-Type": "application/json"}
            if bearer:
                headers["Authorization"] = "Bearer " + bearer
            conn.request("GET" if payload is None else "POST", path,
                         headers=headers, body=None if payload is None else json.dumps(payload))
            reply = conn.getresponse()
            body = reply.read()
            return reply.status, json.loads(body) if body else None

    eventually(lambda: request()[0] == 200)
    prefix = "/api/auth/v1/authentication/"
    tokens = []
    for compact in (True, False):
        payload = {field: credentials[field] for field in ("environment", "deployment", "shard")}
        payload["bMinimizeTokenSize"] = compact
        code, result = request(prefix+"deployment-token", credentials["parent"], payload)
        assert code == 200, code
        tokens.append(result["access_token"])
    assert len(tokens[0]) < len(tokens[1])
    # Make the default pool unavailable. Both verified contexts must still reach the lab.
    snapshot(groups[0], 2, False)
    eventually(lambda: request()[0] == 503)
    for bearer in tokens:
        code, data = request(prefix+"validate", bearer, {})
        assert code == 200 and data["valid"] is True, code
    assert request(prefix+"validate", credentials["revoked"], {})[0] == 401
    # Inverse case: losing the lab must not route a token to the default pool.
    snapshot(groups[0], 3, True)
    snapshot(groups[1], 2, False)
    eventually(lambda: request()[0] == 200 and request(prefix+"validate", tokens[0], {})[0] == 503)
    print("PASS Laravel, Redis, Rust TLS, native gateway discovery, full/compact exchange, revocation and pool isolation")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        run(Path(work), stack, *sys.argv[1:])
