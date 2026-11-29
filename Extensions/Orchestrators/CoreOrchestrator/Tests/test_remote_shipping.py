import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / "Content/InfrastructureBoot/scripts/remote-shipping.py"
SPEC = importlib.util.spec_from_file_location("remote_shipping", SCRIPT)
shipping = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(shipping)


class RemoteShippingTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.bundle = self.root / "bundle"
        self.staged = self.root / "staged"
        self.staged.mkdir()
        self.request_path = self.root / "request"
        self.files = {
            shipping.EXECUTABLE: b"\x7fELF\x02\x01\x01" + b"\0" * 11 + b"\x3e\0" + b"executable fixture",
            shipping.PROFILE: json.dumps({"schema_version": 1, "requested": ["keyforge"],
                                          "extensions": ["httpagent", "keyforge"]}).encode(),
            "share/celestianova/systemd/celestianova.service": b"unit fixture",
            "Extensions/Core/KeyForge/KeyForge.json": b'{"id":"keyforge","file":"libKeyForge.so"}',
            "Extensions/Core/HTTPAgent/HTTPAgent.json": b'{"id":"httpagent","file":"libHTTPAgent.so"}',
            "Binaries/libHTTPAgent-Production.so": b"dependency fixture",
            "Binaries/libKeyForge-Production.so": b"role fixture",
            "Binaries/libNovaCore-Production.so": b"core fixture",
        }
        for name, data in self.files.items():
            path = self.bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.inventory = "".join(f"{hashlib.sha256(data).hexdigest()}  ./{name}\n"
                                 for name, data in sorted(self.files.items())).encode()
        (self.bundle / shipping.INVENTORY).write_bytes(self.inventory)
        self.approval = {"version": 1, "host": "keyforge.example", "role": "keyforge", "platform": "linux-amd64",
                         "plan_sha256": "a" * 64, "sha256sums_sha256": hashlib.sha256(self.inventory).hexdigest()}

    def transfer_bytes(self):
        shipping.pack(self.bundle, self.request_path, self.approval)
        return self.request_path.read_bytes()

    def test_stages_exact_packages_and_retries_without_mutating_existing_release(self):
        data = self.transfer_bytes()
        for _ in range(2):
            receipt = shipping.receive(io.BytesIO(data), self.approval, self.staged, "linux-amd64")
            self.assertEqual(receipt, {"status": "staged", **self.approval})
        destination, = self.staged.iterdir()
        self.assertEqual((destination / "Binaries/libHTTPAgent-Production.so").read_bytes(), b"dependency fixture")
        (destination / "Binaries/libHTTPAgent-Production.so").write_bytes(b"wrong")
        with self.assertRaisesRegex(shipping.ShippingError, "Existing staged release differs"):
            shipping.receive(io.BytesIO(data), self.approval, self.staged, "linux-amd64")
        self.assertEqual((destination / "Binaries/libHTTPAgent-Production.so").read_bytes(), b"wrong")

    def test_rejects_wrong_host_plan_platform_and_tampering(self):
        data = self.transfer_bytes()
        for approval, platform in (({**self.approval, "host": "other.example"}, "linux-amd64"),
                                   ({**self.approval, "plan_sha256": "b" * 64}, "linux-amd64"),
                                   (self.approval, "linux-arm64")):
            with self.assertRaisesRegex(shipping.ShippingError, "no matching approved request"):
                shipping.receive(io.BytesIO(data), approval, self.staged, platform)
        changed = data.replace(b"dependency fixture", b"Dependency fixture", 1)
        self.assertNotEqual(data, changed)
        with self.assertRaises(zipfile.BadZipFile):
            shipping.receive(io.BytesIO(changed), self.approval, self.staged, "linux-amd64")
        self.assertEqual(list(self.staged.iterdir()), [])

    def test_rechecks_approval_before_publishing(self):
        data = self.transfer_bytes()
        revoked = {**self.approval, "plan_sha256": "b" * 64}
        with self.assertRaisesRegex(shipping.ShippingError, "approval changed during transfer"):
            shipping.receive(io.BytesIO(data), self.approval, self.staged, "linux-amd64", lambda: (revoked, self.staged))
        self.assertEqual(list(self.staged.iterdir()), [])

    def test_does_not_replace_an_existing_empty_directory(self):
        data = self.transfer_bytes()
        destination = self.staged / ("keyforge-" + self.approval["sha256sums_sha256"])
        destination.mkdir()
        with self.assertRaises(FileNotFoundError):
            shipping.receive(io.BytesIO(data), self.approval, self.staged, "linux-amd64")
        self.assertEqual(list(destination.iterdir()), [])

    def test_rejects_archive_paths_and_unapproved_metadata(self):
        header = json.dumps(self.approval).encode() + b"\n"
        for name, match in (("../escape", "archive entries"), ("Binaries/extra", "exactly match"),
                            ("Content/Logs/private.json", "archive entries"), ("Content/activity.log", "archive entries")):
            payload = io.BytesIO(header)
            payload.seek(0, io.SEEK_END)
            with zipfile.ZipFile(payload, "w") as archive:
                archive.writestr(shipping.INVENTORY, self.inventory)
                archive.writestr(name, b"unexpected")
            payload.seek(0)
            with self.assertRaisesRegex(shipping.ShippingError, match):
                shipping.receive(payload, self.approval, self.staged, "linux-amd64")
        self.assertEqual(list(self.staged.iterdir()), [])

    def test_sender_rejects_untracked_files_and_a_role_mismatch(self):
        extra = self.bundle / "extra"
        extra.touch()
        with self.assertRaisesRegex(shipping.ShippingError, "do not match the approved inventory"):
            self.transfer_bytes()
        self.assertFalse(self.request_path.exists())
        extra.unlink()
        with self.assertRaisesRegex(shipping.ShippingError, "does not match the selected role"):
            shipping.pack(self.bundle, self.request_path, {**self.approval, "role": "gateway"})
        self.assertFalse(self.request_path.exists())

    def test_rejects_an_approved_inventory_missing_a_declared_dependency_library(self):
        library = "Binaries/libHTTPAgent-Production.so"
        (self.bundle / library).unlink()
        listing = b"".join(line for line in self.inventory.splitlines(keepends=True)
                           if not line.endswith(library.encode() + b"\n"))
        (self.bundle / shipping.INVENTORY).write_bytes(listing)
        approval = {**self.approval, "sha256sums_sha256": hashlib.sha256(listing).hexdigest()}
        with self.assertRaisesRegex(shipping.ShippingError, "omits an included module"):
            shipping.pack(self.bundle, self.request_path, approval)
        self.assertFalse(self.request_path.exists())


if __name__ == "__main__":
    unittest.main()
