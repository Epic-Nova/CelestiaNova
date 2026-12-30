"""No kernel routing or external networking. BIRD talks only to loopback."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from pull_health import collect, lease
from regional_edge import Gate, Speaker, distinct, select, TTL

CONFIG = json.loads(Path(__file__).with_name("regions.example.json").read_text(), object_pairs_hook=distinct)


def port(ip):
    with socket.socket() as sock:
        sock.bind((ip, 0))
        return sock.getsockname()[1]


class Regional(unittest.TestCase):
    def setUp(self):
        self.edge = select(CONFIG, "fra-a", True)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)

    def test_scoped_bindings(self):
        for name, cfg in CONFIG["regions"].items():
            for node, endpoint in cfg["nodes"].items():
                edge = select(CONFIG, node, False)
                self.assertEqual(name, edge.region)
                self.assertEqual(tuple(cfg["ingresses"]), edge.ingresses)
                self.assertEqual(edge.bindings()["CELESTIA_L4_LISTEN"], endpoint["address"] + ":443")
                with self.assertRaises(ValueError):
                    edge.bird_config()
        self.assertEqual(self.edge.bindings()["CELESTIA_L4_LISTEN"], "192.0.2.10:443,203.0.113.10:443")
        v6 = deepcopy(CONFIG)
        v6["regions"]["fra"]["nodes"]["fra-a"]["address"] = "2001:db8::10"
        self.assertEqual(select(v6, "fra-a", False).bindings()["CELESTIA_L4_LISTEN"], "[2001:db8::10]:443")
        for field, invalid in (("address", "203.0.113.10"), ("source", "10.77.20.11"),
                               ("peer", "192.0.2.11"), ("asn", 12), ("asn", 64512)):
            config = deepcopy(CONFIG)
            config["regions"]["fra"]["nodes"]["fra-b"][field] = invalid
            with self.assertRaises(ValueError):
                select(config, "fra-a", True)
        for text in ("/bad.env\nINJECT=x", "/etc/../private.pem"):
            with self.assertRaises(ValueError):
                select(dict(CONFIG, ca=text), "fra-a", True)
        with self.assertRaises(ValueError):
            json.loads('{"vip":1,"vip":2}', object_pairs_hook=distinct)

    def test_dns_alignment(self):
        def read(name):
            return json.loads(Path(__file__).with_name(name).read_text(), object_pairs_hook=distinct)

        peers = read("dns-peers.example.json")
        zone = read("gateway-geodns.example.json")["zones"][0]
        endpoints = zone["geoDNS"]["endpoints"]
        self.assertEqual(set(peers), {item["node"] for item in endpoints})
        self.assertEqual({record["value"] for record in zone["records"] if record["type"] == "A"},
                         {item["address"] for item in endpoints})
        for item in endpoints:
            edge = select(CONFIG, item["node"], False)
            self.assertEqual((edge.region, edge.address), (item["region"], item["address"]))

    def test_hysteresis_and_leases(self):
        path = self.directory / "fra-a.json"
        gate = Gate(self.edge, self.directory)
        for i in range(3):
            gate.update(True, 100 + i)
            self.assertEqual(gate.active, i == 2)
        first = path.read_text()
        self.assertTrue(json.loads(lease(self.edge, first, 103))["healthy"])
        gate.update(False, 103)
        self.assertEqual(path.read_text(), first)
        gate.update(False, 104)
        self.assertFalse(json.loads(path.read_text())["healthy"])
        for i in range(3):
            gate.update(True, 105 + i)
        self.assertTrue(gate.active)
        gate.update(True, 107 + TTL)
        self.assertFalse(gate.active)
        for now in (101, 102 + TTL):
            with self.assertRaises(ValueError):
                lease(self.edge, first, now)
        for fields in (dict(node="fra-b"), dict(region="iad"), dict(address="192.0.2.11"),
                       dict(healthy=1), dict(extra=1), dict(expires_at=9999)):
            with self.assertRaises(ValueError):
                lease(self.edge, json.dumps(dict(json.loads(first), **fields)), 103)
        gate.close()
        self.assertFalse(json.loads(path.read_text())["healthy"])

    def test_health_transport(self):
        wg = b'[{"linkinfo":{"info_kind":"wireguard"},"flags":["UP"]}]'
        with patch("pull_health.capture", side_effect=[wg, b'[{"dev":"other"}]']) as cmd:
            with self.assertRaises(ValueError):
                asyncio.run(collect(self.edge, "10.92.10.11", "wg-edge"))
            self.assertEqual(cmd.call_count, 2)
        with patch("pull_health.capture", side_effect=[wg, b'[{"dev":"wg-edge"}]', b"record"]) as cmd:
            self.assertEqual(asyncio.run(collect(self.edge, "10.92.10.11", "wg-edge")), b"record")
            args = cmd.call_args.args
            self.assertIn("StrictHostKeyChecking=yes", args)
            self.assertIn("HostKeyAlias=celestia-edge-fra-a", args)
            self.assertIn("/run/celestia-edge/fra-a.json", args)

    def test_bird_withdraw(self):
        source, peer = "127.0.0.1", "127.0.0.2"
        local_port, peer_port = port(source), port(peer)
        edge = replace(self.edge, bgp=dict(self.edge.bgp, source=source, peer=peer))
        speaker = Speaker(self.directory, edge.bird_config(local_port, peer_port))
        gate = Gate(edge, self.directory, speaker)
        conf = self.directory / "collector.conf"
        ctl = self.directory / "collector.ctl"
        conf.write_text(f"""router id 10.77.0.3;
protocol device {{}}
protocol bgp collector {{
    local {peer} port {peer_port} as {edge.bgp['peer_asn']};
    neighbor {source} port {local_port} as {edge.bgp['asn']};
    strict bind yes;
    multihop 2;
    graceful restart off;
    connect delay time 1;
    connect retry time 5;
    keepalive time 3;
    hold time 9;
    ipv4 {{ import all; export none; }};
}}
""")
        receiver = subprocess.Popen(["bird", "-f", "-c", conf, "-s", ctl,
                                     "-P", self.directory / "collector.pid"])
        self.addCleanup(receiver.wait, timeout=3)
        self.addCleanup(receiver.terminate)
        self.addCleanup(gate.close)

        def expect_routes(routed):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                self.assertIsNone(receiver.poll())
                if ctl.exists():
                    routes = subprocess.check_output(["birdc", "-s", ctl, "show", "route"],
                                                     timeout=2, text=True)
                    prefixes = [line.split()[0] for line in routes.splitlines() if "/" in line]
                    if prefixes == routed:
                        return
                time.sleep(0.1)
            self.fail(f"BGP did not converge to {routed}")

        gate.update(True, 100)
        gate.update(True, 101)
        self.assertIsNone(speaker.child)
        expect_routes([])
        gate.update(True, 102)
        expect_routes([edge.vip + "/32"])
        gate.update(False, 103)
        expect_routes([edge.vip + "/32"])
        gate.update(False, 104)
        expect_routes([])
        self.assertIsNone(speaker.child)


if __name__ == "__main__":
    unittest.main()
