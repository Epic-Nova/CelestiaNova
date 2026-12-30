"""Loopback-only checks. Never load a BPF program or modify an interface."""
import asyncio
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import unittest

import health


class Policy(unittest.TestCase):
    def test_pair(self):
        manifest = json.loads((Path(__file__).resolve().parents[1] / "regions.example.json").read_text())
        self.assertEqual(health.pair(manifest, "fra-a", "fra-b", manifest["vip"])[1].address, "192.0.2.11")
        for peer, vip in (("fra-a", manifest["vip"]), ("iad-b", manifest["vip"]),
                          ("fra-b", "203.0.113.11")):
            with self.assertRaises(ValueError):
                health.pair(manifest, "fra-a", peer, vip)

    def test_admission(self):
        target = health.Admission(17)
        self.assertEqual([target.update(x) for x in [True, True, False, True, True]], [0, 17, 0, 0, 17])
        drained = health.Admission(0)
        self.assertEqual([drained.update(True) for _ in range(3)], [0, 0, 0])
        for bad in (-1, 1001):
            with self.assertRaises(ValueError):
                health.Admission(bad)


class Status(unittest.TestCase):
    def test_https(self):
        with tempfile.TemporaryDirectory() as root:
            cert, key = Path(root) / "tls.crt", Path(root) / "tls.key"
            subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "ec",
                            "-pkeyopt", "ec_paramgen_curve:prime256v1", "-days", "1",
                            "-subj", "/CN=test", "-addext", "subjectAltName=DNS:" + health.edge.HOST,
                            "-out", str(cert), "-keyout", str(key)], check=True,
                           stderr=subprocess.PIPE)
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.minimum_version = ssl.TLSVersion.TLSv1_3
            server.load_cert_chain(cert, key)
            client = ssl.create_default_context(cafile=str(cert))
            client.minimum_version = ssl.TLSVersion.TLSv1_3
            asyncio.run(self.requests(server, client))

    async def requests(self, server, client):
        async def handler(reader, writer):
            try:
                request = await reader.readuntil(b"\r\n\r\n")
                if request.startswith(b"GET /gateway/v1/status HTTP/1.1\r\n"):
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: " +
                                 str(len(body)).encode() + b"\r\n\r\n" + body)
                    await writer.drain()
            finally:
                writer.close()

        listener = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=server)
        async with listener:
            port = listener.sockets[0].getsockname()[1]
            for body, expected in ((b'{"status":"ready","schema_version":1}', True),
                                   (b'{"status":"starting","schema_version":1}', False),
                                   (b'{"status":"ready","schema_version":2}', False),
                                   (b'{"status":"ready","status":"ready","schema_version":1}', False),
                                   (b'{', False), (b' ' * 17000, False)):
                self.assertEqual(await health.healthy("127.0.0.1", client, local=False,
                                                      port=port), expected)
            body = b'{"status":"ready","schema_version":1}'
            untrusted = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            self.assertFalse(await health.healthy("127.0.0.1", untrusted, local=False, port=port))
