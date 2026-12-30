"""No production addresses, resolvers or ports are used by these tests."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import domain_presets as presets

TEMPLATE = Path(__file__).with_name("domains.example.json")


def example():
    conf = json.loads(TEMPLATE.read_text())
    conf["lab"] = True
    public = conf["public"]
    public["nameservers"] = {"ns2": ["198.51.100.11"], "mirai": ["192.0.2.10", "2001:db8::1"]}
    for kind in presets.PARTIES:
        for i, name in enumerate(public[kind]):
            public[kind][name] = [f"203.0.113.{20 + i}"]
    public["mail"] = {"mlsrv2": ["192.0.2.26"], "mlsrv1": ["192.0.2.25"]}
    public["children"] = {"web.simsalabim.studio": ["198.51.100.40"]}
    internal = conf["internal"]
    internal["nameservers"] = {"dns": ["10.0.0.53"], "dns2": ["10.0.0.54"]}
    internal["hosts"] = {name: [f"10.0.1.{i+1}"] for i, name in enumerate(internal["hosts"])}
    internal["hosts"].update(gtw2=["fd00::b"], mlsrv2=["10.0.1.25"])
    return conf


def lookup(zone, label, kind):
    return [r["value"] for r in zone["records"] if r["name"] == label and r["type"] == kind]


class Presets(unittest.TestCase):
    def test_public_targets_and_mx(self):
        plan = presets.generate(example(), "public")
        zones = {z["name"]: z for z in plan["zones"]}
        self.assertEqual(len(zones), 9)
        self.assertNotIn("network.epicnova.net", zones)
        self.assertNotIn("10.0.", json.dumps(plan))
        root = zones["epicnova.net"]
        self.assertEqual(lookup(root, "@", "MX"), ["10 mlsrv1.epicnova.net", "20 mlsrv2.epicnova.net"])
        self.assertEqual(lookup(zones["api.epicnova.net"], "auth", "CNAME"), ["gateway.api.epicnova.net"])
        self.assertEqual(lookup(zones[presets.MIRROR], "@", "A"), lookup(zones[presets.SHARED], "@", "A"))
        for parent, label in ((root, "employee"), (root, "api"), (zones["simsalabim.studio"], "web")):
            child = zones[label + "." + parent["name"]]
            names = [child["primaryNameServer"]] + lookup(child, "@", "NS")
            self.assertEqual(names, lookup(parent, label, "NS"))
            for entry in ("mirai", "ns2"):
                for kind in ("A", "AAAA"):
                    self.assertEqual(lookup(child, entry, kind), lookup(parent, entry + "." + label, kind))

    def test_private_zones(self):
        conf = example()
        plan = presets.generate(conf, "internal")
        self.assertEqual((plan["bindAddress"], plan["listenPort"]), ("127.0.0.1", 10554))
        zones = {z["name"]: z for z in plan["zones"]}
        root, network = zones[presets.ROOT], zones[presets.NETWORK]
        self.assertEqual(lookup(root, "network", "NS"), ["dns.network.epicnova.net", "dns2.network.epicnova.net"])
        self.assertEqual(lookup(root, "mlsrv1", "A"), ["10.0.1.5"])
        for name in (*conf["internal"]["hosts"], "dns", "dns2"):
            for kind in ("A", "AAAA"):
                self.assertEqual(lookup(root, name, kind), lookup(network, name, kind))
        self.assertNotIn(presets.SHARED, zones)
        self.assertEqual(lookup(root, "portal", "A"), ["203.0.113.23"])

    def test_public_ignores_private_and_mail_is_opt_in(self):
        conf = example()
        del conf["internal"]
        conf["public"]["mail"] = {}
        root = presets.generate(conf, "public")["zones"][0]
        self.assertEqual(lookup(root, "@", "MX"), [])

    def test_rejects_bad_inventories(self):
        with self.assertRaises(ValueError):
            presets.generate(json.loads(TEMPLATE.read_text()), "public")
        for change in (
                lambda c: c.update(lab=False),
                lambda c: c["public"]["third_party"].update({presets.MIRROR: ["192.0.2.7"]}),
                lambda c: c["public"]["nameservers"].update(ns2=["192.0.2.10"]),
                lambda c: c["public"]["first_party"].update({presets.ROOT: ["10.0.0.1"]}),
                lambda c: c["public"]["children"].update({presets.NETWORK: ["192.0.2.17"]}),
                lambda c: c["public"]["children"].update({"outside.invalid": ["192.0.2.17"]}),
                lambda c: c["internal"]["hosts"].update(database=["192.0.2.8"]),
                lambda c: c["internal"]["hosts"].update(gtw1=["127.0.0.1"])):
            conf = example()
            change(conf)
            with self.assertRaises(ValueError):
                presets.generate(conf, "internal")
        with self.assertRaises(ValueError):
            json.loads('{"version":1,"version":1}', object_pairs_hook=presets.distinct)


def integration(host, coredns, dig, celestia=None):
    for view in ("public", "internal"):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            config = folder / "test.json"
            config.write_text(json.dumps(example()))
            config.chmod(0o600)
            source = Path(__file__).with_name("domain_presets.py")
            spec = json.loads(subprocess.check_output([sys.executable, "-IB", source, config, "--view", view]))
            if celestia:
                executable = Path(celestia).resolve()
                env = dict(os.environ, CELESTIA_LOG_DIRECTORY=str(folder / "logs"),
                           CELESTIA_COREDNS_RUNTIME_ROOT=str(folder))
                def cli(*extra, expected=0):
                    result = subprocess.run(
                        [executable, "--load-extension", "corednsorchestrator", "--run-once",
                         "--status-file", folder / "status.json", "--coredns-preset", config, *extra],
                        text=True, capture_output=True, timeout=30, cwd=executable.parent.parent, env=env)
                    assert result.returncode == expected, result.stderr
                    reply, = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                    return reply
                assert cli("--coredns-view", view) == spec
                assert cli(expected=1)["status"] == "failed"
                config.chmod(0o644)
                assert cli("--coredns-view", view, expected=1)["status"] == "failed"
                print("PASS Celestia CLI", view)
            with socket.socket(type=socket.SOCK_DGRAM) as sock:
                sock.bind(("127.0.0.1", 0))
                spec["listenPort"] = sock.getsockname()[1]
            plan = folder / "plan.json"
            plan.write_text(json.dumps(spec))
            subprocess.run([host, "apply", folder, plan, "0"], check=True, stdout=subprocess.PIPE)
            server = subprocess.Popen([coredns, "-conf", folder / "Corefile"], stdout=subprocess.DEVNULL)
            try:
                def query(name, kind):
                    end = time.monotonic() + 6
                    while time.monotonic() < end and server.poll() is None:
                        answer = subprocess.run([dig, "-r", "@127.0.0.1", "-p", str(spec["listenPort"]),
                                                 "+norecurse", "+short", "+tries=1", "+time=1",
                                                 name + ".", kind], capture_output=True, text=True, timeout=3)
                        if answer.returncode == 0:
                            return set(answer.stdout.splitlines())
                        time.sleep(0.1)
                    raise AssertionError("no response from local server")
                assert query("auth.api.epicnova.net", "CNAME") == {"gateway.api.epicnova.net."}
                assert query("employee.epicnova.net", "A") == {"203.0.113.21"}
                if view == "public":
                    assert query(presets.SHARED, "A") == query(presets.MIRROR, "A") == {"203.0.113.21"}
                    assert query("web.simsalabim.studio", "A") == {"198.51.100.40"}
                    assert query(presets.ROOT, "MX") == {"10 mlsrv1.epicnova.net.", "20 mlsrv2.epicnova.net."}
                    assert not query("database.network.epicnova.net", "A")
                    assert not query("gtw1.epicnova.net", "A")
                else:
                    assert query("database.network.epicnova.net", "A") == {"10.0.1.2"}
                    assert query("gtw2.epicnova.net", "AAAA") == {"fd00::b"}
                    assert query("mlsrv1.epicnova.net", "A") == {"10.0.1.5"}
                print("PASS C++ plan, CoreDNS, loopback", view)
            finally:
                server.terminate()
                server.wait(timeout=8)


if __name__ == "__main__":
    if len(sys.argv) in (4, 5):
        assert __debug__
        integration(*sys.argv[1:])
    else:
        unittest.main()
