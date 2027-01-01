"""Owner Plan projection, real local TLS listener and PostgreSQL boundary tests."""
from pathlib import Path
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import dashboard
import dashboard_ops
import dashboard_ops_worker as worker
import owner_dashboard as owner
import owner_dns
from mesh_control import serve_control
from server_registry import private_json, write_json
from test_mesh_control import identity_files
from topology import Topology


class OwnerDashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "dashboard"
        self.file = self.root / "dashboard-owner.json"
        identity_files(self.root, "issuer")
        identity_files(self.root, "primary")
        identity_files(self.root, "gateway")
        (self.root / "gateway.crt").rename(self.root / "gateway-client.pem")
        (self.root / "issuer.crt").rename(self.root / "gateway-ca.pem")
        self.account = "01234567-1234-4567-9876-123456789012"
        self.spec = dict(account=self.account, auth_origin="https://auth.example.test", address="127.0.0.1",
                         packages={"gateway": "registry.example.test/gtw@sha256:" + "a" * 64,
                                   "celestia": "sha256:" + "b" * 64},
                         zones={"example.test": dict(network="first", nameservers=["ns.example.test"],
                                                     addresses=["192.0.2.1"], subdomains=True)})
        write_json(self.file, self.spec)
        env = patch.dict(os.environ, {"CELESTIA_OWNER_DASHBOARD": str(self.file)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_only_approved_internal_packages_report_matching_git_pins(self):
        image = 'sha256:' + 64 * 'b'
        source = dict(repository='https://github.com/Test/Website.git', ref=40*'a',
                      context='Frontend', domain='example.test', digest=image)
        self.spec['catalog'] = dict(version=1, packages={'novaverse': source})
        self.spec['packages']['novaverse'] = image
        write_json(self.file, self.spec)
        self.state.mkdir(mode=0o700)
        owner.configure(self.file, self.state)
        cfg = private_json(self.state / 'dashboard.json')
        def rows(networks, access=True):
            return {r['id']: r for r in dashboard.deployment_rows(cfg, {'packages':access}, networks, set())}
        self.assertEqual(rows({'first'}), {})
        self.assertEqual(rows({'internal'}, False), {})
        attrs = rows({'internal'})['package:novaverse']['attributes']
        self.assertIn(dict(label='Git repository',value=source['repository']),attrs)
        cfg['packages']['novaverse'] = 'sha256:' + 64 * 'c'
        self.assertEqual(len(rows({'internal'})['package:novaverse']['attributes']),2)

    def test_owner_sidebar_without_optional_workers(self):
        self.spec["packages"].update({"stalwart": "sha256:" + "c"*64, "fleet-registry": "sha256:" + "d"*64})
        write_json(self.file, self.spec)
        self.state.mkdir(mode=0o700)
        owner.configure(self.file, self.state)
        cfg = private_json(self.state / "dashboard.json")
        access = cfg["operators"][self.account]
        rows = list(dashboard.deployment_rows(cfg, access, {"internal"}, set()))
        sections = {s["id"]: s for s in dashboard.menu_sections(rows, access["menus"], set())}
        self.assertEqual(set(sections), {"instances","gateways","sites","dns","mail","vpn",
                                         "certificates","fleet","backups","servers","storage"})
        self.assertEqual(sections["backups"]["state"], "empty")
        services = {r["id"]: r for r in rows if r["id"].startswith("service:")}
        self.assertEqual(set(services), {"service:gateway","service:stalwart","service:fleet-registry"})
        self.assertTrue(all(not r["actions"] and r["status"] == "unknown" for r in services.values()))
        self.assertEqual(services["service:stalwart"]["attributes"][0]["value"], "Setup required")
        self.assertFalse(list(dashboard.deployment_rows(cfg, dict(access, packages=False), {"internal"}, set())))

    def test_storage_layout_is_a_plan_for_legacy_owners_and_never_invents_installed_packages(self):
        self.spec["packages"]["package-service"] = "sha256:" + "c"*64
        write_json(self.file, self.spec)
        self.state.mkdir(mode=0o700)
        owner.configure(self.file, self.state)
        cfg = private_json(self.state / "dashboard.json")
        access = cfg["operators"][self.account]
        rows = {r["id"]: r for r in dashboard.deployment_rows(cfg, access, {"internal"}, set())}
        for role, api, delivery, url in [
                ("package-service", "VPN only", "None", None),
                ("storage-api", "Public", "None", "https://storage.api.epicnova.net"),
                ("cdn", "VPN only", "Public", "https://cdn.epicnova.net")]:
            if role == "package-service":
                row = rows["package:" + role]
            else:
                self.assertNotIn("package:" + role, rows)
                row = rows["service:" + role]
                self.assertEqual((row["kind"], row["status"]), ("Planned service", "unknown"))
            self.assertEqual(row["actions"], [])
            fields = {a["label"]: a["value"] for a in row["attributes"]}
            self.assertEqual(fields["Access state"], "Planned")
            self.assertEqual(fields["Planned API access"], api)
            self.assertEqual(fields["Planned Delivery access"], delivery)
            self.assertEqual(fields["Planned VPN profile"], "storage")
            self.assertEqual(fields["Planned VPN scope"], "Shared")
            self.assertEqual(fields["Planned VPN IP"], "10.77.242.1")
            self.assertEqual(fields["Planned Reachability"], "Public and VPN" if url else "VPN only")
            self.assertEqual(fields.get("Planned Public URL"), url)
            self.assertEqual(fields.get("Planned Public port"), "443/TCP" if url else None)
            self.assertFalse({"Public URL", "VPN URL", "VPN IP", "VPN profile"} & fields.keys())
        restricted = list(dashboard.deployment_rows(cfg, dict(access, owner_routes=False), {"internal"}, set()))
        self.assertFalse(any(r["id"] in {"service:cdn", "service:storage-api"} for r in restricted))
        self.assertFalse(any(a["label"] == "Access state" for r in restricted for a in r["attributes"]))
        self.assertEqual(list(dashboard.deployment_rows(cfg, access, {"first"}, set())), [])

    def test_only_tested_pinned_endpoints_are_linked_to_authorized_instances(self):
        pin = "sha256:" + "c"*64
        self.spec["packages"]["cdn"] = pin
        policy = dict(state="configured", tested=True, api_access="vpn", delivery_access="public",
                      public_urls=["https://cdn.epicnova.net"], vpn_urls=["https://10.77.242.1:8081"],
                      vpn_profile="storage", vpn_scope="Shared", vpn_ip="10.77.242.1")
        self.spec["catalog"] = dict(version=1, packages={"cdn": dict(digest=pin)}, service_access={"cdn":policy})
        write_json(self.file, self.spec)
        self.state.mkdir(mode=0o700)
        owner.configure(self.file, self.state)
        cfg = private_json(self.state / "dashboard.json")
        access = cfg["operators"][self.account]

        def fields():
            return next(r for r in dashboard.deployment_rows(cfg, access, {"internal"}, set()) if r["id"] == "package:cdn")

        binding = dict(label="Package role", value="cdn")
        rows = [fields(), dict(id="managed:cdn", network="internal", attributes=[binding]),
                dict(id="mesh:cdn:one", network="internal", attributes=[binding]),
                dict(id="mesh:cdn:other", network="first", attributes=[binding]),
                dict(id="mesh:cdn:unbound", network="internal", attributes=[])]
        dashboard.service_links(rows)
        for row in rows[:3]:
            values = {a["label"]: a["value"] for a in row["attributes"]}
            self.assertEqual(values["Access state"], "Configured")
            self.assertEqual(values["API access"], "VPN only")
            self.assertEqual(values["Delivery access"], "Public")
            self.assertEqual(values["VPN URL"], policy["vpn_urls"][0])
            self.assertEqual(values["Public URL"], policy["public_urls"][0])
        self.assertEqual(rows[3]["attributes"], [binding])
        self.assertEqual(rows[4]["attributes"], [])
        for changes in (dict(tested=False), dict(api_access="public"), dict(vpn_profile="owner.conf"),
                        dict(public_urls=["https://foreign.test"]), dict(vpn_urls=["https://secret@10.77.242.1"])):
            cfg["catalog"]["service_access"]["cdn"] = dict(policy, **changes)
            values = {a["label"]: a["value"] for a in fields()["attributes"]}
            self.assertEqual(values["Access state"], "Planned")
            self.assertNotIn("VPN URL", values)
            self.assertNotIn("Public URL", values)
            self.assertNotIn("secret", str(values))
        cfg["catalog"]["service_access"]["cdn"] = policy
        cfg["packages"]["cdn"] = "sha256:" + 64*"0"
        self.assertIn(dict(label="Access state", value="Planned"), fields()["attributes"])

    def test_owner_mail_requires_explicit_grant_and_installed_worker(self):
        self.state.mkdir(mode=0o700)
        for granted, socket, installed in [(False, True, True), (True, False, True),
                                           (True, True, False), (True, True, True)]:
            if installed:
                self.spec["packages"]["stalwart"] = "sha256:" + "d"*64
            else:
                self.spec["packages"].pop("stalwart", None)
            write_json(self.file, dict(self.spec, mail_controls=granted))
            with patch.object(Path, "is_socket", lambda p: socket and p.name == "manage.sock"):
                owner.configure(self.file, self.state)
            operators = private_json(self.state / "dashboard.json")["operators"]
            self.assertEqual(list(operators), [self.account])
            self.assertEqual(operators[self.account].get("mail", False), granted and socket and installed)

    def test_observed_authority_is_informational_and_validated(self):
        path = self.root / "lookup.json"
        rule = {"example.test": {"network":"first"}}
        ns = "jake.ns.cloudflare.com"
        soa = ns + ". dns.cloudflare.com. 205 100 30 900 60"
        for value in (soa, "bogus", soa.replace(ns, "foreign.example.test"), soa.replace("60", "-1")):
            with patch.object(owner, "lookup", side_effect=[{ns}, {value}]):
                owner.observed(rule, path, threading.Event())
            seen = private_json(path)
            self.assertEqual(seen["nameservers"],{"example.test":[ns]})
            self.assertEqual(seen["soa"],{"example.test":soa} if value == soa else {})

    def test_owner_control_and_delegation(self):
        with patch.object(owner, "lookup", return_value={"NS.EXAMPLE.TEST"}), owner.enabled(self.state):
            origin = private_json(self.state / "sites" / "origin.json")
            self.assertEqual(origin, {"sites":{"root":str(self.state / "sites"), "zones":self.spec["zones"]}})
            topology = Topology(lambda: None, "production", "release")
            self.assertEqual(topology.registry.snapshot(primary=True)["primary"], "celestia")
            with serve_control(topology.registry) as server:
                self.assertTrue(server.worker.is_alive())
                owner.observed(self.spec["zones"], self.state / "delegation.json", threading.Event())
                def view(account):
                    return server.control.dashboard.execute(server.control, {}, account, "jti", time.time()+30,
                                                            {"action":"dashboard", "op":"view"})
                rows = {r["id"]: r for r in view(self.account)["resources"]}
                self.assertEqual(rows["delegation:example.test"]["status"], "healthy")
                self.assertEqual(rows["package:gateway"]["actions"], [])
                self.assertEqual(rows["package:gateway"]["attributes"][0]["value"], "registry.example.test/gtw")
                self.assertEqual(rows["package:celestia"]["attributes"], [
                    {"label":"Source","value":"Built on server"},
                    {"label":"Image ID","value":"sha256:" + "b"*64}])
                self.assertEqual(rows["onboarding:first"]["actions"][0]["id"], "site.create")
                write_json(self.state / "delegation.json", dict(timestamp=1, nameservers={"example.test":["ns.example.test"]}))
                self.assertEqual(next(row for row in view(self.account)["resources"] if row["id"]=="delegation:example.test")["status"], "degraded")
                with self.assertRaises(PermissionError):
                    view("unknown")
        self.assertFalse((self.state / "lease.json").exists())
        self.assertNotIn("CELESTIA_DASHBOARD_FILE", os.environ)

    def test_config_cannot_shadow_ha_or_accept_unpinned_package(self):
        with patch.dict(os.environ, CELESTIA_MESH_SYNC_CONFIG="/test"):
            with self.assertRaises(ValueError), owner.enabled(self.state):
                pass
        self.spec["packages"]["gateway"] = "untagged"
        write_json(self.file, self.spec)
        with self.assertRaises(ValueError), owner.enabled(self.state):
            pass

    def test_dns_uses_native_render_and_cas(self):
        os.environ["DNS_PGHOST"] = "172.30.240.1"
        self.state.mkdir(mode=0o700)
        _, profiles = owner.configure(self.file, self.state)
        profile, = profiles.values()
        target = worker.DNS(self.root, profile)
        text = "$ORIGIN example.test.\n$TTL 3600\n@ IN SOA ns.example.test. hostmaster.example.test. 1 4 5 6 7\n"
        with patch.object(owner_dns, "query", side_effect=[b'{"revision":7,"zones":[]}',b'8']) as query, \
             patch.object(target, "cli", return_value={"zones":{"example.test.zone":text}}) as cli:
            snapshot = target.snapshot("dns")
            self.assertEqual([a["id"] for a in snapshot["actions"]], ["dns.zone"])
            fields = {f["id"]:f["value"] for f in snapshot["actions"][0]["fields"]}
            self.assertEqual(fields["primaryNameServer"], "ns.example.test")
            target.apply("dns.zone", fields)
            self.assertEqual(cli.call_args.args, ("corednsorchestrator", "--coredns-plan"))
            sql = query.call_args.args[0]
            self.assertIn("WHERE singleton AND revision=7", sql)
            self.assertIn(owner_dns.jsonb({"example.test":text.replace(" 1 4 ", " 8 4 ")}), sql)
        with patch.object(owner_dns, "query", return_value=b""):
            with self.assertRaises(dashboard_ops.Conflict):
                owner_dns.publish(target.spec, 7, {"example.test.zone":text})

    def test_offer_registered_site_records_and_recheck_scope(self):
        self.spec["zones"]["example.test"]["cloudflare_nameservers"] = ["alice.ns.cloudflare.com", "bob.ns.cloudflare.com"]
        write_json(self.file, self.spec)
        os.environ["DNS_PGHOST"] = "172.30.240.1"
        self.state.mkdir(mode=0o700)
        _, profiles = owner.configure(self.file, self.state)
        profile, = profiles.values()
        os.environ["CELESTIA_DASHBOARD_FILE"] = str(self.state / "dashboard.json")
        folder = self.state / "sites" / "docs.example.test"
        folder.mkdir(mode=0o700)
        write_json(folder / "site.json", dict(network="first", challenge="nova-" + 32*"a"))
        target = worker.DNS(self.root, profile)
        current = dict(revision=1, specification=dict(zones=[
            dict(name="example.test", primaryNameServer="ns.example.test", records=[])]))
        with patch.object(owner_dns, "read", return_value=current):
            snapshot = target.snapshot("dns")
            self.assertEqual(snapshot["actions"][-1]["label"], "Connect docs.example.test")
            self.assertEqual([x["type"] for x in snapshot["additions"]], ["TXT", "A"])
            write_json(folder / "site.json", dict(network="first", challenge="nova-" + 32*"b"))
            with self.assertRaises(ValueError):
                target.apply("dns.website", {})

    def test_no_access_to_other_networks_or_opaque_download_keys(self):
        self.state.mkdir(mode=0o700)
        write_json(self.root / "dashboard-workers.json", {"keys": {"socket":"/fake", "uid":10002}})
        owner.configure(self.file, self.state)
        cfg = private_json(self.state / "dashboard.json")
        grant = cfg["operators"][self.account]
        self.assertTrue(grant["keys"])
        self.assertEqual(list(dashboard.deployment_rows(cfg, grant, {"third"}, {"third"})), [])
        write_json(self.root / "dashboard-workers.json", {"keys": {"private_key":"reject"}})
        with self.assertRaises(ValueError):
            owner.configure(self.file, self.state)
