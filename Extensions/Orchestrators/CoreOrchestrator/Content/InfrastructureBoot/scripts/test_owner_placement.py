import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
import sys

import owner_services as builder
import owner_placement as placement
import enable_services

sys.path.insert(0, str(enable_services.SCRIPTS.parents[5] / "Tools/DeploymentKit"))
sys.path.insert(0, str(enable_services.SCRIPTS.parent / "deploy/celestia"))
import fleet_common
import dashboard
import dashboard_ops


class Placement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "queue").mkdir()
        for key, val in [
            ("UID", os.geteuid()),
            ("ROOT", self.root),
            ("OWNER", self.root / "installed.json"),
        ]:
            stub = patch.object(builder, key, val)
            stub.start()
            self.addCleanup(stub.stop)
        builder.save(builder.OWNER, dict(initial_account="admin"))
        self.now = int(time.time())
        self.scope = dict(
            network="internal", environment="development", deployment="alpha"
        )
        self.spec = dict(
            self.scope,
            runtime="docker",
            role="dns",
            package="net.epicnova.test",
            version="1.0.0",
            channel="beta",
            sha256="d" * 64,
            cpu_millis=1000,
            memory_mib=1024,
            disk_mib=2048,
        )
        self.node = dict(
            self.scope,
            runtimes=["docker"],
            roles=["dns"],
            cpu_millis=4000,
            memory_mib=4096,
            disk_mib=8192,
            healthy=True,
            draining=False,
            observed_at=self.now,
            latency_ms=1,
        )
        self.cfg = dict(
            offerings={"dns": self.spec},
            hosts={"east": self.node, "west": dict(self.node, latency_ms=300)},
            fleet_client=str(self.root / "fleet"),
            package_client=str(self.root / "pkg"),
        )
        builder.save(
            self.root / "fleet",
            dict(fleet_registry="https://fleet.invalid", view_token_file="view"),
        )
        builder.save(
            self.root / "pkg",
            dict(origin="https://catalog.invalid", catalog_token_file="catalog"),
        )
        self.save()

    def save(self):
        builder.save(self.root / "placement.json", self.cfg)

    def test_primary_review_is_single_use_and_bound_to_host(self):
        import threading
        from server_registry import write_json

        config = self.root / "dashboard.json"
        grant = dict(networks=["internal"], management=True, packages=True)
        write_json(
            config,
            dict(
                schema_version=1,
                operators={"admin": grant},
                networks={"internal": dict(label="Internal", party="internal")},
            ),
        )
        control = Mock()
        control.registry.lock = threading.RLock()
        control.registry.snapshot.return_value = dict(
            environment="development",
            deployment="alpha",
            term=1,
            revision=1,
            instances=[],
        )
        dash = dashboard.Dashboard(config)

        def submit(op, **fields):
            msg = dict(action="dashboard", op=op, **fields)
            dashboard.validate(msg)
            return dash.execute(control, {}, "admin", "session", time.time() + 60, msg)

        def handle(account, **request):
            if "services" in request:
                return builder.view(account)
            return builder.apply(
                account, request["rid"], request["action"], request["fields"]
            )

        with (
            patch.object(dashboard, "management", side_effect=handle),
            patch.object(placement.subprocess, "run") as start,
        ):
            rid = builder.view("admin")[0]["id"]
            review = submit(
                "prepare", id=rid, command="placement.apply", inputs={"host": "west"}
            )
            self.assertIn("west", review["preview"])
            self.assertIn(self.spec["sha256"], review["preview"])
            start.assert_not_called()
            submit("confirm", ticket=review["ticket"])
            self.assertEqual(self.job()["host"], "west")
            with self.assertRaises(dashboard.Conflict):
                submit("confirm", ticket=review["ticket"])
            start.assert_called_once()

    def test_expired_draining_mismatched_and_exhausted(self):
        self.assertEqual(placement.plan(self.cfg, {}, "dns")["host"], "east")
        for field, value in [
            ("network", "third"),
            ("environment", "production"),
            ("deployment", "beta"),
            ("cpu_millis", 999),
            ("observed_at", self.now - 121),
            ("healthy", False),
            ("draining", True),
            ("roles", []),
            ("runtimes", []),
        ]:
            cfg = dict(self.cfg, hosts={"east": dict(self.node, **{field: value})})
            with self.subTest(field=field), self.assertRaises(ValueError):
                placement.plan(cfg, {}, "dns", "east")
        with self.assertRaises(ValueError):
            placement.plan(dict(self.cfg, hosts={"auto": self.node}), {}, "dns")
        self.spec.update(environment="production")
        with self.assertRaises(ValueError):
            placement.plan(self.cfg, {}, "dns")

    def test_provider_order_budget_and_explicit_opt_in(self):
        self.cfg.update(
            hosts={},
            capacity={
                "pve": dict(self.node, provider="proxmox-vm", cost_cents=110),
                "cloud": dict(self.node, provider="ec2", cost_cents=10),
            },
        )
        policy = self.cfg["scaling"] = dict(
            providers=["proxmox-vm", "ec2"], monthly_budget_cents=150, max_nodes=2
        )
        choices = lambda: placement.choices(self.cfg, {}, "dns", self.now)
        self.assertEqual(choices(), [])
        policy["enabled"] = True
        policy["allow_aws"] = True
        self.assertEqual(choices()[0]["provider"], "proxmox-vm")
        policy["monthly_budget_cents"] = 65
        self.assertEqual(choices()[0]["provider"], "ec2")
        policy["allow_aws"] = False
        self.assertFalse(choices())
        policy["allow_aws"] = True
        reserve = dict(host="prior", provider="ec2", cost_cents=60)
        self.assertFalse(placement.choices(self.cfg, {"abc": reserve}, "dns", self.now))
        with self.assertRaises(ValueError):
            placement.plan(self.cfg, {}, "dns", "cloud")

    def queue(self):
        row = builder.view("admin")[0]
        self.assertTrue(dashboard.declared(row, row["actions"][0]))
        dashboard_ops.checked_projection(row)
        with patch.object(placement.subprocess, "run") as start:
            builder.apply("admin", row["id"], "placement.apply", {"host": "west"})
            start.assert_called_once()
            with self.assertRaises(ValueError):
                builder.apply("admin", row["id"], "placement.apply", {"host": "west"})
        self.assertFalse(builder.view("admin")[0]["actions"])
        return row

    def job(self):
        return next(iter(placement.load()[1].values()))

    def test_manual_approval_receipt_matches_digest(self):
        with self.assertRaises(ValueError):
            builder.view("guest")
        self.queue()
        with (
            patch.object(fleet_common, "call", return_value={"release": self.spec}),
            patch.object(
                fleet_common, "submit", return_value={"results": [{"ok": True}] * 2}
            ) as submit,
        ):
            placement.worker()
            jobs = submit.call_args.args[1]
            self.assertEqual([j["host"] for j in jobs], ["west", "west"])
            for job in jobs:
                fleet_common.check_job(job)
                self.assertEqual(
                    job["expectedTarget"],
                    fleet_common.digest(
                        ["west", "dns", "net.epicnova.test", "beta", "1.0.0", "d" * 64]
                    ),
                )
        self.assertEqual(self.job()["status"], "Assigned")
        report = dict(
            host="west",
            role="dns",
            confirmed=True,
            activeVersion="1.0.0",
            activeSha256="f" * 64,
        )
        with patch.object(fleet_common, "call", return_value={"items": [report]}):
            placement.worker()
            self.assertEqual(self.job()["status"], "Assigned")
            report["activeSha256"] = "d" * 64
            placement.worker()
            self.assertEqual(self.job()["status"], "Confirmed")

    def test_review_binds_scope_policy_and_expiry(self):
        row = builder.view("admin")[0]
        self.spec["sha256"] = "f" * 64
        self.save()
        with self.assertRaises(ValueError):
            builder.apply("admin", row["id"], "placement.apply", {"host": "west"})
        self.queue()
        self.spec["disk_mib"] = 3000
        self.save()
        with patch.object(placement, "dispatch") as submit:
            placement.worker()
            submit.assert_not_called()
        self.assertEqual(self.job()["status"], "Review")

    def test_timeout_never_replays(self):
        self.queue()
        with patch.object(placement, "dispatch", side_effect=TimeoutError) as dispatch:
            placement.worker()
            placement.worker()
            dispatch.assert_called_once()
        self.assertEqual(self.job()["status"], "Review")

    def test_enrollment_submission_is_durable_on_timeout(self):
        self.cfg.update(
            hosts={},
            capacity={"fresh": dict(self.node, provider="proxmox-vm", cost_cents=110)},
            scaling=dict(
                providers=["proxmox-vm"],
                monthly_budget_cents=150,
                max_nodes=2,
                enabled=True,
            ),
        )
        self.save()
        row = builder.view("admin")[0]
        with patch.object(placement.subprocess, "run"):
            builder.apply("admin", row["id"], "placement.apply", {"host": "auto"})
        with patch.object(placement, "dispatch", return_value=("Enrolling", "100")):
            placement.worker()
        self.cfg["hosts"]["fresh"] = self.node
        self.save()
        with (
            patch.object(
                fleet_common,
                "call",
                return_value={
                    "items": [dict(host="fresh", role="dns", confirmed=False)]
                },
            ),
            patch.object(placement, "dispatch", side_effect=TimeoutError) as submitted,
        ):
            placement.worker()
            placement.worker()
            submitted.assert_called_once()
        self.assertEqual(self.job()["status"], "Review")

    def test_cloud_requests_use_fixed_templates(self):
        client = Mock()
        client.run_instances.return_value = {"Instances": [{"InstanceId": "i-123"}]}
        client.run_task.return_value = {"tasks": [{"taskArn": "test"}]}
        job = {"id": "e" * 64, "host": "worker", "provider": "ec2"}
        self.assertEqual(
            placement.aws(
                {"launch_template": "lt-21ab", "template_version": 2}, job, client
            ),
            "i-123",
        )
        self.assertEqual(client.run_instances.call_args.kwargs["MaxCount"], 1)
        task = dict(
            cluster="cluster",
            task_definition="nova:3",
            subnets=["a"],
            security_groups=["b"],
        )
        job["provider"] = "fargate"
        self.assertEqual(placement.aws(task, job, client), "test")
        self.assertEqual(
            client.run_task.call_args.kwargs["networkConfiguration"][
                "awsvpcConfiguration"
            ]["assignPublicIp"],
            "DISABLED",
        )
