"""Loopback HTTP, actual release editor and disposable DNS verification responses."""
import base64
from contextlib import ExitStack
import http.client
import io
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from dashboard_origin import Origin
import dashboard_sites as sites
from server_registry import private_json, write_json


ONE = "web.customer.test"
TWO = "team.customer.test"


class OriginTests(unittest.TestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        self.root = Path(scope.enter_context(tempfile.TemporaryDirectory()))
        self.file = self.root / "allowlist.json"
        self.cfg = dict(root=str(self.root), zones={
            "customer.test": dict(network="third", subdomains=True, nameservers=["ns.example.test"],
                                  addresses=["192.0.2.1"]),
            TWO: dict(network="second", nameservers=["ns.example.test"], addresses=["192.0.2.2"])})
        write_json(self.file, {"sites": self.cfg})
        self.networks = {"third", "second"}
        self.origin = scope.enter_context(Origin(self.file, port=0))
        runner = threading.Thread(target=self.origin.serve_forever, daemon=True)
        runner.start()
        scope.callback(runner.join)
        scope.callback(self.origin.shutdown)
        scope.enter_context(patch.object(sites, "verify"))
        self.edit(ONE, "create", domain=ONE, name="Customer")
        self.edit(TWO, "create", domain=TWO, name="Team")

    def edit(self, host, operation, **inputs):
        rid = "site:" + host
        if operation == "create":
            rid = "onboarding:" + ("third" if host == ONE else "second")
        _, state = sites.prepare(self.cfg, self.networks, "tester", rid, "site." + operation, inputs)
        sites.confirm(self.cfg, self.networks, "tester", state)

    def stage(self, host, text, **fields):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("index.html", text)
            z.writestr("docs/index.html", "help")
            z.writestr("images/our logo.png", "logo")
            z.writestr("test.js", "document.body.dataset.loaded='ok'")
        data = archive.getvalue()
        msg = dict(id="site:" + host, total=len(data), offset=0, format="zip", data=base64.b64encode(data).decode())
        digest = sites.upload(self.cfg, self.networks, "tester", msg)["artifact"]
        self.edit(host, "stage", artifact=digest, **fields)
        return digest

    def request(self, host=ONE, target="/", status=200, method="GET", headers=(), scripts=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.origin.server_port, timeout=2)
        try:
            conn.putrequest(method, target, skip_host=True)
            conn.putheader("Host", host)
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, status, target)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if status == 200:
                policy = response.getheader("Content-Security-Policy")
                self.assertIn("script-src 'self'" if scripts else "script-src 'none'", policy)
                self.assertIn("script-src-attr 'none'", policy)
                self.assertIn("style-src 'self' 'unsafe-inline'", policy)
                self.assertIn("worker-src 'none'", policy)
                self.assertNotIn("'unsafe-eval'", policy)
                self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
            body = response.read()
            if status != 200:
                self.assertEqual(body, b"")
            return body
        finally:
            conn.close()

    def test_release_switch_rollback_and_host_isolation(self):
        old = self.stage(ONE, "old")
        self.edit(ONE, "verify")
        self.request(status=404)
        self.edit(ONE, "publish")
        self.assertEqual(self.request(ONE.upper()+":443", "/?a=b"), b"old")
        self.assertEqual(self.request(target="/docs/"), b"help")
        self.assertEqual(self.request(target="/images/our%20logo.png"), b"logo")
        self.assertEqual(self.request(method="HEAD"), b"")
        self.stage(TWO, "other")
        self.edit(TWO, "verify")
        self.edit(TWO, "publish")
        self.assertEqual(self.request(TWO, headers=[("X-Forwarded-Host", ONE)]), b"other")
        self.request("unknown.test", status=404)
        self.request("unregistered.customer.test", status=404)
        self.request(headers=[("Host", TWO)], status=400)
        self.request(method="POST", status=405)
        self.stage(ONE, "new")
        self.assertEqual(self.request(), b"old")
        self.edit(ONE, "publish")
        self.assertEqual(self.request(), b"new")
        self.edit(ONE, "rollback", release=old)
        self.assertEqual(self.request(), b"old")
        self.edit(ONE, "suspend")
        self.request(status=404)
        self.assertEqual(self.request(TWO), b"other")
        del self.cfg["zones"][TWO]
        write_json(self.file, {"sites": self.cfg})
        # A parent delegation may not take over a previous tenant's release.
        self.request(TWO, status=404)

    def test_explicit_browser_scripts_and_legal_banner(self):
        self.cfg["integrations"] = {"legal_url": "https://legal.example.test/notice"}
        self.cfg["browser_scripts"] = {ONE: "third", TWO: "third"}
        write_json(self.file, {"sites": self.cfg})
        for host in (ONE, TWO):
            self.stage(host, '<body><!--nova:legal--><script src="/test.js"></script></body>', legal="On")
            self.edit(host, "verify")
            self.edit(host, "publish")
        html = self.request(scripts=True)
        self.assertIn(b'data-nova="legal"', html)
        self.assertIn(b'https://legal.example.test/notice', html)
        self.assertIn(b"document.body", self.request(target="/test.js", scripts=True))
        self.request(TWO, target="/test.js", status=404)
        del self.cfg["browser_scripts"][ONE]
        write_json(self.file, {"sites": self.cfg})
        self.request(target="/test.js", status=404)

    @unittest.skipUnless(os.getenv("CELESTIA_TEST_CHROMIUM"), "Set CELESTIA_TEST_CHROMIUM and NODE_PATH for Playwright")
    def test_browser_scripts(self):
        self.cfg["browser_scripts"] = {ONE: "third"}
        self.cfg["integrations"] = {"legal_url": "https://legal.example.test/notice"}
        write_json(self.file, {"sites": self.cfg})
        for host in (ONE, TWO):
            self.stage(host, '<!doctype html><body><script>window.unwanted=true</script>'
                       '<!--nova:legal--><script src="/test.js"></script></body>', legal="On")
            self.edit(host, "verify")
            self.edit(host, "publish")
        program = """
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
(async () => {
    const browser = await chromium.launch({
        executablePath: process.env.CELESTIA_TEST_CHROMIUM,
        args: ["--no-proxy-server", "--host-resolver-rules=MAP *.customer.test 127.0.0.1:" + process.env.ORIGIN_PORT]
    });
    try {
        for (const [site, expected] of [["web.customer.test", "ok"], ["team.customer.test", ""]]) {
            const page = await browser.newPage();
            const response = await page.goto("http://" + site + "/");
            assert.equal(response.status(), 200);
            assert.equal(await page.evaluate(() => document.body.dataset.loaded || ""), expected);
            assert.equal(await page.evaluate(() => !!window.unwanted), false);
            assert.equal(await page.locator("aside[data-nova]").evaluate(n => getComputedStyle(n).display), "flex");
            await page.close();
        }
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run(["node", "-e", program], timeout=30, check=True,
                       env=dict(os.environ, ORIGIN_PORT=str(self.origin.server_port)))

    def test_static_only_and_private_listener(self):
        for addr in ("0.0.0.0", "::", "203.0.113.1"):
            with self.assertRaises(ValueError):
                Origin(self.file, addr, 0)
        digest = self.stage(ONE, "public")
        self.edit(ONE, "verify")
        self.edit(ONE, "publish")
        folder = self.root / ONE / "releases" / digest
        (folder / "leak.json").symlink_to(self.file)
        (folder / "inside").symlink_to(self.root)
        (folder / "duplicate.json").hardlink_to(self.file)
        for target in ("/site.json", "/../site.json", "/%2E%2e/site.json", "/docs%2Findex.html",
                       "/current/index.html", "/test.js", "/leak.json", "/inside/allowlist.json",
                       "/duplicate.json", "/.env", "/images/", "/%252e%252e/site.json"):
            self.request(target=target, status=404)
        self.request(target="//wrong.test/index.html", status=400)
        metadata = self.root / ONE / "site.json"
        doc = private_json(metadata)
        # Simulate a suspension between opening a file and sending the headers.
        with patch("dashboard_origin.private_json", side_effect=[{"sites": self.cfg}, dict(doc, active="")]):
            self.request(status=404)
        write_json(metadata, dict(doc, active="../outside"))
        self.request(status=404)


if __name__ == "__main__":
    unittest.main()
