"""Load the installed Rust extension through the real Celestia registry and KeyForge."""
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time


def check(package, work):
    name = "gateway.example.test"
    vault, pki, logs = (work / n for n in ("credentials", "pki", "logs"))
    for directory in (vault, pki, logs):
        directory.mkdir(mode=0o700)
    (vault / "keyforge_pki-ca-password").write_text(secrets.token_hex(32))
    token = work / "identity"
    token.write_text(secrets.token_urlsafe(32))
    env = dict(PATH=os.environ["PATH"], HOME=str(work), CELESTIA_LOG_DIRECTORY=str(logs),
               CREDENTIALS_DIRECTORY=str(vault), KEYFORGE_PKI_ROOT=str(pki),
               LD_LIBRARY_PATH=f"{package}/Binaries:{package}/lib")
    exe = str(package / "bin/CelestiaNova")
    args = ["--status-file", str(work / "status.json")]
    subprocess.run([exe, "--run-once", "--load-extension", "keyforge", *args,
                    "--keyforge-ca", "init"], cwd=package, env=env, timeout=20, check=True)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    ctx = ssl.create_default_context(cafile=str(pki / "authority/ca.pem"))
    env.update(CELESTIA_LOCAL_INTEGRATION="1", GATEWAY_STATE_DIRECTORY=str(work / "state"), GATEWAY_TLS_SCOPE="internal",
               GATEWAY_AUTHORITY_URL="https://127.0.0.1:1", GATEWAY_DEFAULT_HOST=name,
               INFRA_AUTHORITY_TOKEN_FILE=str(token), GATEWAY_PORT=str(port))
    with subprocess.Popen([exe, "--service-mode", "--load-extension", "novagatewayservice",
                           *args], env=env, cwd=package) as proc:
        try:
            until = time.monotonic() + 15
            while proc.poll() is None and time.monotonic() < until:
                try:
                    sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                except ConnectionRefusedError:
                    time.sleep(.1)
                    continue
                with sock, ctx.wrap_socket(sock, server_hostname=name) as stream:
                    assert stream.version() == "TLSv1.3"
                    stream.sendall(f"GET /infrastructure/v1/catalog HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode())
                    response = http.client.HTTPResponse(stream)
                    response.begin()
                    assert response.status == 200
                    items = json.load(response)["data"]["offerings"]
                    assert {"mesh-registry", "fleet-registry", "package-service", "gateway-pool"} <= {r["id"] for r in items}
                # Six credential attempts spend only their own socket budget.
                # No upstream or valid credentials are needed in this fixture.
                for i in range(6):
                    with socket.create_connection(("127.0.0.1", port), timeout=3) as raw:
                        with ctx.wrap_socket(raw, server_hostname=name) as wire:
                            wire.sendall((f"POST /api/auth/v1/authentication/login HTTP/1.1\r\nHost: {name}\r\n"
                                          f"X-Forwarded-For: 192.0.2.{i}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").encode())
                            with http.client.HTTPResponse(wire) as answer:
                                answer.begin()
                                assert answer.status == (429 if i == 5 else 404), answer.status
                                if i == 5:
                                    assert int(answer.headers["Retry-After"]) > 0
                # Exercise a second declared dependency over the SDK. No live
                # upstream is present in this isolated network namespace.
                for local_host, status in (("bad.example.test", 403), ("localhost:9081", 503)):
                    client = http.client.HTTPConnection("127.0.0.1", 9081, timeout=2)
                    try:
                        client.request("GET", "/_celestia/health", headers={"Host": local_host})
                        answer = client.getresponse()
                        assert answer.status == status, answer.status
                        if status == 503:
                            assert json.load(answer)["ingress_policy"] is True
                    finally:
                        client.close()
                break
            else:
                raise RuntimeError("Gateway extension did not become ready")
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                assert proc.wait(timeout=12) == 0
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
    print("PASS installed Celestia SDK v2, managed KeyForge TLS 1.3, catalog, ValveCore, loopback firewall and shutdown")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as root:
        check(Path(sys.argv[1]).resolve(), Path(root))
