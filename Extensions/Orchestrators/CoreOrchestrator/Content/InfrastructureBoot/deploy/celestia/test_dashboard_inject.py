"""Releases are immutable. Portal destinations come exclusively from trusted settings."""
import base64
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

import dashboard_inject as inject
import dashboard_sites as sites
from server_registry import private_json


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.legal = "https://legal.example.test/notice?source=customer&locale=en"
        self.account = "https://id.example.test/network/?account-settings=open"
        self.cfg = {"integrations": {"legal_url": self.legal, "account_url": self.account}}
        self.home = self.root / "index.html"
        self.original = b'<html lang="en"><body>Example</body></html>'
        self.home.write_bytes(self.original)

    def test_explicit_opt_in_and_default_locations(self):
        self.assertEqual(inject.fields({}), [])
        self.assertEqual([f["id"] for f in inject.fields(self.cfg)], ["legal", "legal_page", "account", "account_page"])
        choices = {"legal": "Off", "account": "Off"}
        self.assertEqual(inject.selection(self.cfg, choices), {})
        inject.apply(self.cfg, choices, self.root)
        self.assertEqual(self.original, self.home.read_bytes())
        impressum = self.root / "impressum.html"
        impressum.write_bytes(self.original)
        inject.apply(self.cfg, {"account": "On", "legal": "On"}, self.root)
        self.assertIn(self.account, self.home.read_text())
        self.assertNotIn("legal.example", self.home.read_text())
        page = impressum.read_text()
        self.assertIn("customer&amp;locale=en", page)
        self.assertTrue(page.endswith("</aside></body></html>"))
        self.assertNotIn("script", page)
        self.assertNotIn(self.account, page)

    def test_nested_marker_and_explicit_other_page(self):
        sub = self.root / "about"
        sub.mkdir()
        target = sub / "details.html"
        target.write_bytes(b"<body>First\r\n<!-- nova:account -->Last</body>")
        inject.apply(self.cfg, {"legal": "On", "account": "On", "legal_page": "about/details.html"}, self.root)
        self.assertEqual(self.home.read_bytes(), self.original)
        self.assertIn(b'First\r\n<a data-nova="account"', target.read_bytes())
        self.assertIn(b'Last<aside data-nova="legal"', target.read_bytes())
        self.assertIn('rel="noopener noreferrer"', target.read_text())

    def test_malformed_destinations_and_paths_fail_closed(self):
        for url in ("http://id.example.test/", "https://a@customer.test", "https://id.example.test/#x",
                    "https://example.test/\n", 'https://example.test/"><script>', "javascript:alert(1)"):
            with self.assertRaises(ValueError):
                inject.fields({"integrations": {"legal_url": url}})
        with self.assertRaises(ValueError):
            inject.fields({"integrations": {"account_url": "https://id.example.test/forward"}})
        with self.assertRaises(ValueError):
            inject.apply({}, {"account": "On"}, self.root)
        with self.assertRaises(ValueError):
            inject.apply(self.cfg, {"account": self.account}, self.root)
        for page in ("../index.html", "/x.html", "bad.js", "folder\\x.htm", "absent.html"):
            with self.assertRaises(ValueError):
                inject.apply(self.cfg, {"account": "On", "account_page": page}, self.root)
        self.assertEqual(self.home.read_bytes(), self.original)
        (self.root / "alias.html").symlink_to(self.home)
        with self.assertRaises(ValueError):
            inject.apply(self.cfg, {"account": "On"}, self.root)

    def test_unsafe_comment_contexts_and_duplicates_refused(self):
        for context in ("<script>{}</script>", '<a href="{}">link</a>', "<textarea>{}</textarea>",
                        "<style>{}</style>", "<title>{}</title>", "<svg>{}</svg>", "{}{}"):
            content = context.replace("{}", "<!-- nova:account -->")
            self.home.write_text(content)
            with self.assertRaises(ValueError):
                inject.apply(self.cfg, {"account": "On"}, self.root)
            self.assertEqual(self.home.read_text(), content)

    def test_integrated_staging_preserves_source_digest_and_first_release(self):
        cfg = dict(self.cfg, root=str(self.root), zones={"example.test": {
            "network": "third", "subdomains": True, "nameservers": ["ns.example.test"],
            "addresses": ["192.0.2.1"]}})
        domain, account = "one.example.test", "12345678-1000-4000-8000-0123456789ab"
        def do(command, rid, data):
            _, state = sites.prepare(cfg, {"third"}, account, rid, command, data)
            sites.confirm(cfg, {"third"}, account, state)
        do("site.create", "onboarding:third", {"domain": domain, "name": "Demo"})
        source = io.BytesIO()
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("index.html", self.original)
        blob = source.getvalue()
        original_digest = hashlib.sha256(blob).hexdigest()
        def stage(account_enabled):
            rid = "site:" + domain
            result = sites.upload(cfg, {"third"}, account, dict(id=rid, format="zip", total=len(blob),
                                                               offset=0, data=base64.b64encode(blob).decode()))
            self.assertEqual(original_digest, result["artifact"])
            do("site.stage", rid, {"artifact": original_digest, "account": account_enabled})
            return private_json(self.root / domain / "site.json")["candidate"]
        first = stage("Off")
        second = stage("On")
        self.assertEqual(original_digest, first)
        self.assertNotEqual(first, second)
        releases = self.root / domain / "releases"
        self.assertEqual((releases / first / "index.html").read_bytes(), self.original)
        self.assertIn(self.account, (releases / second / "index.html").read_text())
        self.assertEqual(second, stage("On"))


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
