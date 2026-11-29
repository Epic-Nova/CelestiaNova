import http.client
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import daemon


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL certificate fixture")
class PrimaryTlsTests(unittest.TestCase):
    def test_private_bridge_and_loopback_health_verify_the_provisioned_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key = Path(directory) / "bridge.crt", Path(directory) / "bridge.key"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=primary.example.test", "-addext", "subjectAltName=DNS:primary.example.test",
                            "-keyout", key, "-out", certificate],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            env = {"CELESTIA_PRIMARY_TLS_CERT_FILE": str(certificate),
                   "CELESTIA_PRIMARY_TLS_KEY_FILE": str(key), "SSL_CERT_FILE": str(certificate),
                   "CELESTIA_PRIMARY_TLS_HEALTH_HOST": "primary.example.test"}
            with patch.dict(os.environ, env), patch.object(daemon, "observe_native", return_value="fixture"):
                context = daemon.bridge_tls_context()
                self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
                eligibility = {"schema_version": 1, "environment": "production", "deployment": "release", "instances": []}
                with daemon.StatusServer(("127.0.0.1", 0), daemon.StatusHandler, context) as server:
                    server.worker = Mock(poll=Mock(return_value=None))
                    server.topology = Mock(routing_eligibility=Mock(return_value=eligibility))
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        with patch.object(daemon, "BRIDGE_PORT", server.server_port):
                            self.assertEqual(daemon.healthcheck(), 0)
                            with patch.dict(os.environ, {"CELESTIA_PRIMARY_TLS_HEALTH_HOST": "wrong.example.test"}):
                                self.assertEqual(daemon.healthcheck(), 1)
                        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                        try:
                            connection.request("GET", "/routing/eligibility")
                            with self.assertRaises(OSError):
                                connection.getresponse()
                        finally:
                            connection.close()
                    finally:
                        server.shutdown()
                        thread.join()
