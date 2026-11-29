import datetime
import http.client
import http.server
import json
import os
import pathlib
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time


class ProviderHost(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/providers-host/v1/ensure"
        assert self.headers["Authorization"] == "Bearer " + self.server.token
        assert data == self.server.package
        self.server.attempts += 1
        state = self.server.state
        if self.server.delay and state == "initializing":
            self.server.entered.set()
            assert self.server.release.wait(2)
        self.send_response(200 if state == "ready" else 503)
        self.send_header("Content-Type", "application/json")
        payload = json.dumps({"state": state}).encode()
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


def registry_row(host_id, *, capability=True, expired=False):
    expiry = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=-6 if expired else 45)
    return {
        "instance_id": host_id,
        "health": "healthy",
        "capabilities": ["authproviders.php84"] if capability else ["unrelated"],
        "expires_at": expiry.isoformat(timespec="seconds"),
        "mesh_endpoint": "https://metadata.invalid/unapproved",
    }


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main(binary, openssl):
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        cert = root / "cert.pem"
        key = root / "key.pem"
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
             "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        fixtures = {}
        hosts = []
        provider = "com.epicnova.authentication_provider.password"
        package = {"provider_id": provider, "version": "1.0.0", "sha256": "a" * 64}
        threads = []
        try:
            for index, host_id in enumerate(("host-first", "host-second")):
                token = chr(66 + index) * 43
                token_file = root / (host_id + "-token")
                token_file.write_text(token)
                host = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProviderHost)
                host.socket = tls.wrap_socket(host.socket, server_side=True)
                host.token = token
                host.package = package
                host.attempts = 0
                host.state = "ready"
                host.delay = False
                host.entered = threading.Event()
                host.release = threading.Event()
                fixtures[host_id] = host
                worker = threading.Thread(target=host.serve_forever, daemon=True)
                worker.start()
                threads.append(worker)
                hosts.append({"host_id": host_id, "origin": f"https://127.0.0.1:{host.server_port}",
                              "token_file": str(token_file), "ca_file": str(cert)})
            primary_token = "A" * 43
            (root / "primary-token").write_text(primary_token + "\n")
            roster = root / "hosts.json"
            policy = {"schema_version": 1, "hosts": hosts, "packages": [{**package, "hosts": list(fixtures)}]}
            roster.write_text(json.dumps(policy))
            registry = root / "registry.json"

            def publish(rows):
                pending = root / "new-registry.json"
                pending.write_text(json.dumps({"instances": rows}))
                pending.replace(registry)

            publish([registry_row("host-first", expired=True), registry_row("host-second")])
            bind_port = port()
            args = dict(os.environ,
                        FIXTURE_PROVIDER_REGISTRY_FILE=str(registry),
                        CELESTIA_PROVIDER_HOSTS_FILE=str(roster),
                        CELESTIA_PROVIDER_PRIMARY_TOKEN_FILE=str(root / "primary-token"),
                        CELESTIA_PROVIDER_PRIMARY_NODE_ID="root-primary",
                        CELESTIA_PROVIDER_PRIMARY_PORT=str(bind_port),
                        CELESTIA_LOCAL_INTEGRATION="1", CELESTIA_LOCAL_TEST_MODE="1")

            def call(payload, token=primary_token, path="/providers/v1/ensure"):
                with_socket = http.client.HTTPConnection("127.0.0.1", bind_port, timeout=3)
                try:
                    with_socket.request("POST", path, json.dumps(payload), {
                        "Authorization": "Bearer " + token, "Content-Type": "application/json",
                    })
                    reply = with_socket.getresponse()
                    assert reply.headers.get("Cache-Control") == "no-store"
                    body = reply.read()
                    return reply.status, json.loads(body) if body else None
                finally:
                    with_socket.close()

            with subprocess.Popen([binary], env=args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
                try:
                    assert proc.stdout.readline().strip() == "ready"
                    selection = {"provider_id": provider}
                    assert call(selection, "x" * 43)[0] == 401
                    assert call({**selection, "origin": "https://metadata.invalid"})[0] == 400
                    assert call({"provider_id": "bypass"})[0] == 404
                    assert call(selection, path="/providers/v1/verify")[0] == 404
                    assert fixtures["host-first"].attempts == fixtures["host-second"].attempts == 0

                    status, body = call(selection)
                    assert status == 200 and body == {"state": "ready", "host_id": "host-second", **package}
                    assert fixtures["host-first"].attempts == 0 and fixtures["host-second"].attempts == 1

                    remote = fixtures["host-second"]
                    remote.state = "initializing"
                    remote.delay = True
                    first_reply = []
                    first = threading.Thread(target=lambda: first_reply.append(call(selection)), daemon=True)
                    first.start()
                    assert remote.entered.wait(2)
                    assert call(selection) == (503, {"state": "initializing"})
                    remote.release.set()
                    first.join(3)
                    assert first_reply == [(503, {"state": "initializing"})]
                    assert remote.attempts == 2

                    remote.state = "unavailable"
                    assert call(selection) == (503, {"state": "unavailable"})
                    assert fixtures["host-first"].attempts == 0

                    publish([registry_row("host-first"), registry_row("host-second", capability=False)])
                    until = time.monotonic() + 13
                    while time.monotonic() < until:
                        if call(selection)[0] == 200:
                            break
                        time.sleep(0.2)
                    else:
                        assert False, "registry refresh did not select the alternate registered host"
                    assert call(selection) == (200, {"state": "ready", "host_id": "host-first", **package})
                finally:
                    proc.stdin.write("\n")
                    proc.stdin.flush()
                    assert proc.wait(timeout=6) == 0

            self_policy = {**policy, "hosts": [dict(hosts[0], host_id="root-primary"), hosts[1]]}
            roster.write_text(json.dumps(self_policy))
            rejection = subprocess.run([binary], env=args, check=False, capture_output=True, timeout=4)
            assert rejection.returncode == 1 and b"distinct" in rejection.stderr
        finally:
            for host in fixtures.values():
                host.shutdown()
                host.server_close()
            for thread in threads:
                thread.join(2)


if __name__ == "__main__":
    main(*sys.argv[1:])
