import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import sys

KIT = Path(__file__).resolve().parents[1]
EXT = KIT.parents[1] / "Extensions"
sys.path[:0] = [
    str(KIT),
    str(EXT / "Core/KeyForge/Content/Runtime"),
    str(EXT / "Services/NovaServices/NovaStorageService/Content/Runtime"),
]
import nova_extension
import dashboard_signing
import storage_transfers as storage


class Store:
    def __init__(self, body):
        self.body = body

    def head_object(self, **params):
        return {
            "ContentLength": len(self.body),
            "ChecksumSHA256": base64.b64encode(
                hashlib.sha256(self.body).digest()
            ).decode(),
        }


class DashboardRelease(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.body = b"onmessage=()=>postMessage([])"
        digest = hashlib.sha256(self.body).hexdigest()
        self.spec = dict(
            id="net.epicnova.dashboard.dns",
            version="1.0.0",
            schema=2,
            sha256=digest,
            surface="dns",
            title="DNS",
            capabilities=["note"],
        )
        self.actor = dict(
            id="team",
            roles=["release-manager"],
            destinations=[["net", "production", "release"]],
            operations=["approve", "verify", "upload", "download"],
            kinds=["dashboard", "package", "spds"],
            approved_digests=[digest],
            modules=[self.spec["id"]],
        )
        self.data = dict(
            kind="dashboard",
            operation="approve",
            network="net",
            environment="production",
            deployment="release",
            sha256=digest,
            size=len(self.body),
            extension=self.spec,
        )

    def test_isolated_immutable_bundle_with_content(self):
        source = self.root / "source"
        source.mkdir()
        (source / "extension.json").write_text(json.dumps(self.spec))
        script = source / (self.spec["sha256"] + ".js")
        script.write_bytes(self.body)
        content = self.root / "content"
        content.mkdir()
        (content / "help.md").write_text("Notes")
        target = self.root / "dns"
        manifest = nova_extension.pack(source, target, content)
        self.assertEqual(manifest["packageId"], self.spec["id"])
        nova_extension.release.safe_extract(target / "package.zip", self.root / "out")
        self.assertTrue((self.root / "out/payload/content/help.md").exists())
        with self.assertRaises(ValueError):
            nova_extension.pack(source, target)
        (content / ".env").write_text("forbidden")
        with self.assertRaises(ValueError):
            nova_extension.pack(source, self.root / "secrets", content)
        script.write_bytes(b"edited")
        with self.assertRaises(ValueError):
            nova_extension.metadata(source)

    def test_release_requires_all_boundaries(self):
        actor = self.actor
        self.assertTrue(storage.policy(actor, self.data).startswith("dashboard/"))
        for changes in (
            {"roles": ["trusted-developer"]},
            {"approved_digests": []},
            {"modules": []},
            {"destinations": []},
        ):
            with self.assertRaises(ValueError):
                storage.policy(dict(actor, **changes), self.data)
        with self.assertRaises(ValueError):
            storage.transfer(actor, self.data, Store(b"x"), "web", lambda _: b"x")
        with self.assertRaises(ValueError):
            storage.provider({"backend": "aws", "region": "eu-central-1"}, "package")
        private = dict(self.data, kind="package", operation="upload")
        self.assertIn(
            "/team/", storage.policy(dict(actor, roles=["developer"]), private)
        )
        with self.assertRaises(ValueError):
            storage.policy(actor, dict(private, kind="spds"))
        scoped = dict(actor, roles=["spds-workload"], account="a", application="app")
        self.assertIn(
            "/app/a/", storage.policy(scoped, dict(private, kind="spds", account="b"))
        )

    def test_keyforge_verifies_operator_approval_independently(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        config = {
            "releases": [
                dict(
                    self.spec,
                    publisher="team",
                    network="net",
                    environment="production",
                    deployment="release",
                )
            ]
        }

        def signer(raw):
            dashboard_signing.authorize(config, raw)
            return key.sign(raw)

        result = storage.transfer(
            self.actor, self.data, Store(self.body), "web", signer
        )
        key.public_key().verify(
            base64.b64decode(result["signature"]), result["manifest"].encode()
        )
        config["releases"] = []
        with self.assertRaises(PermissionError):
            signer(result["manifest"].encode())

    @patch.dict(
        "os.environ",
        {"AWS_ACCESS_KEY_ID": "fixture", "AWS_SECRET_ACCESS_KEY": "test-only"},
    )
    def test_direct_transfer_signs_length_checksum_and_create_only(self):
        cfg = dict(
            backend="local",
            endpoint="https://objects.example.test",
            region="eu-central-1",
            buckets={"dashboard": "public"},
        )
        store, bucket = storage.provider(cfg, "dashboard")
        data = dict(self.data, operation="upload")
        ticket = storage.transfer(self.actor, data, store, bucket)
        url = urlsplit(ticket["url"])
        self.assertEqual(url.hostname, "objects.example.test")
        self.assertEqual(url.path, "/public/dashboard/" + data["sha256"] + ".js")
        params = parse_qs(url.query)
        self.assertEqual(params["X-Amz-Expires"], ["120"])
        for header in ("content-length", "if-none-match", "x-amz-checksum-sha256"):
            self.assertIn(header, params["X-Amz-SignedHeaders"][0])

    def test_pinned_mtls_metadata_and_uncredentialed_direct_upload(self):
        import http.server
        import ssl
        import subprocess
        import threading
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = self.root / "tls.key"
        cert = self.root / "tls.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            stderr=subprocess.DEVNULL,
            check=True,
        )
        client = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        cfg = dict(
            cert=str(cert),
            key=str(key),
            ca=str(cert),
            object_ca=str(cert),
            network="net",
            environment="production",
            deployment="release",
            catalog=str(self.root / "catalog.json"),
            signer_public_key=str(self.root / "public.pem"),
        )
        evidence = []
        store = Store(b"")

        class Object(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_PUT(self):
                evidence.append(
                    (
                        self.path,
                        self.connection.getpeercert(),
                        self.headers.get("Authorization"),
                    )
                )
                store.body = self.rfile.read(int(self.headers["content-length"]))
                self.send_response(201)
                self.end_headers()

        def start(handler, mutual):
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            ctx.load_verify_locations(cert)
            ctx.verify_mode = ssl.CERT_REQUIRED if mutual else ssl.CERT_OPTIONAL
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
            server.config = {
                "clients": {client: self.actor},
                "origin": {},
                "signing_socket": "fixture",
            }
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return "https://127.0.0.1:" + str(server.server_port)

        cfg.update(
            storage=start(storage.Metadata, True), object_origin=start(Object, False)
        )
        store.generate_presigned_url = lambda *args, **kwargs: (
            cfg["object_origin"] + "/object"
        )
        path = self.root / (self.spec["sha256"] + ".js")
        path.write_bytes(self.body)
        (self.root / "extension.json").write_text(json.dumps(self.spec))
        signer = Ed25519PrivateKey.generate()
        Path(cfg["signer_public_key"]).write_bytes(
            signer.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        with (
            patch.object(storage, "provider", return_value=(store, "web")),
            patch.object(
                dashboard_signing,
                "sign_release",
                side_effect=lambda _, raw: signer.sign(raw),
            ),
        ):
            self.assertTrue(
                nova_extension.stage(cfg, self.root, "dashboard")["verified"]
            )
            self.assertEqual(evidence, [("/object", None, None)])
            self.assertEqual(
                nova_extension.stage(cfg, self.root, "dashboard", True)["surface"],
                "dns",
            )
        self.assertIn("dns", json.loads(Path(cfg["catalog"]).read_text())["releases"])
