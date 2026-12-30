"""No production addresses, resolvers or ports are used by these tests."""
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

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


def managed():
    conf = example()
    key = dict(algorithm="ed25519", public_key=base64.b64encode(bytes(range(32))).decode())
    policy = dict(dmarc="none", dkim={"mail1": key}, services=["imaps", "submission"])
    conf["public"].update(api_aliases=["status"], mail_policy={presets.ROOT: policy, "simsalabim.studio": policy})
    conf["internal"]["services"].append(dict(server_id="console", environment="dev", host_id="boot",
                                              deployment="alpha", addresses=["10.0.1.40"]))
    return conf


class Presets(unittest.TestCase):
    def test_service_records(self):
        conf = managed()
        zones = {z["name"]: z for z in presets.generate(conf, "public")["zones"]}
        self.assertNotIn("console", json.dumps(zones))
        self.assertEqual(lookup(zones[presets.API], "status", "CNAME"), [presets.GATEWAY])
        for name in (presets.ROOT, "simsalabim.studio"):
            self.assertEqual(lookup(zones[name], "@", "TXT"), ["v=spf1 mx -all"])
            self.assertEqual(lookup(zones[name], "_dmarc", "TXT"), ["v=DMARC1; p=none"])
            self.assertEqual(len(lookup(zones[name], "@", "MX")), 2)
            self.assertEqual(lookup(zones[name], "_submission._tcp", "SRV")[0], "10 0 587 mlsrv1.epicnova.net")
        self.assertNotIn("v=spf1", json.dumps(zones[presets.SHARED]))
        for bad in ("not-base64", "AQID"):
            conf["public"]["mail_policy"][presets.ROOT]["dkim"]["mail1"]["public_key"] = bad
            with self.assertRaises(ValueError):
                presets.generate(conf, "public")
        conf = managed()
        conf["internal"]["services"][0]["deployment"] = "api"
        with self.assertRaises(ValueError):
            presets.generate(conf, "internal")

    def test_external_verification(self):
        conf = managed()
        bundle = presets.external(conf)
        self.assertEqual(len(bundle["registrar"]), 6)
        self.assertEqual(bundle["address_provider"]["25.2.0.192.in-addr.arpa"], "mlsrv1.epicnova.net")
        self.assertNotIn("10.0.", json.dumps(bundle))
        servers = dict(port=15353, resolver="127.0.0.1", parents={k: "127.0.0.1" for k in bundle["registrar"]})
        def fake(cmd, **kwargs):
            name, kind = cmd[-2].removesuffix("."), cmd[-1]
            reply = ";; status: NOERROR,\n"
            if kind == "NS":
                reply += ";; AUTHORITY SECTION:\n"
                for host in bundle["registrar"][name]["NS"]:
                    reply += f"{name}. 30 IN NS {host}.\n"
                reply += ";; ADDITIONAL SECTION:\nmirai.epicnova.net. 30 IN A 192.0.2.10\n"
                reply += "mirai.epicnova.net. 30 IN AAAA 2001:db8::1\nns2.epicnova.net. 30 IN A 198.51.100.11\n"
            elif kind == "PTR":
                reply += f"{name}. 30 IN PTR {bundle['address_provider'][name]}.\n"
            else:
                reply += f"{name}. 30 IN A {conf['public']['mail'][name.split('.')[0]][0]}\n"
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=reply)
        with patch.object(presets.subprocess, "run", side_effect=fake):
            self.assertEqual(presets.verify(conf, servers), {"delegations": 6, "ptr": 2})
            bundle["address_provider"]["25.2.0.192.in-addr.arpa"] = "wrong.epicnova.net"
            with self.assertRaises(ValueError):
                presets.verify(conf, servers)
            servers["parents"][presets.ROOT] = "192.0.2.3"
            with self.assertRaises(ValueError):
                presets.verify(conf, servers)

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


