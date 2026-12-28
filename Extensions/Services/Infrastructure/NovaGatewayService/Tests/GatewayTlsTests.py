import http.client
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
            except OSError:
                pass
            else:
                raise AssertionError("The TLS listener answered a plaintext request")
            finally:
                plaintext.close()

            context = ssl.create_default_context(cafile=str(certificate))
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
