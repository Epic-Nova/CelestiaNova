"""Drift check for the Storage-owned explorer contract consumed by the portal."""

import json
import os
from pathlib import Path
import unittest


BASE = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((BASE / "NovaStorageService.json").read_text())["optional"]["storageExplorer"]


class StorageExplorerContract(unittest.TestCase):
    def test_only_reviewed_bindings_are_published(self):
        self.assertEqual((SCHEMA["schema"], SCHEMA["surface"], SCHEMA["network"]), (2, "storage", "internal"))
        self.assertEqual(SCHEMA["create"]["fields"], ["name", "source"])
        self.assertEqual(SCHEMA["remove"]["fields"], [])
        self.assertEqual([source["binding"] for source in SCHEMA["sources"]], ["package", "package", "cdn:public"])
        self.assertEqual(SCHEMA["files"]["maxWebsiteBytes"], 16 * 1024 * 1024)
        self.assertNotIn("://", json.dumps(SCHEMA))

    def test_portal_mirror(self):
        checkout = Path(os.environ.get("NOVA_WEB_FOUNDATION_CHECKOUT", BASE.parents[4] / "Nova-Web-Foundation"))
        if not checkout.exists() and "NOVA_WEB_FOUNDATION_CHECKOUT" not in os.environ:
            self.skipTest("Run with a sibling Web Foundation checkout to compare the portal mirror")
        mirror = checkout / "apps/network-portal/src/schemas/storage-contract.json"
        self.assertEqual(json.loads(mirror.read_text()), SCHEMA)


if __name__ == "__main__":
    unittest.main()
