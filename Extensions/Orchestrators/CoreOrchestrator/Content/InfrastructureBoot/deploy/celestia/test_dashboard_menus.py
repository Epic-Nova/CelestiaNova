"""Contract checks shared by the connected terminal and the web portal."""
from contextlib import redirect_stderr
from importlib.util import find_spec
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import dashboard
import dashboard_inject
import dashboard_keys
from server_registry import write_json


MENUS = ("instances", "gateways", "sites", "dns", "mail", "vpn", "certificates", "fleet", "backups",
         "keyforge", "services", "servers", "storage")
SNAPSHOT = dict(environment="development", deployment="lab", term=1, revision=2, instances=[])


class MenuTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "dashboard.json"
        self.grant = dict(networks=["assigned"])
        self.cfg = dict(schema_version=1, operators=dict(account=self.grant),
                        networks=dict(assigned=dict(party="first", label="Lab"),
                                      private=dict(party="third", label="Unassigned tenant")))
        self.control = Mock()
        self.control.registry.lock = threading.RLock()
        self.control.registry.snapshot.return_value = SNAPSHOT
        self.control.traffic.return_value = {"targets": []}
        self.dashboard = dashboard.Dashboard(self.file)

    def call(self, operation="view", **fields):
        write_json(self.file, self.cfg)
        request = dict(action="dashboard", op=operation, **fields)
        dashboard.validate(request)
        return self.dashboard.execute(self.control, {}, "account", "session", time.time() + 60, request)

    def test_release_schema(self):
        source = Path(dashboard.__file__).with_name("dashboard-menus.json")
        document = json.loads(source.read_text(encoding="utf-8"))
        self.assertEqual(document["$schema"], "./dashboard-menus.schema.json")
        schema = json.loads((source.parent / document["$schema"]).read_text(encoding="utf-8"))
        self.assertEqual(document["schema_version"], schema["properties"]["schema_version"]["const"])
        if find_spec("jsonschema"):
            from jsonschema import validate
            validate(document, schema)
        definitions = dashboard.menu_definitions()
        self.assertEqual(tuple(definitions), MENUS)
        for menu in definitions.values():
            for contract in (*menu["commands"].values(), *menu.get("owner_commands", {}).values()):
                fields = contract.get("fields", {})
                optional = contract.get("optional", {})
                self.assertFalse(fields.keys() & optional.keys())
                self.assertLessEqual(len(fields) + len(optional), 32)
                if "secret" in (*fields.values(), *optional.values()):
                    self.assertEqual(contract["source"], "key")
                    self.assertEqual(contract["mode"], "download")

    def test_pinning_orders_empty_sections_without_granting_actions(self):
        self.assertEqual(self.call()["sections"], [])
        self.grant["menus"] = list(reversed(MENUS))
        response = self.call()
        self.assertEqual(response["schema_version"], 1)
        self.assertEqual(tuple(item["id"] for item in response["sections"]), MENUS)
        self.assertEqual(response["resources"], [])
        for item in response["sections"]:
            self.assertEqual(item["state"], "empty")
            self.assertTrue(item["description"] and item["empty"])
            self.assertEqual(set(item), {"id", "label", "state", "description", "empty"})
        self.assertNotIn("Unassigned", json.dumps(response))
        with self.assertRaises(dashboard.Conflict):
            self.call("download", id="key:denied", command="download", inputs={})
        self.grant["networks"] = []
        self.assertEqual(self.call()["sections"], [])

    def owner_mail(self):
        self.cfg["networks"]["internal"] = dict(party="internal", label="Core")
        self.cfg["packages"] = {"stalwart": "sha256:" + "d"*64}
        self.grant.update(networks=["internal"], packages=True, management=True, mail=True, owner_routes=True,
                          menus=["mail"])
        self.domains = {"new.test": dict(present=False, users=[], revision="a"*64),
                        "live.test": dict(present=True, users=["alice"], revision="b"*64)}
        self.apply = Mock()
        def worker(account, **change):
            self.assertEqual(account, "account")
            if change == {"mail": "view"}:
                return self.domains
            if change.get("mail") == "apply":
                return self.apply(**change)
            return [] if change else {}
        stub = patch.object(dashboard, "management", side_effect=worker)
        self.addCleanup(stub.stop)
        return stub.start()

    def test_owner_mail_grants_are_separate_from_profiles_and_the_stalwart_service(self):
        worker = self.owner_mail()
        rows = {r["id"]: r for r in self.call()["resources"]}
        self.assertFalse(rows["service:stalwart"]["actions"])
        create, reset = rows["managed:mail:live.test"]["actions"]
        self.assertEqual(create["fields"][0]["type"], "text")
        self.assertEqual(reset["fields"][0]["options"], ["alice"])
        self.assertTrue(reset["danger"])
        self.assertEqual([a["id"] for a in rows["managed:mail:new.test"]["actions"]], ["mail.domain-create"])
        profile = dict(id="ops:mail", section="mail")
        self.assertFalse(dashboard.declared(profile, create))
        self.assertFalse(dashboard.declared(profile, reset))
        self.assertTrue(dashboard.declared(profile, dict(create, fields=[dict(id="name", type="select")])))
        for key in ("management", "mail", "packages"):
            self.grant[key] = False
            worker.reset_mock()
            self.assertNotIn("live.test", json.dumps(self.call()))
            with self.assertRaises(dashboard.Conflict):
                self.call("prepare", id="managed:mail:new.test", command="mail.domain-create", inputs={})
            self.assertFalse(any("mail" in c.kwargs for c in worker.call_args_list))
            self.grant[key] = True
        self.domains["live.test"]["users"] = ["admin"]
        page = self.call()
        self.assertIn("service:stalwart", {r["id"] for r in page["resources"]})
        self.assertFalse(any(r["id"].startswith("managed:mail:") for r in page["resources"]))
        self.assertTrue(page["warnings"])

    def test_mail_approval_returns_a_password_once_and_never_through_messages_or_audit(self):
        self.owner_mail()
        secret = "Z"*43
        audit = io.StringIO()
        for domain, operation, inputs, success in (
                ("new.test", "mail.domain-create", {}, "Created mail domain."),
                ("live.test", "mail.user-create", {"name": "new.box"}, "Created mailbox."),
                ("live.test", "mail.user-password", {"user": "alice"}, "Changed mailbox password.")):
            expected = dict(message=success)
            if inputs:
                expected.update(credential=secret)
            self.apply.reset_mock()
            self.apply.return_value = dict(expected)
            proposal = self.call("prepare", id="managed:mail:"+domain, command=operation, inputs=inputs)
            self.assertIn(next(iter(inputs.values()))+"@"+domain if inputs else domain, proposal["preview"])
            self.assertNotIn(secret, repr((proposal, self.dashboard.pending, self.call())))
            self.apply.assert_not_called()
            with redirect_stderr(audit):
                self.assertEqual(self.call("confirm", ticket=proposal["ticket"]), expected)
                with self.assertRaises(dashboard.Conflict):
                    self.call("confirm", ticket=proposal["ticket"])
            self.apply.assert_called_once()
            payload = self.apply.call_args.kwargs
            self.assertEqual(payload["domain"], domain)
            self.assertEqual(payload["revision"], self.domains[domain]["revision"])
            self.assertEqual(payload["fields"], inputs)
            self.assertTrue(time.time() < payload["until"] <= time.time()+30)
            self.assertNotIn(secret, repr((audit.getvalue(), self.dashboard.pending, self.call())))
        for bad in (dict(message=secret, credential=secret), dict(message=success, credential="unsafe\n")):
            self.apply.return_value = bad
            proposal = self.call("prepare", id="managed:mail:live.test", command="mail.user-password", inputs={"user":"alice"})
            with redirect_stderr(audit), self.assertRaises(dashboard.Conflict):
                self.call("confirm", ticket=proposal["ticket"])
        self.assertNotIn(secret, audit.getvalue())

    def test_mail_rejects_bad_names_unlisted_users_and_expired_permissions(self):
        self.owner_mail()
        def prepare(command="mail.user-create", **inputs):
            return self.call("prepare", id="managed:mail:live.test", command=command, inputs=inputs)
        for name in ("", "admin", "alice", "x"*65, "A", ".first", "x.", "a..b", "alice@else.test", "a\n"):
            with self.subTest(name=name), self.assertRaises(dashboard.BadInput):
                prepare(name=name)
        with self.assertRaises(dashboard.BadInput):
            prepare("mail.user-password", user="other")
        with self.assertRaises(dashboard.BadInput):
            prepare(name="ok", password="forbidden")
        with self.assertRaises(PermissionError):
            prepare("mail.domain-create")
        proposal = prepare(name="new")
        self.grant["mail"] = False
        with self.assertRaises(dashboard.Conflict):
            self.call("confirm", ticket=proposal["ticket"])
        self.apply.assert_not_called()

    def test_malformed_pins_fail_closed(self):
        for invalid in ("vpn", {"vpn": False}, ["unknown"], ["vpn", False]):
            self.grant["menus"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises((ValueError, PermissionError)):
                self.call()

    def test_wireguard_access_and_worker_outage(self):
        self.grant.update(keys=True, menus=["certificates"])
        self.cfg["keys"] = {"socket": "/unused"}
        with patch.object(dashboard_keys, "view", side_effect=ValueError("private-path")):
            failed = self.call()
        self.assertNotIn("private-path", json.dumps(failed))
        self.assertEqual([s["state"] for s in failed["sections"]], ["unavailable", "unavailable"])
        personal, _ = dashboard_keys._item("account", dict(kind="wireguard", network="assigned"),
                                           "Laptop", "WireGuard", "", [], True)
        with patch.object(dashboard_keys, "view", return_value=[personal, dict(personal, network="private")]):
            response = self.call()
        self.assertEqual([s["state"] for s in response["sections"]], ["ready", "empty"])
        self.assertEqual(response["resources"], [personal])
        self.assertEqual(personal["actions"][0]["fields"][0]["type"], "secret")
        self.assertNotIn("private", json.dumps(response))

    def test_invalid_keyforge_command_hidden_and_refused_for_direct_calls(self):
        self.grant["keys"] = True
        self.cfg["keys"] = {"socket": "/unused"}
        for kind in ("wireguard", "server-certificate"):
            with self.subTest(kind=kind):
                item, _ = dashboard_keys._item("account", dict(kind=kind, network="assigned"),
                                               "Test", kind, "", [], True)
                otp = dict(id="otp", type="secret", label="Code", required=True)
                for fields in ([], [dict(otp, value="prefilled")], [dict(otp, options=["prefilled"])]):
                    item["actions"][0]["fields"] = fields
                    with patch.object(dashboard_keys, "view", return_value=[dict(item)]), \
                            patch.object(dashboard_keys, "download") as release:
                        self.assertFalse(self.call()["resources"][0]["actions"])
                        with self.assertRaises(PermissionError):
                            self.call("download", id=item["id"], command="download", inputs={})
                        release.assert_not_called()

    def test_static_site_fields_and_source(self):
        integrations = {"account_url": "https://portal.example.test/network/?account-settings=open",
                        "legal_url": "https://legal.example.test/notice"}
        row = dict(id="site:web.example.test", section="sites")
        for options in ({}, {"legal_url": integrations["legal_url"]},
                        {"account_url": integrations["account_url"]}, integrations):
            fields = [{"id": "artifact", "type": "archive"}, *dashboard_inject.fields(dict(integrations=options))]
            action = dict(id="site.stage", fields=fields)
            self.assertTrue(dashboard.declared(row, action))
            self.assertFalse(dashboard.declared(dict(row, id="ops:other"), action))
            self.assertFalse(dashboard.declared(row, dict(action, fields=fields[1:])))
            self.assertFalse(dashboard.declared(row, dict(action, fields=fields + [dict(id="extra", type="text")])))

    def test_order_and_availability_are_consistent_across_pages(self):
        rows = [dict(id=f"ops:dns:{i}", section="dns", actions=[], status="unknown", detail="d"*500)
                for i in range(150)]
        rows.append(dict(id="mesh:api:a", section="instances", actions=[], status="healthy"))
        first = dashboard.page(SNAPSHOT, [], rows, 0, [], ["vpn"])
        second = dashboard.page(SNAPSHOT, [], rows, first["next_cursor"], [], ["vpn"])
        self.assertEqual(first["sections"], second["sections"])
        self.assertEqual([s["state"] for s in second["sections"]], ["ready", "unavailable", "empty"])
        self.assertLess(len(json.dumps(first).encode()), 65536)


if __name__ == "__main__":
    unittest.main()
