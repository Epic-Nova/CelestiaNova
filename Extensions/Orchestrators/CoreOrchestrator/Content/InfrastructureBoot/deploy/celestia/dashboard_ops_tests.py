"""Private queue + adapter contract tests, optionally using installed Celestia."""
import json
import pwd
import shutil
import sys
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import dashboard_ops as ops
import dashboard_ops_worker as worker
from server_registry import private_json, write_json

ACCOUNT = "255d89a9-1256-4491-b4fd-d708660e2bd0"
RUNTIME = Path(os.environ.get("DASHBOARD_OPS_RUNTIME", "/opt/celestianova"))


class Operations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = {"kind": "gateways", "network": "first", "label": "Europe", "config": "/unused",
                        "commands": ["gateway.propose"], "directory": tmp.name}
        self.cfg = {"schema_version": 1, "networks": {"first": {"party": "first", "label": "Epic Nova"}},
                    "operations": {"profiles": {"node": self.profile}},
                    "operators": {ACCOUNT: {"networks": ["first"], "profiles": {"node": self.profile["commands"]}}}}
        self.config = self.root / "dashboard.json"
        write_json(self.config, self.cfg)
        env = patch.dict(os.environ, CELESTIA_DASHBOARD_FILE=str(self.config), CELESTIA_SERVER_REGISTRY_CONFIG="")
        env.start()
        self.addCleanup(env.stop)
        self.inputs = {"min": "1", "max": "8", "target": "20"}
        self.status = {"cluster": "eu1", "coordinator": "edge-1", "votes": 2, "needed": 2, "term": 2,
                       "policy": {"revision": 8, "min_inflight": 4, "max_inflight": 16, "target_ms": 50},
                       "requested": 8}

    def update(self, **kw):
        self.profile.update(**kw)
        self.cfg["operators"][ACCOUNT]["profiles"]["node"] = self.profile["commands"]
        write_json(self.config, self.cfg)

    def poll(self):
        worker.cycle(RUNTIME, "node")
        return self.view()

    def view(self):
        item, = ops.view(self.cfg["operations"], ACCOUNT)
        return item

    def request(self, item, command="gateway.propose", inputs=None):
        preview, state = ops.prepare(self.cfg["operations"], ACCOUNT, item["id"], command,
                                     inputs if inputs is not None else self.inputs)
        self.assertIn(item["name"], preview)
        self.assertIn("Queued", ops.confirm(self.cfg["operations"], ACCOUNT, state))

    def phase(self):
        return private_json(self.root / "job.json")["phase"]

    def test_native_schema_rejects_bad_projection_in_one_profile_only(self):
        with patch.object(worker.Target, "script", return_value=self.status):
            self.poll()
        snap = self.root / "snapshot.json"
        current = private_json(snap)
        fields = [worker.field("box", "Mailbox", options=[str(i) for i in range(257)]),
                  worker.field("box", "Mailbox", options=["repeated", "repeated"])]
        invalid = [{"actions": [worker.action("gateway.propose", "Set", field)]} for field in fields]
        invalid.extend([{"attributes": [{"label": "ü" * 81, "value": "label"}]}, {"detail": "bad\x1b"},
                        {"attributes": [{"label": "Item", "value": "x"}] * 257}])
        for data in invalid:
            write_json(snap, dict(current, **data))
            item = self.view()
            self.assertEqual(("offline", [], []), (item["status"], item["actions"], item["attributes"]))
        write_json(snap, current)
        self.assertEqual("healthy", self.view()["status"])

    def test_browser_profiles_match_real_revision_and_refresh(self):
        import test_portal_backend as fixture
        cfg = fixture.sample(self.root)
        def statuses():
            return [r["status"] for r in ops.view(cfg["operations"], ACCOUNT)]
        self.assertEqual(statuses().count("healthy"), 9)
        self.assertEqual(statuses().count("degraded"), 1)
        with patch("time.time", return_value=time.time() + ops.MAX_AGE + 1):
            self.assertEqual(statuses().count("offline"), 10)
            fixture.observe(cfg)
            self.assertEqual(statuses().count("healthy"), 9)
            self.assertEqual(statuses().count("degraded"), 1)

    def test_gateway_expected_revision_and_no_replay(self):
        with patch.object(worker.Target, "script", return_value=self.status) as script:
            item = self.poll()
            self.request(item)
            self.assertEqual(self.view()["actions"], [])
            self.poll()
            self.assertEqual(self.phase(), "completed")
            self.poll()
            self.assertEqual([call.args[1:] for call in script.call_args_list if call.args[1] == "propose"],
                             [("propose", "--expected", "8", "--min-inflight", "1",
                               "--max-inflight", "8", "--target-ms", "20")])
            self.assertNotIn("inputs", private_json(self.root / "job.json"))

    def test_invalid_extra_fields_and_grant_filtering(self):
        with patch.object(worker.Target, "script", return_value=self.status):
            item = self.poll()
            for inputs in (dict(self.inputs, argv="shell"), {}, dict(self.inputs, min="0"),
                           dict(self.inputs, max="2\n--help")):
                with self.assertRaises(ValueError):
                    self.request(item, inputs=inputs)
            with self.assertRaises(PermissionError):
                self.request(item, "mail.user-lock")
            self.update(commands=[])
            self.assertEqual([], self.view()["actions"])
            with self.assertRaises(PermissionError):
                self.request(item)

    def test_lease_change_revision_race_and_role_revocation(self):
        registry = self.root / "registry.json"
        lease = self.root / "lease.json"
        os.environ["CELESTIA_SERVER_REGISTRY_CONFIG"] = str(registry)
        write_json(registry, {"node": "p1", "lease_file": str(lease)})
        current = {"primary": "p1", "term": 1, "expires_at": int(time.time()) + 600}
        write_json(lease, current)
        with (patch.object(worker.Target, "script", return_value=self.status),
              patch.object(worker.Gateway, "apply") as apply):
            self.request(self.poll())
            write_json(lease, dict(current, term=2))
            self.poll()
            self.assertEqual(self.phase(), "conflict")
            self.request(self.view())
            self.status["requested"] += 1
            self.poll()
            self.assertEqual(self.phase(), "conflict")
            self.request(self.view())
            self.cfg["operators"][ACCOUNT]["networks"].clear()
            write_json(self.config, self.cfg)
            self.poll()
            self.assertEqual(self.phase(), "denied")
            apply.assert_not_called()

    def test_worker_rechecks_network_catalog_and_exact_grants(self):
        with (patch.object(worker.Target, "script", return_value=self.status),
              patch.object(worker.Gateway, "apply") as apply):
            self.request(self.poll())
            networks = self.cfg.pop("networks")
            write_json(self.config, self.cfg)
            self.poll()
            self.assertEqual(self.phase(), "denied")
            self.cfg["networks"] = networks
            self.request(self.view())
            self.cfg["operators"][ACCOUNT]["profiles"]["node"] = "gateway.propose-something-else"
            write_json(self.config, self.cfg)
            self.poll()
            self.assertEqual(self.phase(), "denied")
            apply.assert_not_called()

    def test_uncertain_job_and_expired_worker_never_replay(self):
        self.assertEqual([], self.view()["actions"])
        with (patch.object(worker.Target, "script", return_value=self.status),
              patch.object(worker.Gateway, "apply") as apply):
            self.request(self.poll())
            job = self.root / "job.json"
            write_json(job, dict(private_json(job), created=1))
            self.poll()
            self.assertEqual("expired", self.phase())
            self.request(self.view())
            write_json(job, dict(private_json(job), phase="running"))
            self.poll()
            self.assertEqual("uncertain", self.phase())
            apply.assert_not_called()
            snap = self.root / "snapshot.json"
            write_json(snap, dict(private_json(snap), observed=1))
            self.assertEqual([], self.view()["actions"])

    def test_mail_domain_scope_and_personal_secrets(self):
        self.update(kind="mail", domain="example.test", commands=["mail.user-create", "mail.user-lock"],
                    mailboxes={"jane": "private-ref"})
        def api(op, **kwargs):
            if op == "domain-list":
                return {"items": [{"id": "abc", "name": "example.test", "enable": True}]}
            if op == "user-list":
                user = {"@type": "User", "domainId": "abc", "roles": {"@type": "User"}, "name": "max",
                        "id": "x", "loginPolicy": "inherited", "secret": "unrelated"}
                return {"items": [user, dict(user, domainId="def", name="hidden")]}
            self.assertEqual(op, "user-create")
            self.assertEqual(kwargs, {"domainId": "abc", "name": "jane", "credential": "private-ref"})
        with patch.object(worker.Mail, "call", side_effect=api):
            item = self.poll()
            for word in ("private-ref", "hidden", "unrelated"):
                self.assertNotIn(word, json.dumps(item))
            with self.assertRaises(ValueError):
                self.request(item, "mail.user-lock", {"user": "hidden"})
            self.request(item, "mail.user-create", {"name": "jane"})
            self.poll()
            self.assertEqual(self.phase(), "completed")

    def test_fleet_host_role_scoping(self):
        self.update(kind="fleet", host="mirai", role="dns", commands=["fleet.assign"])
        row = dict(host="mirai", role="dns", assigned=False, confirmed=False,
                   activeVersion=None, targetVersion=None, pending=[{"notShown": "private"}], featureSeconds=600)
        with patch.object(worker.Fleet, "call", return_value={"items": [row, dict(row, role="other")]}) as call:
            item = self.poll()
            self.assertNotIn("private", json.dumps(item))
            self.request(item, "fleet.assign", {})
            self.poll()
            self.assertIn(("assign",), [c.args for c in call.call_args_list])
            self.assertEqual([c.kwargs for c in call.call_args_list if c.args == ("assign",)], [{"role": "dns"}])

    def test_package_outbox_pinned(self):
        client = self.root / "client.json"
        write_json(client, {"outbox": str(self.root)})
        folder = self.root / "dns-1.0"
        folder.mkdir()
        write_json(folder / "release.json", {"packageId": "dns", "version": "1.0.0"})
        self.update(kind="packages", role="dns", package="dns", bundle=folder.name, config=str(client),
                    commands=["package.publish"])
        with patch.object(worker.Packages, "call", return_value={"release": None}) as call:
            self.request(self.poll(), "package.publish", {})
            write_json(folder / "release.json", {"packageId": "dns", "version": "1.0.1"})
            self.poll()
            self.assertEqual(self.phase(), "conflict")
            self.assertFalse(any(c.args == ("publish",) for c in call.call_args_list))

    def test_backup_and_staging_policy(self):
        path = self.root / "data.json"
        cfg = {"enabled": True, "driver": "mariadb", "work_dir": str(self.root), "max_age_seconds": 3600,
               "staging": {"target_id": "id", "database": "stage", "projection": {"allow_users": False}}}
        write_json(path, cfg)
        self.update(kind="backups", config=str(path), commands=["backup.run", "staging.sync", "staging.users"])
        with patch.object(worker.Target, "script", return_value=dict(driver="mariadb", source="auth", enabled=True)) as run:
            self.assertEqual([a["id"] for a in self.poll()["actions"]], ["backup.run"])
            write_json(self.root / "verified.json", dict(verified=int(time.time()), started=int(time.time()),
                                                          database="auth", driver="mariadb"))
            item = self.poll()
            with self.assertRaises(PermissionError):
                self.request(item, "staging.users", {})
            self.request(item, "staging.sync", {})
            self.poll()
            self.assertIn(("sync", "--target-id", "id"), [c.args[1:] for c in run.call_args_list])

    def setup_site(self):
        domain = "docs.example.test"
        self.cfg["sites"] = {"root": str(self.root), "zones": {"example.test": {
            "network": "first", "nameservers": ["ns.example.test"], "addresses": ["192.0.2.1", "2001:db8::1"],
            "subdomains": True}}}
        self.cfg["operators"][ACCOUNT]["sites"] = ["first"]
        self.cfg["operations"]["sites"] = ["first"]
        (self.root / domain).mkdir(mode=0o700)
        write_json(self.root / domain / "site.json", {"network": "first", "challenge": "nova-" + 32 * "a"})
        self.update(website=domain, kind="dns", backend="local", zone="example.test", commands=["dns.website"])

    def test_dns_website_requires_site_grant_no_conflicting_records(self):
        self.setup_site()
        zone = {"name": "example.test", "records": []}
        current = {"revision": 1, "specification": {"zones": [zone]}}
        with patch.object(worker.DNS, "call", return_value=current):
            self.assertEqual(self.poll()["actions"][0]["id"], "dns.website")
            self.assertEqual([], ops.view({"profiles": {"node": self.profile}}, ACCOUNT)[0]["actions"])
            self.request(self.view(), "dns.website", {})
            self.cfg["operators"][ACCOUNT]["sites"].clear()
            write_json(self.config, self.cfg)
            self.poll()
            self.assertEqual("denied", self.phase())
            for kind, owner, value in [("A", "docs", "192.0.2.240"), ("CNAME", "docs", "other.test"),
                                       ("TXT", "_celestia.docs", "previous"), ("NS", "docs", "other.test")]:
                zone["records"] = [dict(type=kind, name=owner, value=value)]
                self.assertEqual([], self.poll()["actions"])
            zone["records"] = []
            current["specification"]["zones"].append({"name": "docs.example.test", "records": []})
            self.assertEqual([], self.poll()["actions"])

    def test_website_scope_change_cancels_the_queued_request(self):
        self.setup_site()
        policy = self.cfg["sites"]["zones"]["example.test"]
        replacement = self.root / "replacement"
        replacement.mkdir(mode=0o700)
        domain = self.profile["website"]
        shutil.copytree(self.root / domain, replacement / domain)
        site = self.cfg["sites"]
        variants = [dict(site, root=str(replacement)),
                    dict(site, zones={"example.test": dict(policy, subdomains=False)}),
                    dict(site, zones={"example.test": dict(policy, network="third")}),
                    dict(site, zones={"example.test": dict(policy, addresses=["192.0.2.77"])}),
                    dict(site, zones={"example.test": policy, domain.upper() + ".": dict(policy, network="third")}),
                    dict(site, zones={"example.test": policy, domain: dict(policy)})]
        zone = {"name": "example.test", "records": []}
        current = {"revision": 1, "specification": {"zones": [zone]}}
        with (patch.object(worker.DNS, "call", return_value=current),
              patch.object(worker.DNS, "apply") as apply):
            self.cfg["sites"] = dict(site, zones={"EXAMPLE.TEST.": policy})
            write_json(self.config, self.cfg)
            self.assertEqual(self.poll()["actions"][0]["id"], "dns.website")
            for changed in variants:
                with self.subTest(changed):
                    self.cfg["sites"] = site
                    write_json(self.config, self.cfg)
                    self.request(self.poll(), "dns.website", {})
                    self.cfg["sites"] = changed
                    write_json(self.config, self.cfg)
                    self.poll()
                    self.assertEqual(self.phase(), "conflict")
            apply.assert_not_called()

    def test_dns_full_catalog_and_page_bound_confirmation(self):
        self.update(kind="dns", zone="example.test", backend="local",
                    commands=["dns.zone", "dns.edit", "dns.remove", "dns.add"])
        zone = dict(name="example.test", refresh=125, retry=35, ttl=600,
                    records=[dict(type="A",name=f"www{i}",value="192.0.2.1") for i in range(1,171)])
        current = dict(revision=17,specification=dict(zones=[zone]))
        with patch.object(worker.DNS,"call",return_value=current), patch.object(worker.DNS,"apply") as apply:
            worker.cycle(RUNTIME,"node")
            rows = ops.view(self.cfg["operations"],ACCOUNT)
            self.assertEqual(len(rows),3)
            fields = {a["label"]:a["value"] for row in rows for a in row["attributes"]}
            self.assertEqual(fields["Serial"],"17")
            self.assertEqual(fields["Refresh"],"125")
            self.assertEqual(fields["#170"],"www170 600 A 192.0.2.1")
            self.assertEqual(fields["Parent"],rows[0]["id"])
            with self.assertRaises(ValueError):
                ops.prepare(self.cfg["operations"], ACCOUNT, rows[1]["id"], "dns.remove", {"record":"170"})
            self.request(rows[2],"dns.remove",{"record":"170"})
            worker.cycle(RUNTIME,"node")
            apply.assert_called_once_with("dns.remove",{"record":"170"})
            current["revision"] += 1
            worker.cycle(RUNTIME,"node")
            with self.assertRaises(ops.Conflict):
                ops.prepare(self.cfg["operations"], ACCOUNT, rows[2]["id"], "dns.remove", {"record":"170"})

    def test_postgres_drift_blocks_dns_edits(self):
        self.update(kind="dns", zone="example.test", backend="postgresql", commands=["dns.zone", "dns.refresh"])
        with patch.object(worker.DNS, "call", side_effect=[dict(revision=1, specification={"zones": []}),
                                                           dict(revision=2, active=1)]):
            item = self.poll()
            self.assertEqual("degraded", item["status"])
            self.assertEqual(["dns.refresh"], [a["id"] for a in item["actions"]])

    @unittest.skipUnless(os.environ.get("DASHBOARD_OPS_RUNTIME") and os.geteuid()
                         and all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")),
                         "set DASHBOARD_OPS_RUNTIME with local PostgreSQL tools")
    def test_gateway_postgres(self):
        # Reuse the existing isolated and socket-only election fixture.
        sys.path.insert(0, str((RUNTIME / worker.CONTROL).parent))
        try:
            from test_coordination import PostgreSQLTest
        finally:
            sys.path.pop(0)
        cluster = PostgreSQLTest()
        self.addCleanup(cluster.doCleanups)
        cluster.setUp()
        cfg = self.root / "control.json"
        write_json(cfg, dict(database="postgres", cluster="eu1", user="edge_ops", node="ops",
                             socket=str(cluster.root), socket_owner=pwd.getpwuid(os.geteuid()).pw_name))
        self.update(config=str(cfg))
        self.request(self.poll())
        self.poll()
        self.assertEqual(self.phase(), "completed")
        self.assertEqual(cluster.sql("SELECT requested FROM gateway_coord.pool WHERE cluster='eu1'"), "1")
        self.assertEqual(cluster.sql("SELECT submitted_by FROM gateway_coord.policy"), "edge_ops")

    def test_dashboard_scope_and_confirmation(self):
        from unittest.mock import Mock
        import threading
        import dashboard
        self.cfg.update(schema_version=1, networks={"first": {"party": "first", "label": "Epic Nova"}})
        self.update()
        control = Mock()
        control.registry.lock = threading.RLock()
        control.registry.snapshot.return_value = {"instances": [], "environment": "development",
                                                   "deployment": "testing", "term": 2, "revision": 1}
        control.traffic.return_value = {"targets": []}
        api = dashboard.Dashboard(self.config)
        def request(**fields):
            msg = dict(action="dashboard", **fields)
            dashboard.validate(msg)
            return api.execute(control, {}, ACCOUNT, "session", time.time() + 30, msg)
        with patch.object(worker.Target, "script", return_value=self.status):
            self.poll()
            row, = request(op="view")["resources"]
            ticket = request(op="prepare", id=row["id"], command="gateway.propose", inputs=self.inputs)["ticket"]
            self.assertIn("Queued", request(op="confirm", ticket=ticket)["message"])
            with self.assertRaises(dashboard.Conflict):
                request(op="confirm", ticket=ticket)
            self.poll()
            self.assertEqual(self.phase(), "completed")
            self.cfg["operators"][ACCOUNT]["networks"].clear()
            write_json(self.config, self.cfg)
            self.assertEqual([], request(op="view")["resources"])

    @unittest.skipUnless(os.environ.get("DASHBOARD_OPS_RUNTIME"), "set DASHBOARD_OPS_RUNTIME for installed CLI")
    def test_private_cli_zone_add_cas_restore(self):
        runtime = self.root / "dns"
        runtime.mkdir(mode=0o700)
        self.update(kind="dns", runtime=str(runtime), backend="local", zone="example.test",
                    commands=["dns.add", "dns.edit", "dns.remove", "dns.restore"])
        adapter = worker.DNS(RUNTIME, self.profile)
        spec = {"schema_version": 1, "bindAddress": "127.0.0.1", "listenPort": 10553,
                "zones": [{"name": "example.test", "records": []}, {"name": "hidden.test", "records": []}]}
        adapter.call("apply", "--coredns-expect", "0", data=spec)
        item = self.poll()
        self.assertNotIn("hidden.test", json.dumps(item))
        self.request(item, "dns.add", dict(name="@", type="TXT", value="epic-verification=approved", ttl="300"))
        item = self.poll()
        self.assertIn("epic-verification=approved", json.dumps(item))
        self.assertEqual("completed", self.phase())
        self.request(item, "dns.edit", dict(record="1", name="@", type="TXT", value="updated", ttl="600"))
        self.poll()
        self.assertEqual("completed", self.phase())
        other = adapter.call("show", "active")["specification"]
        other["zones"][1]["records"].append({"name": "other", "type": "A", "value": "192.0.2.1"})
        adapter.call("apply", "--coredns-expect", "3", data=other)
        self.request(self.view(), "dns.remove", {"record": "1"})
        self.poll()
        self.assertEqual("conflict", self.phase())
        self.request(self.view(), "dns.restore", {"revision": "1"})
        self.poll()
        self.assertEqual("completed", self.phase())
        current = adapter.call("show", "active")
        self.assertEqual(current["revision"], 5)
        self.assertEqual([], current["specification"]["zones"][0]["records"])
        self.assertEqual(other["zones"][1], current["specification"]["zones"][1])
        self.setup_site()
        item = self.poll()
        preview, state = ops.prepare(self.cfg["operations"], ACCOUNT, item["id"], "dns.website", {})
        self.assertIn("_celestia.docs TXT nova-", preview)
        self.assertIn("docs AAAA 2001:db8::1", preview)
        ops.confirm(self.cfg["operations"], ACCOUNT, state)
        self.assertEqual([], self.poll()["actions"])
        self.assertEqual("completed", self.phase())
        current = adapter.call("show", "active")
        self.assertEqual(current["revision"], 6)
        self.assertEqual({r["type"] for r in current["specification"]["zones"][0]["records"]}, {"A", "AAAA", "TXT"})


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
