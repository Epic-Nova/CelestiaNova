"""Public release scheduling, manager-side selection and private transport."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import broker_lab
import fleet_broker as broker
from fleet_common import WINDOWS
from fleet_host import Host
from fleet_node import Node
from fleet_registry import Registry
from fleet_tls import BrokerSocket, vpn_endpoint
from fleet_updates import eligible, inventory, select, subscriptions

DNS = dict(role="dns", package="net.dns", channel="stable")
WEB = dict(role="web", package="net.web", channel="stable")
MAIL = dict(role="mail", package="net.mail", channel="stable")
BATCH = dict(window="1h", releases=[dict(x, version="2.0.0") for x in (DNS, WEB)])


class ReleaseWindows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.policy = {"roles": {x["role"]: dict(x, feature_seconds=7200) for x in (DNS, WEB)},
                       "hosts": {"mirai": {"initial": ["dns"], "allowed": ["dns"]}}}
        (root / "policy").write_text(json.dumps(self.policy))
        self.registry = Registry(root / "policy", root / "db")
        self.db = sqlite3.connect(root / "db")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE releases(package_id,channel,version,sha256,accepted_at)")
        for spec in (DNS, WEB):
            self.release(spec, "1.0.0", "1970-01-01T00:00:00+00:00")

    def release(self, spec, version, now):
        if isinstance(now, int):
            now = datetime.fromtimestamp(now, timezone.utc).isoformat()
        self.db.execute("INSERT INTO releases VALUES(?,?,?,?,?)",
                        (spec["package"], "stable", version, "a" * 64, now))
        self.db.commit()

    def test_group_before_filter_and_confirm_after_publish(self):
        self.release(DNS, "2.0.0", 720)
        self.release(WEB, "2.0.0", 2220)
        plan = lambda now: self.registry.plan(self.db, self.policy, "mirai", "dns", now)
        self.assertEqual(plan(3599)["version"], "1.0.0")
        self.db.commit()
        self.registry.sent(self.registry.broadcasts(3599)[0], 3599)
        self.assertEqual(self.registry.broadcasts(3599), [])
        with patch("fleet_broker.broadcast", side_effect=OSError):
            with self.assertRaises(OSError):
                broker.announce(Mock(), self.registry, 3600)
        restarted = Registry(self.registry.path, self.registry.database)
        self.assertEqual(restarted.broadcasts(3600), [BATCH])
        with patch("fleet_broker.broadcast") as send, patch("fleet_broker.send") as direct:
            channel = Mock()
            broker.announce(channel, restarted, 3600)
            send.assert_called_once_with(channel, BATCH)
            direct.assert_not_called()
        self.assertEqual(plan(3600)["version"], "2.0.0")
        self.db.commit()
        self.assertEqual(restarted.broadcasts(3601), [])
        self.assertEqual(restarted.broadcasts(7199), [])
        self.release(DNS, "2.0.1", 3602)
        self.assertEqual(restarted.broadcasts(3602), [
            dict(window="immediate", releases=[dict(DNS, version="2.0.1")])])

    def test_all_feature_windows_and_replay(self):
        self.release(DNS, "1.1.0", 3601)
        for key, delay in WINDOWS.items():
            due = 3600 + delay if delay else 3601
            spec = dict(DNS, update_window=key)
            self.assertEqual(eligible(self.db, spec, due - 1)[0], "1.0.0")
            self.assertEqual(eligible(self.db, spec, due), ("1.1.0", "a" * 64, due, key))
        with self.assertRaises(ValueError):
            eligible(self.db, dict(DNS, update_window="15m"), 3601)


class HostFilter(unittest.TestCase):
    def test_primary_approval_is_private_and_bound_to_one_revision(self):
        job = dict(action="reconcile", host="mirai", role="dns")
        with self.assertRaises(PermissionError):
            Node.approved(job)
        with tempfile.TemporaryDirectory() as tmp:
            host = Host({"host": "mirai"}, Mock(root=Path(tmp)), Mock())
            host.registry = Mock(return_value=dict(host="mirai", role="dns", target="b" * 64))
            host.stage = Mock()
            approved = Node.approved(dict(job, target="a" * 64))
            with self.assertRaisesRegex(RuntimeError, "after primary approval"):
                host.execute(approved, Mock())
            host.stage.assert_not_called()

    def test_manager_uses_registered_versions_only(self):
        cfg = {"host": "a", "containers": {"dns1": "https://dns1.test", "web1": "https://web1.test"},
               "subscriptions": [dict(DNS, host="dns1"), dict(WEB, host="web1")]}
        manager = Node(cfg)
        routes = subscriptions(cfg)
        self.assertEqual(select(BATCH, routes, manager.installed), [])
        for target in cfg["containers"]:
            manager.handle("/register", {"kind": "base", "host": target},
                           {"host": target, "boot": "a" * 32, "active": {
                               "dns": {"package": "net.dns", "version": "2.0.0"}}})
        self.assertEqual(select(BATCH, routes, manager.installed), [
            dict(action="reconcile", host="web1", role="web", priority="immediate")])
        with patch("fleet_node.time.monotonic", return_value=time.monotonic() + 100):
            self.assertEqual(select(BATCH, routes, manager.installed), [])
        with self.assertRaises(ValueError):
            subscriptions(dict(cfg, subscriptions=[dict(DNS, host="foreign")]))
        with self.assertRaises(ValueError):
            select(dict(BATCH, jobs=[]), routes, manager.installed)
        with self.assertRaises(ValueError):
            select(dict(BATCH, releases=[dict(DNS, version="1.0.1", url="invalid")]), routes, manager.installed)

    def test_stopped_or_unreported_instance_needs_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = Mock(root=Path(tmp))
            folder = worker.root / "journal"
            folder.mkdir()
            for reported, stopped in ((True, True), (False, False), (True, False)):
                (folder / "dns.json").write_text(json.dumps(
                    dict(reported=reported, active=dict(packageId="net.dns", version="1.0.0"))))
                worker.runtime.stopped.return_value = stopped
                self.assertEqual(bool(inventory(worker)), reported and not stopped)

    def test_wrong_channel_or_package_and_duplicate_hints(self):
        routes = subscriptions({"host": "b", "subscriptions": [DNS, DNS]})
        for item in (dict(DNS, channel="beta"), dict(DNS, package="net.other")):
            self.assertEqual(select(dict(BATCH, releases=[dict(item, version="1.2.3")]), routes, lambda _: {}), [])
        self.assertEqual(len(select(dict(BATCH, releases=BATCH["releases"] * 2), routes, lambda _: {})), 1)


class Transport(unittest.TestCase):
    def test_no_vpn_no_login_and_no_plaintext(self):
        cfg = {"interface": "wg-updates", "vpn_ip": "10.72.0.2"}
        for dev, kind, flags in (("eth0", "wireguard", ["UP"]), ("wg-updates", "tun", ["UP"]),
                                 ("wg-updates", "wireguard", [])):
            with patch("fleet_tls.ip_json", side_effect=[
                    [dict(flags=flags, linkinfo={"info_kind": kind})], [dict(dev=dev)]]):
                with self.assertRaises(PermissionError):
                    vpn_endpoint(cfg)
        for ip in ("127.0.0.1", "8.8.8.8", "::1", "192.0.2.9"):
            with self.assertRaises(ValueError):
                vpn_endpoint(dict(cfg, vpn_ip=ip))
        with patch("fleet_broker.credential") as vault, patch("fleet_broker.transport", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                broker.connect({"broker": cfg})
            with self.assertRaises(KeyError):
                broker.connect({"broker_file": "plaintext"})
            vault.assert_not_called()

    def test_cipher_checked_before_login(self):
        with patch.object(ssl.SSLSocket, "do_handshake"):
            sock = BrokerSocket.__new__(BrokerSocket)
            with patch.object(sock, "version", return_value="TLSv1.3"), \
                    patch.object(sock, "cipher", return_value=("TLS_AES_128_GCM_SHA256",)):
                with self.assertRaises(ssl.SSLError):
                    sock.do_handshake()


@unittest.skipUnless(os.getenv("FLEET_TEST_BROKER_TLS"), "isolated RabbitMQ required")
class LiveBroadcast(unittest.TestCase):
    @patch("fleet_broker.call")
    def test_all_receive_same_bytes_and_filter_locally(self, relay):
        broker_lab.loopback(self)
        publisher = broker_lab.connect(self)
        hosts = {"a": [DNS, WEB], "b": [DNS], "c": [MAIL]}
        broker_lab.bind(self, publisher, list(hosts))
        broker.broadcast(publisher, BATCH)
        reader = broker_lab.connect(self, listener=True)
        for host, local in hosts.items():
            tag, _, payload = reader.basic_get(broker.PREFIX + "host." + host)
            self.assertEqual(payload, json.dumps(BATCH).encode())
            reader.basic_nack(tag.delivery_tag, requeue=True)
            count = {"a": 2, "b": 1, "c": 0}[host]
            relay.reset_mock()
            relay.return_value = {"queued": count}
            cfg = dict(host=host, subscriptions=local, relays=["https://relay.test"])
            broker.receive(cfg, reader, lambda _: {})
            if count:
                jobs = relay.call_args.args[3]["jobs"]
                self.assertEqual([job["role"] for job in jobs], [spec["role"] for spec in local])
                self.assertTrue(all(job["host"] == host and job["priority"] == "immediate" for job in jobs))
            else:
                relay.assert_not_called()

    def test_reject_tls_downgrade_wrong_name_and_missing_client(self):
        profile = broker_lab.profile()
        args = ["openssl", "s_client", "-brief", "-ign_eof", "-connect", "127.0.0.1:" + str(profile["port"]),
                "-CAfile", profile["ca_file"], "-verify_return_error", "-verify_hostname"]
        good = ["-cert", profile["cert"], "-key", profile["key"]]
        server = broker_lab.profile("rabbit")
        wrong_eku = ["-cert", server["cert"], "-key", server["key"]]
        for hostname, options in [("wrong.internal", good), ("rabbit.internal", []),
                                  ("rabbit.internal", wrong_eku), ("rabbit.internal", good + ["-tls1_2"]),
                                  ("rabbit.internal", good + ["-ciphersuites", "TLS_AES_128_GCM_SHA256"])]:
            check = subprocess.run(args + [hostname] + options, input=b"", timeout=5, capture_output=True)
            self.assertNotEqual(check.returncode, 0, (options, check.stderr))
