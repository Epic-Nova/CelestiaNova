import http.client
from contextlib import ExitStack
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path


with tempfile.TemporaryDirectory(prefix="gateway-tls-") as directory:
    root = Path(directory)
    certificate, key = root / "gateway.crt", root / "gateway.key"
    subprocess.run([
        sys.argv[2], "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
        "-keyout", key, "-out", certificate,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    credential = root / "verifier.token"
    credential.write_text("A" * 43, encoding="ascii")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    environment = {
        **os.environ,
        "GATEWAY_STATE_DIRECTORY": str(root / "state"),
        "INFRA_AUTHORITY_TOKEN_FILE": str(credential),
        "GATEWAY_AUTHORITY_URL": "https://127.0.0.1:1",
        "GATEWAY_HTTP_MAX_WORKERS": "8",
        "GATEWAY_HTTP_PENDING_CONNECTIONS": "16",
        "GATEWAY_BIND_ADDRESS": "127.0.0.1",
        "GATEWAY_PORT": str(port),
        "GATEWAY_DEFAULT_HOST": "gateway.example.test",
        "GATEWAY_TLS_CERT_FILE": str(certificate),
        "GATEWAY_TLS_KEY_FILE": str(key),
    }

    # A missing managed provider or ambiguous certificate source must never
    # downgrade to HTTP or silently use an unrelated file.
    for scope in ("internal", "public", "unknown"):
        for files in (True, False):
            managed = {**environment, "GATEWAY_TLS_SCOPE": scope}
            if not files:
                managed.pop("GATEWAY_TLS_CERT_FILE")
                managed.pop("GATEWAY_TLS_KEY_FILE")
            result = subprocess.run([sys.argv[1]], env=managed, input="", capture_output=True, text=True, timeout=5)
            assert result.returncode == 1 and "TLS" in result.stderr, result.stderr

    for invalid_key in ("", str(root / "missing.key")):
        result = subprocess.run([sys.argv[1]], env={**environment, "GATEWAY_TLS_KEY_FILE": invalid_key},
                                input="", capture_output=True, text=True, timeout=5)
        assert result.returncode == 1 and "TLS" in result.stderr, result.stderr
        assert "ready" not in result.stdout

    with subprocess.Popen([sys.argv[1]], env=environment, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as gateway:
        try:
            assert gateway.stdout.readline().strip() == "ready"
            plaintext = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                plaintext.request("GET", "/gateway/v1/status")
                plaintext.getresponse()
            except http.client.RemoteDisconnected:
                pass
            except http.client.BadStatusLine as alert:
                # A TLS stack can reject plaintext with a fatal TLS alert.
                # Any HTTP status line, partial HTTP response or other frame fails.
                assert alert.line.startswith("\x15\x03\x03\x00\x02\x02")
            except ConnectionResetError:
                pass
            else:
                raise AssertionError("The TLS listener answered a plaintext request")
            finally:
                plaintext.close()

            context = ssl.create_default_context(cafile=str(certificate))
            if os.environ.get("NOVA_TEST_RUST_LISTENER") == "1":
                legacy = ssl.create_default_context(cafile=str(certificate))
                legacy.maximum_version = ssl.TLSVersion.TLSv1_2
                with socket.create_connection(("127.0.0.1", port), timeout=3) as raw:
                    try:
                        legacy.wrap_socket(raw, server_hostname="127.0.0.1")
                    except ssl.SSLError:
                        pass
                    else:
                        raise AssertionError("Native Rust listener accepted TLS 1.2")
                # Incomplete handshakes must not consume application workers.
                with ExitStack() as pending:
                    for _ in range(8):
                        pending.enter_context(socket.create_connection(("127.0.0.1", port), timeout=2))
                    test = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=2)
                    pending.callback(test.close)
                    test.request("GET", "/gateway/v1/status", headers={"Host": "gateway.example.test"})
                    assert test.sock.version() == "TLSv1.3"
                    reply = test.getresponse()
                    assert reply.status == 200 and json.load(reply)["status"] == "ready"
            connection = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=3)
            try:
                connection.request("GET", "/gateway/v1/status", headers={"Host": "retired.example.test"})
                response = connection.getresponse()
                assert response.status == 404
                response.read()
                connection.request("GET", "/gateway/v1/status", headers={"Host": "gateway.example.test:443"})
                response = connection.getresponse()
                assert response.status == 200 and json.load(response)["status"] == "ready"
            finally:
                connection.close()
        finally:
            gateway.stdin.close()
            try:
                assert gateway.wait(timeout=10) == 0
            except subprocess.TimeoutExpired:
                gateway.kill()
                raise