def delegation_fixture(coredns, dig):
    """Local TLD referrals at .1 and separate forward/reverse zones at .2."""
    config = managed()
    bundle = presets.external(config)
    records = {name: [] for name in ("net", "studio", "de", "2.0.192.in-addr.arpa", presets.ROOT)}
    for domain, value in bundle["registrar"].items():
        parent = records[domain.split(".")[-1]]
        for ns in value["NS"]:
            parent.append(f"{domain}. IN NS {ns}.")
        for ns, ips in value["glue"].items():
            for ip in ips:
                parent.append(f"{ns}. IN {'AAAA' if ':' in ip else 'A'} {ip}")
    for ptr, hostname in bundle["address_provider"].items():
        records["2.0.192.in-addr.arpa"].append(f"{ptr}. IN PTR {hostname}.")
        ip, = config["public"]["mail"][hostname.split(".")[0]]
        records[presets.ROOT].append(f"{hostname}. IN A {ip}")
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        processes = []
        try:
            for index, names in enumerate([("net", "studio", "de"), ("2.0.192.in-addr.arpa", presets.ROOT)], 1):
                core = root / f"Corefile{index}"
                blocks = []
                for name in names:
                    zone = root / name
                    zone.write_text(f"$ORIGIN {name}.\n$TTL 60\n@ IN SOA ns.{name}. hostmaster.{name}. 5 3600 60 7200 60\n"
                                    f"@ IN NS ns.{name}.\n" + "\n".join(records[name]) + "\n")
                    blocks.append(f"{name}:{port} {{\n bind 127.0.0.{index}\n file {zone} {name}\n}}\n")
                core.write_text("".join(blocks))
                proc = subprocess.Popen([coredns, "-conf", core], cwd=root, stdout=subprocess.DEVNULL)
                processes.append(proc)
                end = time.monotonic() + 6
                while True:
                    with socket.socket() as client:
                        if client.connect_ex((f"127.0.0.{index}", port)) == 0:
                            break
                    assert proc.poll() is None and time.monotonic() < end
                    time.sleep(.1)
            servers = dict(port=port, resolver="127.0.0.2", parents={k: "127.0.0.1" for k in bundle["registrar"]})
            assert presets.verify(config, servers, dig=dig) == {"delegations": 6, "ptr": 2}
            print("PASS CoreDNS loopback parent referrals, glue, PTR and forward checks")
        finally:
            for proc in processes:
                proc.terminate()
                proc.wait(timeout=8)


def integration(host, coredns, dig, celestia=None):
    delegation_fixture(coredns, dig)
    for view in ("public", "internal"):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            config = folder / "test.json"
            config.write_text(json.dumps(managed()))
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
                assert query("status.api.epicnova.net", "CNAME") == {"gateway.api.epicnova.net."}
                assert query("epicnova.net", "TXT") == {'"v=spf1 mx -all"'}
                assert query("_dmarc.epicnova.net", "TXT") == {'"v=DMARC1; p=none"'}
                assert "v=DKIM1; k=ed25519" in next(iter(query("mail1._domainkey.epicnova.net", "TXT")))
                assert "10 0 587 mlsrv1.epicnova.net." in query("_submission._tcp.epicnova.net", "SRV")
                assert query("employee.epicnova.net", "A") == {"203.0.113.21"}
                if view == "public":
                    assert query(presets.SHARED, "A") == query(presets.MIRROR, "A") == {"203.0.113.21"}
                    assert query("web.simsalabim.studio", "A") == {"198.51.100.40"}
                    assert query(presets.ROOT, "MX") == {"10 mlsrv1.epicnova.net.", "20 mlsrv2.epicnova.net."}
                    assert not query("database.network.epicnova.net", "A")
                    assert not query("gtw1.epicnova.net", "A")
                else:
                    assert query("database.network.epicnova.net", "A") == {"10.0.1.2"}
                    assert query("console.dev.boot.alpha.epicnova.net", "A") == {"10.0.1.40"}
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
