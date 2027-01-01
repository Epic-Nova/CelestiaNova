import concurrent.futures
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import sys

KIT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(KIT),
    str(
        KIT.parents[1]
        / "Extensions/Services/Infrastructure/NovaPackageService/Content/Runtime"
    ),
]
from promotion import STAGES, Ladder, required


class PromotionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "policy.json"
        self.identity = dict(
            service="net.epicnova.auth", version="1.0.0", sha256="a" * 64
        )
        self.manifest = dict(
            packageId=self.identity["service"],
            version="1.0.0",
            package={"sha256": "a" * 64},
        )
        actors = {
            "dev": ("alice", "developer"),
            "other": ("bob", "developer"),
            "ci": ("tests", "ci"),
            "monitor": ("ops", "monitor"),
            "manager": ("carol", "release-manager"),
            "same": ("alice", "release-manager"),
            "publisher": ("agent", "publisher"),
        }
        clients = {}
        for cert, (subject, role) in actors.items():
            token = self.root / cert
            token.write_text(self.token(cert))
            token.chmod(0o600)
            clients[hashlib.sha256(cert.encode()).hexdigest()] = dict(
                id=subject,
                role=role,
                services=[self.identity["service"]],
                stages=STAGES,
                token_file=str(token),
            )
        self.path.write_text(
            json.dumps(dict(database=str(self.root / "ladder.sqlite"), clients=clients))
        )
        self.path.chmod(0o600)
        self.clock = patch("promotion.time.time", return_value=1000)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.gate = Ladder(self.path, STAGES[0])
        self.publish(0)

    @staticmethod
    def token(cert):
        return hashlib.sha256(cert.encode() + b"-test").hexdigest()

    def publish(self, step, manifest=None):
        listener = Ladder(self.path, STAGES[step])
        with closing(sqlite3.connect(self.root / ("pkg-" + str(step)))) as db, db:
            db.execute("BEGIN IMMEDIATE")
            listener.publication(
                db, b"dev" if step == 0 else b"publisher", manifest or self.manifest
            )

    def send(self, cert, action, step=None, **extra):
        data = dict(self.identity, action=action)
        if step is not None:
            data.update(stage=STAGES[step], proof="e" * 64)
        data.update(extra)
        return self.gate.request(cert.encode(), self.token(cert), data)

    def attest(self, step, ok=True):
        return self.send(
            "ci" if step < 8 else "monitor",
            "attest",
            step,
            checks=dict.fromkeys(required(step), ok),
        )

    def test_only_a_managed_private_registry_accepts_desktop_intake(self):
        body = dict(action="intake", service=self.identity["service"])
        self.assertEqual(
            self.gate.request(b"dev", self.token("dev"), body)["stage"], STAGES[0]
        )
        with self.assertRaises(PermissionError):
            Ladder(self.path, STAGES[-1]).request(b"dev", self.token("dev"), body)
        with self.assertRaises(PermissionError):
            self.gate.request(b"manager", self.token("manager"), body)

    def test_exactly_one_service_and_no_skips_or_changes(self):
        for target in (1, 4, 8, 9):
            with self.assertRaises(PermissionError):
                self.publish(target)
        for override in [
            dict(service="net.epicnova.gateway"),
            dict(sha256="e" * 64),
            dict(services=["auth", "gateway"]),
            dict(role="release-manager"),
        ]:
            with self.assertRaises(PermissionError):
                self.send("dev", "status", **override)
        with self.assertRaises(PermissionError):
            self.send("dev", "attest", 0, checks=dict.fromkeys(required(0), True))
        self.attest(0)
        self.send("dev", "promote", 0)
        with self.assertRaises(PermissionError):
            self.publish(1, dict(self.manifest, package={"sha256": "f" * 64}))
        with self.assertRaises(PermissionError):
            self.attest(1)

    def test_failure_freshness_identity_replay(self):
        self.attest(0)
        self.attest(0, False)
        with self.assertRaises(PermissionError):
            self.send("dev", "promote", 0)
        self.attest(0)
        with self.assertRaises(PermissionError):
            self.send("other", "promote", 0)
        with self.assertRaises(PermissionError):
            self.send("dev", "promote", 0, proof="b" * 64)
        self.now.return_value += 86401
        with self.assertRaises(PermissionError):
            self.send("dev", "promote", 0)
        self.attest(0)

        def advance(_):
            try:
                self.send("dev", "promote", 0)
                return True
            except PermissionError:
                return False

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(advance, range(2))), 1)

    def test_end_to_end_another_manager_after_healthy_canary(self):
        for step in range(8):
            self.assertEqual(self.send("dev", "status")["stage"], STAGES[step])
            self.attest(step)
            self.send("dev" if step < 3 else "manager", "promote", step)
            self.publish(step + 1)
        with self.assertRaises(PermissionError):
            self.attest(8)
        self.now.return_value += 301
        self.attest(8)
        with self.assertRaises(PermissionError):
            self.send("same", "approve", 8)
        with self.assertRaises(PermissionError):
            self.send("manager", "promote", 8)
        self.now.return_value += 301
        with self.assertRaises(PermissionError):
            self.send("manager", "approve", 8)
        self.attest(8)
        self.send("manager", "approve", 8)
        self.publish(9)
        self.assertTrue(self.send("dev", "status")["approved"])
        self.assertIsNone(self.send("dev", "status")["next"])
