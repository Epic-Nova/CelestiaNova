from pathlib import Path
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fleet_broker as broker
from fleet_common import WINDOWS, check_job
from fleet_host import transition, Host
from fleet_node import Node
from fleet_registry import Registry
from fleet_runtime import Runtime


def task(action="reconcile", **kw):
    return {"action": action, "host": "mirai", "role": "dns", **kw}


def plan(version="1.0.1"):
    return {"host": "mirai", "role": "dns", "packageId": "net.dns", "released": 1000,
            "featureSeconds": 3600, "sha256": "b" * 64, "target": "v2", "version": version}


OLD = {"id": "1" * 32, "packageId": "net.dns", "version": "1.0.0", "sha256": "a" * 64}
NEW = dict(OLD, id="2" * 32, version="1.0.1", sha256="b" * 64)


class Timing(unittest.TestCase):
    def test_patch_boundary_and_feature_clock(self):
        for now in [1020, 1299, 1300, 1301]:
            state = transition({"active": OLD}, plan(), dict(NEW), now)
            self.assertEqual(state["pending"][OLD["id"]]["due"], now)
            self.assertEqual(state["active"]["patchDeadline"], 1300)
            self.assertEqual(state["active"]["late"], now > 1300)
        state = transition({"active": OLD}, plan("1.1.0"), dict(NEW, version="1.1.0"), 5000)
        self.assertEqual(state["pending"][OLD["id"]]["due"], 8600)
        with self.assertRaises(ValueError):
            transition(state, plan(), NEW, 5100)

    def test_all_windows(self):
        self.assertEqual(list(WINDOWS.values()), [0, 60, 300, 600, 1800, 3600])
        for priority, seconds in WINDOWS.items():
            queue, due = broker.classify(task(priority=priority), 3603)
            self.assertEqual(queue, broker.PREFIX + priority)
            self.assertEqual(due, 3600 + seconds if seconds else 3603)
        self.assertEqual(broker.classify(task("retire", old=OLD["id"], priority="1h"), 3603)[1], 3603)
        with self.assertRaises(ValueError):
            check_job(task(command="whoami"))
        with self.assertRaises(ValueError):
            check_job(task("exec"))

    def test_registry_filter_replay_and_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            token = "z" * 36
            (root / "token").write_text(token)
            cfg = {"hosts": {"mirai": {"allowed": ["dns"], "token_file": str(root / "token"),
                                       "initial": ["dns"]}},
                   "roles": {"dns": {"package": "net.dns", "channel": "stable", "feature_seconds": 7200}}}
            (root / "roles").write_text(json.dumps(cfg))
            db = root / "db"
            service = Registry(root / "roles", db)
            with sqlite3.connect(db) as con:
                con.execute("CREATE TABLE releases(package_id,channel,version,sha256,accepted_at)")
                con.executemany("INSERT INTO releases VALUES(?,?,?,?,?)",
                                [(pkg, "stable", "1.0.1", NEW["sha256"], 800)
                                 for pkg in ["net.dns", "net.mail", "net.api"]])
            jobs = service.notices(1000)
            self.assertEqual(jobs, [task(priority="immediate", DownloadType="PackageServer")])
            service.confirmed(jobs, 1000)
            self.assertEqual(service.notices(1010), [])
            self.assertEqual(service.notices(1030), jobs)
            service = Registry(root / "roles", db)
            with self.assertRaises(PermissionError):
                service.request("plan", "mirai", "dns", "bad", {})
            target = service.request("plan", "mirai", "dns", token, {})
            self.assertEqual(target["released"], 1000)
            receipt = {"target": target["target"], "active": NEW, "pending": {OLD["id"]: 1200}}
            service.request("report", "mirai", "dns", token, receipt)
            self.assertEqual(service.notices(1199), [])
            self.assertEqual(service.notices(1200), [task("retire", old=OLD["id"], priority="immediate")])
            service.request("report", "mirai", "dns", token, dict(receipt, pending={}))
            self.assertEqual(service.notices(1201), [])

    @patch("fleet_node.elected", return_value=("primary", 7))
    def test_desktop_stops_on_error_and_rejects_follower(self, elected):
        node = Node({"instance": "follower"})
        data = {"term": 7, "chained": True, "jobs": [task(), task("status"), task()]}
        peer = {"kind": "client", "hosts": ["mirai"], "actions": ["status", "reconcile"]}
        with self.assertRaises(PermissionError):
            node.handle("/batch", peer, data)
        node.cfg["instance"] = "primary"
        node.run = Mock(side_effect=[{}, RuntimeError(), {}])
        result = node.handle("/batch", peer, data)
        self.assertEqual([x["ok"] for x in result["results"]], [True, False])
        self.assertEqual(node.run.call_count, 2)

    @patch("fleet_runtime.command")
    def test_systemd_identity_and_exit(self, cmd):
        rt = Runtime({"root": "/var/lib/celestia-fleet", "runtime": "systemd"})
        item = dict(OLD, handle="a" * 32)
        cmd.return_value = "b" * 32
        with self.assertRaises(RuntimeError):
            rt.stop(item)
        self.assertEqual(cmd.call_count, 1)
        cmd.side_effect = [item["handle"], "active", "", "inactive"]
        rt.stop(item)
        cmd.assert_any_call("systemctl", "stop", "celestia-role@" + item["id"] + ".service")

    def test_recheck_before_stop_and_keep_last_healthy_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Mock(root=Path(tmp))
            runtime.stopped.return_value = False
            host = Host({"host": "mirai"}, runtime, Mock())
            host.registry = Mock(return_value=plan())
            state = transition({"active": OLD}, plan(), dict(NEW), 1050)
            path = runtime.root / "journal/dns.json"
            path.write_text(json.dumps(state))
            job = task("retire", old=OLD["id"])
            runtime.healthy.return_value = False
            with self.assertRaises(RuntimeError):
                host.execute(job, Mock())
            runtime.healthy.return_value = True
            with self.assertRaises(PermissionError):
                host.execute(job, Mock(side_effect=[None, None, PermissionError()]))
            host.registry.side_effect = [plan(), plan(), plan("1.1.0")]
            with self.assertRaises(RuntimeError):
                host.execute(job, Mock())
            host.registry.side_effect = None
            runtime.stop.assert_not_called()
            host.execute(job, Mock())
            host.execute(job, Mock())
            runtime.stop.assert_called_once_with(state["pending"][OLD["id"]])

    @unittest.skipUnless(os.environ.get("FLEET_TEST_AMQP"), "isolated RabbitMQ required")
    def test_real_broker_flush(self):
        conn, ch = broker.connect({"broker_file": os.environ["FLEET_TEST_AMQP"]})
        try:
            jobs = [task(priority=priority) for priority in WINDOWS]
            broker.publish(ch, jobs * 2 + [task("status", priority="1m")])
            broker.ingress(ch, 3601)
            delivered = []

            def dispatch(batch):
                delivered.append(batch)
                return {"results": [{"ok": True} for x in batch]}

            for key, delay in WINDOWS.items():
                due = 3600 + delay if delay else 3601
                before = len(delivered)
                broker.flush(ch, broker.PREFIX + key, due - 1, dispatch)
                self.assertEqual(len(delivered), before)
                broker.flush(ch, broker.PREFIX + key, due, dispatch)
                self.assertEqual(len(delivered), before + 1)
                self.assertEqual(len(delivered[-1]), 2 if key == "1m" else 1)
        finally:
            conn.close()
