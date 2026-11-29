from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from celestia_release import ReleaseError, TestHmacSigner, install, pack, read_json, rollback, safe_extract


class FakeExecutor:
    def __init__(self, fail_kind: str | None = None) -> None:
        self.commands: list[list[str]] = []
        self.fail_kind = fail_kind

    def run(self, command: list[str], cwd: pathlib.Path, env: dict[str, str]) -> None:
        self.commands.append(command)
        if self.fail_kind and self.fail_kind in command:
            raise ReleaseError("simulated runtime failure")


class ReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        test_temp = pathlib.Path(__file__).resolve().parents[1] / ".test-tmp"
        test_temp.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=test_temp)
        self.root = pathlib.Path(self.temp.name)
        self.source = self.root / "source"; self.source.mkdir()
        (self.source / "docker").mkdir(); (self.source / "docker" / "compose.yml").write_text("services: {}\n", encoding="utf-8")
        (self.source / "app.txt").write_text("v1\n", encoding="utf-8")
        (self.source / ".env").write_text("MUST_NOT_SHIP=yes\n", encoding="utf-8")
        self.deployment = self.root / "deployment.json"
        self.env_file = self.root / "server.env"; self.env_file.write_text("APP_KEY=test-only\n", encoding="utf-8")
        self.signer = TestHmacSigner(b"unit-test-key-not-production")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def manifest(self, version: str) -> dict:
        return {
            "schemaVersion": "1.0", "packageId": "net.epicnova.test", "version": version,
            "runtime": {"kind": "docker-compose", "projectName": "celestia-test", "composeFiles": ["docker/compose.yml"]},
            "artifacts": [{"id": "app", "kind": "source-build", "path": "."}],
            "operations": [{"kind": "compose-config"}, {"kind": "compose-build"}, {"kind": "compose-up"}, {"kind": "laravel-migrate", "service": "app"}],
            "healthChecks": [{"kind": "compose-service", "service": "app"}],
            "secrets": {"mode": "external-env-file", "requiredKeys": ["APP_KEY"]},
            "migration": {"policy": "forward-only", "rollbackRequiresDatabaseRestore": True},
            "rollback": {"supported": True, "retainReleases": 3},
        }

    def build(self, version: str) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
        self.deployment.write_text(json.dumps(self.manifest(version)), encoding="utf-8")
        package = self.root / f"release-{version}.zip"; release = self.root / f"release-{version}.json"; signature = self.root / f"release-{version}.asc"
        pack(self.source, self.deployment, package, release, "stable", "linux-amd64", "1.0.0", 30)
        self.signer.sign(release, signature)
        return package, release, signature

    def test_reproducible_package_excludes_secrets(self) -> None:
        first, _, _ = self.build("1.0.0")
        second = self.root / "second.zip"; second_release = self.root / "second.json"
        pack(self.source, self.deployment, second, second_release, "stable", "linux-amd64", "1.0.0", 30)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as archive:
            self.assertNotIn("payload/.env", archive.namelist())

    def test_checksum_tampering_is_rejected(self) -> None:
        package, _, _ = self.build("1.0.0")
        with zipfile.ZipFile(package, "a") as archive:
            archive.writestr("payload/app.txt", "tampered")
        with self.assertRaises(ReleaseError): safe_extract(package, self.root / "extract")

    def test_install_update_and_anti_replay(self) -> None:
        package, release, signature = self.build("1.0.0")
        executor = FakeExecutor()
        install(release, signature, package, self.root / "host", self.env_file, self.signer, executor, lambda *_: None)
        package2, release2, signature2 = self.build("1.1.0")
        install(release2, signature2, package2, self.root / "host", self.env_file, self.signer, executor, lambda *_: None)
        self.assertEqual(read_json(self.root / "host" / "state.json")["packages"]["net.epicnova.test"]["version"], "1.1.0")
        with self.assertRaises(ReleaseError): install(release, signature, package, self.root / "host", self.env_file, self.signer, executor, lambda *_: None)
        rollback("net.epicnova.test", self.root / "host", self.env_file, executor)
        self.assertEqual(read_json(self.root / "host" / "state.json")["packages"]["net.epicnova.test"]["version"], "1.0.0")

    def test_failed_health_rolls_back_pointer(self) -> None:
        package, release, signature = self.build("1.0.0")
        executor = FakeExecutor(); host = self.root / "host"
        install(release, signature, package, host, self.env_file, self.signer, executor, lambda *_: None)
        package2, release2, signature2 = self.build("1.1.0")
        with self.assertRaises(ReleaseError):
            install(release2, signature2, package2, host, self.env_file, self.signer, executor, lambda *_: (_ for _ in ()).throw(ReleaseError("unhealthy")))
        self.assertEqual(read_json(host / "current" / "net.epicnova.test.json")["version"], "1.0.0")


if __name__ == "__main__":
    unittest.main()
