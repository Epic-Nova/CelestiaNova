"""Loopback-only CLI, CoreDNS, Unbound, site resolver and inventory checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from PluginSmoke import docker, free_port, write


def run(package, root):
    auth, private = root / "auth", root / "private"
    for folder in (auth, private):
        folder.mkdir(mode=0o700)
    env = dict(os.environ, CELESTIA_LOG_DIRECTORY=str(root / "logs"),
               CELESTIA_COREDNS_RUNTIME_ROOT=str(auth), CELESTIA_DNS_PRIVATE_ROOT=str(private))
    examples = Path(__file__).parent.parent / "Content/Examples"

    def cli(*args, fail=False):
        result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension",
                                 "corednsorchestrator", "--status-file", root / "status.json",
                                 "--coredns-" + args[0], *args[1:]], cwd=package, env=env,
                                capture_output=True, timeout=100, text=True)
        receipt, = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert result.returncode == int(fail), (args, receipt)
        return receipt

    def query(ip, host):
        return subprocess.check_output([os.getenv("CELESTIA_DIG_BINARY", "dig"), "-r", "-b", ip,
                                        "@127.0.0.1", "-p", str(front), "+tries=1", "+time=3", "+noall",
                                        "+answer", "+comments", host], timeout=6, text=True)

    ports = set()
    while len(ports) < 3:
        ports.add(free_port())
    front, backend, primary = ports
    cfg = json.loads((examples / "private.json").read_text())
    cfg.update(port=front, unboundPort=backend)
    cfg["authoritative"]["port"] = primary
    cfg["sites"][0].update(address="127.0.0.1", port=primary)
    cfg["mdns"]["interfaceAddress"] = "127.0.0.1"
    for invalid in (dict(bind="0.0.0.0"), dict(clients=["0.0.0.0/0"]), dict(clients=["10.0.0.0/7"]),
                    dict(clients=["10.0.0.1/8"]), dict(unboundPort=front),
                    dict(panels=[{"node": 0, "address": "10.1.1.1"}]),
                    dict(panels=[{"node": 1, "address": "192.0.2.11"}]),
                    dict(commands=cfg["commands"] * 2),
                    dict(commands=[dict(cfg["commands"][0], host_id="cmd-other")]),
                    dict(mdns={"filter": "unsafe"})):
        cli("private", write(root / "config", json.dumps(dict(cfg, **invalid))), fail=True)
    env["CELESTIA_DNS_PRIVATE_ROOT"] = str(auth)
    cli("private", write(root / "config", json.dumps(cfg)), fail=True)
    assert not (auth / "Corefile").exists()
    env["CELESTIA_DNS_PRIVATE_ROOT"] = str(private)
    assert cli("private", write(root / "config", json.dumps(cfg)))["mdns"]
    assert "mdns mdns.home.arpa 1 celestia 127.0.0.1" in (private / "Corefile").read_text()
    # Do not advertise or look for devices on the test host.
    del cfg["mdns"]
    cli("private", write(root / "config", json.dumps(cfg)))
    plan = {"schema_version": 1, "bindAddress": "127.0.0.1", "listenPort": primary,
            "zones": [{"name": "epicnova.net", "records": [
                {"type": "A", "name": "gateway-ingress.api", "value": "192.0.2.42"}]},
                      {"name": "west.home.arpa", "records": [
                          {"type": "A", "name": "app", "value": "192.0.2.33"}]}]}
    env["CELESTIA_COREDNS_RUNTIME_ROOT"] = str(private)
    cli("apply", write(root / "seed", json.dumps(plan)), "--coredns-expect", "0", fail=True)
    env["CELESTIA_COREDNS_RUNTIME_ROOT"] = str(auth)
    cli("apply", write(root / "seed", json.dumps(plan)), "--coredns-expect", "0")
    doc = json.loads((examples / "inventory.json").read_text())
    source = write(root / "service", json.dumps(doc))
    preview = cli("inventory", source)
    assert preview["added"] == 1 and preview["revision"] == 1
    assert "cmd-workstation" not in json.dumps(preview)
    cli("apply", write(root / "new", json.dumps(preview["specification"])), "--coredns-expect", "1")
    assert cli("inventory", source)["added"] == 0
    doc["instances"][0]["host_id"] = "different"
    cli("inventory", write(source, json.dumps(doc)), fail=True)
    try:
        cli("service", "up")
        cli("resolver", "up")
        time.sleep(2)
        status = cli("resolver", "status")
        assert {r["service"] for r in status["services"] if r["state"] == "running"} == {"resolver", "unbound"}, status
        assert "192.0.2.42" in query("127.0.0.1", doc["instances"][0]["hostname"])
        local_name = doc["instances"][0]["hostname"].replace(".workstation.", ".cmd-workstation.")
        assert "10.70.0.4" in query("127.0.0.1", local_name)
        assert "10.70.0.5" in query("127.0.0.1", "mlsrv1.epicnova.net")
        assert "REFUSED" in query("127.0.0.2", local_name)
        assert "REFUSED" in query("127.0.0.2", "mlsrv1.epicnova.net")
        assert "192.0.2.33" in query("127.0.0.1", "app.west.home.arpa")
        assert "REFUSED" in query("127.0.0.2", "app.west.home.arpa")
        assert "127.0.0.1" in query("127.0.0.1", "localhost")
    except Exception:
        for name in ("resolver", "unbound"):
            print(docker("logs", f"celestia-private-dns-{front}-{name}-1", check=False)[-480:])
        raise
    finally:
        try:
            cli("resolver", "down")
        finally:
            cli("service", "down")
    print("Private resolver ACL, isolated Unbound, site A record and primary inventory preview passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="celestia-resolver-") as tmp:
        run(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
