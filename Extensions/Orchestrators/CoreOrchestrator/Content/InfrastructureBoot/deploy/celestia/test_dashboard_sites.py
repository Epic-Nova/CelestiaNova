"""Static site safety and lifecycle tests. DNS is simulated, all files are temporary."""
import base64
import hashlib
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

import dashboard_sites as sites
from server_registry import private_json

ACCOUNT = "255d89a9-1256-4491-b4fd-d708660e2bd0"
OTHER = "256d89a9-1256-4491-b4fd-d708660e2bd0"
ZONE = "example.test"
DOMAIN = "one." + ZONE
NETWORKS = {"third"}


class SiteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        policy = {"network": "third", "subdomains": True, "nameservers": ["ns.example.test"],
                  "addresses": ["192.0.2.1", "2001:db8::1"]}
        self.cfg = {"root": tmp.name, "zones": {ZONE: policy, "private." + ZONE: dict(policy, network="first")}}
        self.path = Path(tmp.name) / DOMAIN
        self.rid = "site:" + DOMAIN
        _, create = sites.prepare(self.cfg, NETWORKS, ACCOUNT, "onboarding:third", "site.create",
                                  {"domain": DOMAIN, "name": "Example"})
        self.confirm(create)
        self.answers = {(ZONE, "NS"): {"NS.example.test"}, (DOMAIN, "A"): {"192.0.2.1"},
                        (DOMAIN, "AAAA"): {"2001:db8::1"}, ("_celestia." + DOMAIN, "TXT"): {self.doc()["challenge"]}}
        fake = patch.object(sites, "lookup", side_effect=lambda name, record: self.answers[(name, record)])
        fake.start()
        self.addCleanup(fake.stop)

    def test_four_networks_use_distinct_grants_and_the_longest_child_delegation(self):
        grants = {"internal", "first", "second", "third"}
        policy = self.cfg["zones"][ZONE]
        zones = {"third": ZONE, "first": "private." + ZONE, "internal": "local.private." + ZONE,
                 "second": "partner." + ZONE}
        self.cfg["zones"] = {zone: dict(policy, network=network) for network, zone in zones.items()}
        onboard = {r["id"]: r for r in sites.view(self.cfg, grants) if r["id"].startswith("onboarding:")}
        self.assertEqual(set(onboard), {"onboarding:" + network for network in grants})
        for network, zone in zones.items():
            rid = "onboarding:" + network
            self.assertEqual(onboard[rid]["network"], network)
            self.assertEqual([a["id"] for a in onboard[rid]["actions"]], ["site.create"])
            fields = {"domain": "www." + zone, "name": network}
            with self.assertRaises(PermissionError):
                sites.prepare(self.cfg, grants - {network}, ACCOUNT, rid, "site.create", fields)
            with self.assertRaises(ValueError):
                sites.prepare(self.cfg, grants, ACCOUNT, "onboarding:" + next(iter(grants - {network})),
                              "site.create", fields)
            _, state = sites.prepare(self.cfg, grants, ACCOUNT, rid, "site.create", fields)
            with self.assertRaises(PermissionError):
                sites.confirm(self.cfg, grants - {network}, ACCOUNT, state)
            sites.confirm(self.cfg, grants, ACCOUNT, state)
            project = next(r for r in sites.view(self.cfg, {network}) if r["id"] == "site:" + fields["domain"])
            self.assertEqual(project["network"], network)
        partner = sites.view(self.cfg, {"second"})
        self.assertEqual({row["network"] for row in partner}, {"second"})
        self.assertEqual(sites.view(self.cfg, {"other"}), [])

    def test_new_source_bindings_do_not_cross_delegated_child_zones(self):
        domain = "studio.private." + ZONE
        app = dict(domain=domain, digest="sha256:" + 64*"a", ref=40*"b",
                   repository="https://github.com/example/project.git")
        self.cfg.update(browse=True, installed={"studio-web": app})
        def bindings(grants):
            return {r["network"]: a["value"] for r in sites.view(self.cfg, grants)
                    for a in r["attributes"] if a["label"] == "Authorized sources"}
        self.assertEqual(bindings({"third"}), {"third": ""})
        self.assertEqual(bindings({"first", "third"}), {"first": "git:studio-web,package:studio-web", "third": ""})
        self.cfg["browse"] = False
        self.assertEqual(bindings({"first"}), {})
        with self.assertRaises(PermissionError):
            sites.prepare(self.cfg, {"first"}, ACCOUNT, "onboarding:first", "site.create",
                          dict(domain=domain, name="Studio"))
        self.cfg["browse"] = True
        _, state = sites.prepare(self.cfg, {"first"}, ACCOUNT, "onboarding:first", "site.create",
                                 dict(domain=domain, name="Studio"))
        self.cfg["browse"] = False
        with self.assertRaises(PermissionError):
            sites.confirm(self.cfg, {"first"}, ACCOUNT, state)
        self.cfg["browse"] = True
        sites.confirm(self.cfg, {"first"}, ACCOUNT, state)
        self.assertEqual(bindings({"first"}), {"first": ""})

    def test_installed_application(self):
        application = dict(domain=DOMAIN, digest="sha256:" + 64*"a", ref=40*"b",
                           repository="https://github.com/example/project.git")
        self.cfg.update(browse=True, installed={"novaverse": application})
        self.assertEqual(set(self.options()), {"site.verify", "site.assign"})
        with self.assertRaises(PermissionError):
            self.chunk(b"index")
        with self.assertRaises(ValueError):
            self.prepare("assign", source="git:portfolio-web")
        state = self.prepare("assign", source="git:novaverse")
        with patch.dict(self.answers, {("_celestia." + DOMAIN, "TXT"): set()}), self.assertRaises(sites.Conflict):
            self.confirm(state)
        with patch.dict(application, ref="c"*40), self.assertRaises(sites.Conflict):
            self.confirm(state)
        self.confirm(state)
        self.assertEqual(self.doc()["assignment"], dict(source="git:novaverse",pin="b"*40))
        self.do("assign", source="package:novaverse")
        self.assertEqual(self.doc()["assignment"]["pin"], application["digest"])
        self.cfg["browse"] = False
        with self.assertRaises(PermissionError):
            self.prepare("assign", source="package:novaverse")

    def test_temporary_cloudflare(self):
        pair = ["alice.ns.cloudflare.com", "bob.ns.cloudflare.com"]
        policy = self.cfg["zones"][ZONE]
        policy["cloudflare_nameservers"] = pair
        spec = sites.authorized(self.cfg, NETWORKS, DOMAIN)
        self.answers[ZONE, "NS"] = set(pair)
        sites.verify(DOMAIN, self.doc(), spec)
        for key in self.answers:
            with patch.dict(self.answers, {key: {"unexpected"}}), self.assertRaises(sites.Conflict):
                sites.verify(DOMAIN, self.doc(), spec)
        del policy["cloudflare_nameservers"]
        with self.assertRaises(sites.Conflict):
            sites.verify(DOMAIN, self.doc(), sites.authorized(self.cfg, NETWORKS, DOMAIN))

    def doc(self):
        return private_json(self.path / "site.json")

    def options(self):
        match, = [r for r in sites.view(self.cfg, NETWORKS) if r["id"] == self.rid]
        return {a["id"]: a["fields"] for a in match["actions"]}

    def prepare(self, command, **fields):
        _, state = sites.prepare(self.cfg, NETWORKS, ACCOUNT, self.rid, "site." + command, fields)
        return state

    def confirm(self, state, account=ACCOUNT):
        return sites.confirm(self.cfg, NETWORKS, account, state)

    def do(self, command, **fields):
        self.confirm(self.prepare(command, **fields))

    def chunk(self, payload, offset=0, fmt="html", **changes):
        request = dict(id=self.rid, format=fmt, total=len(payload), offset=offset,
                       data=base64.b64encode(payload[offset:offset+sites.BLOCK]).decode())
        request.update(changes)
        return sites.upload(self.cfg, NETWORKS, ACCOUNT, request)

    def upload(self, data, fmt="html"):
        for offset in range(0, len(data), sites.BLOCK):
            response = self.chunk(data, offset, fmt)
            self.assertEqual(response["offset"], min(offset + sites.BLOCK, len(data)))
        self.assertEqual(response["artifact"], hashlib.sha256(data).hexdigest())
        return response["artifact"]

    def stage(self, data, fmt="html"):
        digest = self.upload(data, fmt)
        self.do("stage", artifact=digest)
        self.assertEqual(self.doc()["candidate"], digest)
        return digest

    def test_domain_boundaries_and_network_isolation(self):
        for domain in ("other.test", "otherexample.test", "private.example.test", "app.private.example.test"):
            with self.subTest(domain), self.assertRaises(PermissionError):
                sites.prepare(self.cfg, NETWORKS, ACCOUNT, "onboarding:third", "site.create",
                              {"domain": domain, "name": "Out of scope"})
        with self.assertRaises(PermissionError):
            sites.upload(self.cfg, {"first"}, ACCOUNT, {"id": self.rid})
        self.assertNotIn(self.rid, [row["id"] for row in sites.view(self.cfg, {"first"})])
        self.assertEqual("first", sites.authorized(self.cfg, {"first"}, "app.private.example.test")["network"])
        with self.assertRaises(sites.Conflict):
            sites.prepare(self.cfg, NETWORKS, ACCOUNT, "onboarding:third", "site.create",
                          {"domain": DOMAIN.upper(), "name": "Repeat"})

    def test_changed_delegation_hides_orphan_and_blocks_pending_release(self):
        digest = self.upload(b"Private draft")
        stage = self.prepare("stage", artifact=digest)
        self.cfg["zones"][DOMAIN.upper() + "."] = dict(self.cfg["zones"][ZONE], network="first")
        for networks in (NETWORKS, {"first"}, {"third", "first"}):
            with self.subTest(networks):
                self.assertNotIn(self.rid, [row["id"] for row in sites.view(self.cfg, networks)])
                with self.assertRaises(PermissionError):
                    sites.profile(self.cfg, networks, self.rid)
                with self.assertRaises(PermissionError):
                    sites.confirm(self.cfg, networks, ACCOUNT, stage)
        self.assertNotIn(digest, self.doc()["releases"])
        self.cfg["zones"][DOMAIN] = self.cfg["zones"][ZONE]
        with self.assertRaises(ValueError):
            sites.authorized(self.cfg, NETWORKS, DOMAIN)

    def test_bounds_for_dns_targets_and_generated_controls(self):
        policy = self.cfg["zones"][ZONE]
        for key, invalid in [
                ("addresses", []), ("addresses", ["::%eth0"]), ("addresses", [42]),
                ("addresses", ["::"]), ("addresses", ["192.0.2.1"] * 17),
                ("nameservers", ["ns.example.test."] * 17),
                ("nameservers", ["ns.example.test.."]),
                ("nameservers", [".".join(["a" * 63] * 4)])]:
            with self.subTest(key=key, bad=invalid), patch.dict(policy, {key: invalid}), self.assertRaises(ValueError):
                sites.authorized(self.cfg, NETWORKS, DOMAIN)
        with self.assertRaises(ValueError):
            sites.prepare(self.cfg, NETWORKS, ACCOUNT, "onboarding:third", "site.create",
                          {"domain": "new.example.test", "name": "X" * 61})
        self.cfg["zones"].update({f"customer-{n}.test": policy for n in range(600)})
        row = sites.view(self.cfg, NETWORKS)[0]
        text = row["attributes"][0]["value"]
        self.assertLessEqual(len(text), 8192)
        self.assertTrue(text.endswith(" more)"))
        self.assertNotIn("private.example.test", text)

    def test_preview_requires_complete_matching_slot_and_pins_format(self):
        payload = b"x" * (sites.BLOCK + 1)
        digest = hashlib.sha256(payload).hexdigest()
        with self.assertRaises(sites.Conflict):
            self.prepare("stage", artifact=digest)
        self.chunk(payload)
        with self.assertRaises(sites.Conflict):
            self.prepare("stage", artifact=hashlib.sha256(payload[:-1]).hexdigest())
        self.chunk(payload, offset=sites.BLOCK)
        with self.assertRaises(sites.Conflict):
            self.prepare("stage", artifact="0" * 64)
        with self.assertRaises(sites.Conflict):
            sites.prepare(self.cfg, NETWORKS, OTHER, self.rid, "site.stage", {"artifact": digest})
        preview, state = sites.prepare(self.cfg, NETWORKS, ACCOUNT, self.rid, "site.stage", {"artifact": digest})
        self.assertIn("HTML", preview)
        self.assertIn(str(len(payload)), preview)
        self.assertIn(digest, preview)
        self.upload(payload, fmt="zip")
        with self.assertRaises(sites.Conflict):
            self.confirm(state)
        self.upload(b"y" * len(payload))
        with self.assertRaises(sites.Conflict):
            self.confirm(state)
        self.assertEqual(self.doc()["candidate"], "")

    def test_upload_rejects_linked_files_and_invalid_identity(self):
        target = self.path / "site.json"
        original = target.read_bytes()
        slot, _ = sites.upload_paths(self.path, ACCOUNT)
        with self.assertRaises(ValueError):
            sites.upload_paths(self.path, "../account")
        slot.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            self.upload(b"wrong")
        slot.unlink()
        slot.hardlink_to(target)
        with self.assertRaises(ValueError):
            self.upload(b"wrong")
        self.assertEqual(target.read_bytes(), original)

    def test_upload_must_be_contiguous_bounded_and_owned(self):
        data = b"x" * (sites.BLOCK + 13)
        for changes in ({"offset": False}, {"total": sites.LIMIT+1}, {"format": "exe"}, {"data": "!"}):
            with self.subTest(changes), self.assertRaises(ValueError):
                self.chunk(data, **changes)
        self.assertNotIn("artifact", self.chunk(data))
        with self.assertRaises(sites.Conflict):
            self.chunk(data, offset=sites.BLOCK+1)
        with self.assertRaises(sites.Conflict):
            self.chunk(data, offset=sites.BLOCK, fmt="zip")
        response = self.chunk(data, offset=sites.BLOCK)
        with self.assertRaises(sites.Conflict):
            self.chunk(data, offset=sites.BLOCK)
        stage = self.prepare("stage", artifact=response["artifact"])
        with self.assertRaises((ValueError, PermissionError, FileNotFoundError)):
            self.confirm(stage, account=OTHER)
        self.upload(b"different document")
        with self.assertRaises((ValueError, sites.Conflict)):
            self.confirm(stage)
        self.assertEqual(self.doc()["releases"], [])

    def test_unsafe_archives_leave_live_content_untouched(self):
        old = self.stage(b"old")
        self.do("verify")
        self.do("publish")
        state = self.doc()
        link = zipfile.ZipInfo("shortcut")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for item in ("../escape", "/absolute.txt", "a\\index.html", "config/.env", "private.pem",
                     "a/file.PHp", "a/../outside", "index.html", "a/"*13 + "x", link, None):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive, warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                if item is not None:
                    archive.writestr("index.html", "new")
                archive.writestr(item or "missing.html", "untrusted")
            with self.subTest(item), self.assertRaises(ValueError):
                self.stage(buf.getvalue(), "zip")
            self.assertEqual(self.doc(), state)
        for artifact, fmt in ((b"not a zip", "zip"), (b"\x80", "html")):
            with self.assertRaises(ValueError):
                self.stage(artifact, fmt)
        self.assertFalse((self.path / "escape").exists())
        self.assertEqual([old], [entry.name for entry in (self.path / "releases").iterdir()])
        self.assertEqual(b"old", (self.path / "releases" / old / "index.html").read_bytes())
        self.assertEqual(self.doc(), state)

    def test_dns_rechecked_at_activation_and_rollback(self):
        first = self.stage(b"first")
        self.assertNotIn("site.publish", self.options())
        self.do("verify")
        for key in list(self.answers):
            value = self.answers[key]
            self.answers[key] = {"wrong"}
            with self.subTest(key), self.assertRaises(sites.Conflict):
                self.do("publish")
            self.assertFalse(self.doc()["active"])
            self.answers[key] = value
        self.do("publish")
        second = self.stage(b"second")
        self.do("publish")
        self.answers[(DOMAIN, "A")].add("192.0.2.90")
        with self.assertRaises(sites.Conflict):
            self.do("rollback", release=first)
        self.assertEqual(second, self.doc()["active"])

    def test_rollback_only_to_previous_live_releases(self):
        self.do("verify")
        first = self.stage(b"first")
        self.do("publish")
        unlisted = self.stage(b"discarded draft")
        second = self.stage(b"second")
        self.assertEqual(first, self.doc()["active"])
        self.assertNotIn("site.rollback", self.options())
        self.do("publish")
        self.assertEqual(second, self.doc()["active"])
        self.assertEqual([first], self.options()["site.rollback"][0]["options"])
        with self.assertRaises((ValueError, PermissionError, sites.Conflict)):
            self.do("rollback", release=unlisted)
        rollback = self.prepare("rollback", release=first)
        with self.assertRaises((ValueError, PermissionError, sites.Conflict)):
            self.confirm(dict(rollback, digest=unlisted))
        self.confirm(rollback)
        self.assertEqual(first, self.doc()["active"])
        with self.assertRaises(sites.Conflict):
            self.confirm(rollback)
        self.do("suspend")
        self.assertFalse(self.doc()["active"])
        self.assertEqual(first, self.doc()["candidate"])
        self.do("publish")
        self.assertEqual(first, self.doc()["active"])

    def test_history_and_lost_authority_after_dns_check(self):
        self.do("verify")
        first = self.stage(b"first")
        self.do("publish")
        next_build = self.stage(b"second")
        proposal = self.prepare("publish")
        def lost_lease():
            raise sites.Conflict
        with self.assertRaises(sites.Conflict):
            sites.confirm(self.cfg, NETWORKS, ACCOUNT, proposal, lost_lease)
        self.assertEqual(self.doc()["active"], first)
        self.assertEqual(self.doc()["history"][0]["release"], next_build)
        self.assertEqual(self.doc()["history"][0]["action"], "stage")
        self.assertEqual(self.doc()["history"][1]["action"], "publish")
        self.assertIn(first[:12], json.dumps(sites.view(self.cfg, NETWORKS)))
        self.assertNotIn(ACCOUNT, json.dumps(sites.view(self.cfg, NETWORKS)))

    def test_stage_during_dns_check_invalidates_publish(self):
        self.do("verify")
        old = self.stage(b"first")
        self.do("publish")
        self.stage(b"second")
        state = self.prepare("publish")
        with patch.object(sites, "verify", side_effect=lambda *_: self.stage(b"third")):
            with self.assertRaises(sites.Conflict):
                self.confirm(state)
        self.assertEqual(self.doc()["active"], old)
        self.assertEqual(self.doc()["candidate"], hashlib.sha256(b"third").hexdigest())

    def test_lock_excludes_writes_and_preview_is_revision_bound(self):
        stage = self.prepare("stage", artifact=self.upload(b"one"))
        with sites.locked(self.path):
            with self.assertRaises(sites.Conflict):
                self.confirm(stage)
            with self.assertRaises(sites.Conflict):
                self.chunk(b"two")
        self.confirm(stage)
        with self.assertRaises(sites.Conflict):
            self.confirm(stage)

    def test_failed_manifest_commit_does_not_prune_referenced_releases(self):
        first = self.stage(b"first")
        self.do("verify")
        self.do("publish")
        for i in range(sites.MAX_RELEASES-1):
            self.stage(str(i).encode())
        old = self.doc()
        stage = self.prepare("stage", artifact=self.upload(b"next"))
        with patch.object(sites, "write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.confirm(stage)
        self.assertEqual(old, self.doc())
        for digest in old["releases"]:
            self.assertTrue((self.path / "releases" / digest / "index.html").is_file())
        self.confirm(stage)
        self.assertEqual(self.doc()["active"], first)
        self.assertIn(first, self.doc()["published"])
        self.assertEqual(sites.MAX_RELEASES, len(list((self.path / "releases").iterdir())))
        self.assertEqual(set(self.doc()["releases"]), {p.name for p in (self.path / "releases").iterdir()})


if __name__ == "__main__":
    unittest.main()
