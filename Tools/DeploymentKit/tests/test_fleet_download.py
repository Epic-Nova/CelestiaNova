from pathlib import Path
import hashlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import broker_lab
import fleet_broker
from fleet_download import download
from fleet_secrets import credential
from celestia_release import ReleaseError


class Credentials(unittest.TestCase):
    def setUp(self):
        self.cfg = {"keyforge": {"origin": "https://vault.test", "shard": "staging",
                                 "keys": {"rabbitmq": "fleet.mirai.amqp", "cdn": "fleet.mirai.cdn",
                                          "github": "fleet.mirai.github"},
                                 "workload_token_file": "jwt"},
                    "cdn": {"origin": "https://cdn.test", "application": "abc",
                            "environment": "staging", "deployment": "release"},
                    "repositories": {"net.dns": "epic-nova/test"}}
        self.plan = {"DownloadType": "CDN", "version": "1.0.0", "packageId": "net.dns",
                     "sha256": hashlib.sha256(b"bytes").hexdigest()}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "data"

    @patch("fleet_secrets.call")
    def test_kvs_contract_and_deny(self, fetch):
        fetch.return_value = {"value": {"username": "test", "password": "secret"}}
        self.assertEqual(credential(self.cfg, "rabbitmq")["username"], "test")
        fetch.assert_called_once_with(self.cfg, "https://vault.test", "/v1/kvs/read",
                                      {"shard_id": "staging", "key": "fleet.mirai.amqp"},
                                      token="jwt", timeout=10)
        fetch.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            credential(self.cfg, "rabbitmq")

    @patch("fleet_secrets.call", return_value={"value": {"token": "t" * 36}})
    @patch("fleet_download.call")
    def test_protected_cdn_and_pins(self, request, lookup):
        def respond(cfg, origin, path, *args, **kw):
            self.assertEqual(kw["bearer"], "t" * 36)
            if path == "/v1/cdn/resolve":
                return dict(args[0], sha256=self.plan["sha256"], visibility="protected",
                            asset_path="/v1/cdn/assets/" + "c" * 64)
            self.assertTrue(path.endswith("?environment=staging&deployment=release"))
            kw["target"].write_bytes(b"bytes")

        request.side_effect = respond
        download(self.cfg, self.plan, self.target)
        self.assertEqual(lookup.call_count, 2)
        request.side_effect = lambda *a, **k: dict(a[3], visibility="public", asset_path="https://elsewhere",
                                                  sha256=self.plan["sha256"])
        with self.assertRaises(ReleaseError):
            download(self.cfg, self.plan, self.target)

    @patch("fleet_secrets.call", return_value={"value": {"token": "t" * 36}})
    @patch("fleet_download.call")
    def test_github_wrong_bytes(self, request, lookup):
        request.side_effect = lambda *a, **kw: kw["target"].write_bytes(b"corrupt")
        with self.assertRaises(ReleaseError):
            download(self.cfg, dict(self.plan, DownloadType="GitHub", assetId=17), self.target)
        self.assertFalse(self.target.exists())
        self.assertEqual(request.call_args.args[1:3],
                         ("https://api.github.com", "/repos/epic-nova/test/releases/assets/17"))

    @unittest.skipUnless(os.getenv("FLEET_TEST_BROKER_TLS"), "isolated RabbitMQ required")
    @patch("fleet_broker.call", return_value={"queued": 1})
    def test_read_only_subscription(self, relay):
        broker_lab.loopback(self)
        spec = dict(role="dns", package="net.dns", channel="stable")
        cfg = {"host": "mirai", "subscriptions": [spec], "relays": ["https://relay.test"]}
        ch = broker_lab.connect(self)
        broker_lab.bind(self, ch, ["mirai"])
        job = {"action": "reconcile", "host": "mirai", "role": "dns", "priority": "immediate"}
        fleet_broker.broadcast(ch, {"window": "1h", "releases": [dict(spec, version="1.0.1")]})
        channel = broker_lab.connect(self, listener=True)
        fleet_broker.receive(cfg, channel, lambda _: {})
        relay.assert_called_once_with(cfg, "https://relay.test", "/network", {"jobs": [job]},
                                      mutual=True, timeout=10)
        queue = fleet_broker.PREFIX + "host.mirai"
        fleet_broker.send(ch, queue, {"jobs": [dict(job, host="other")]})
        fleet_broker.receive(cfg, channel, lambda _: {})
        self.assertEqual(relay.call_count, 1)
        self.assertIsNone(channel.basic_get(queue)[0])
