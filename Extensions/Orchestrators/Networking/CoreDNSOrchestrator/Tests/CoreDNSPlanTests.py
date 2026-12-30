import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


def fixture(port, address):
    return {"schema_version": 1, "bindAddress": "127.0.0.1", "listenPort": port, "zones": [
        {"name": "nova.test", "records": [
            {"name": "api", "type": "A", "value": address, "ttl": 0},
            {"name": "metadata", "type": "TXT", "value": 'quote " and slash \\'},
        ]},
        {"name": "other.test", "records": [{"name": "app", "type": "AAAA", "value": "::1"}]},
    ]}


def run(*arguments, expected=0):
    result = subprocess.run([sys.argv[1], *map(str, arguments)], capture_output=True, text=True, timeout=5)
    assert result.returncode == expected, result.stderr
    return result.stdout.strip()


def query(port, name, expected, kind="A"):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = subprocess.run([sys.argv[3], "@127.0.0.1", "-p", str(port), "+short", "+time=1", "+tries=1", name, kind],
                                capture_output=True, text=True, timeout=2)
        if result.returncode == 0 and result.stdout.strip() == expected:
            return
        time.sleep(0.15)
    raise AssertionError(f"CoreDNS did not publish the expected {kind} answer for {name}")


with tempfile.TemporaryDirectory(prefix="celestia-coredns-") as directory:
    root = Path(directory)
    with socket.socket(type=socket.SOCK_DGRAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    first = root / "first.json"
    second = root / "second.json"
    first.write_text(json.dumps(fixture(port, "192.0.2.10")), encoding="utf-8")
    second.write_text(json.dumps(fixture(port, "192.0.2.20")), encoding="utf-8")
    rendered = json.loads(run("plan", first))
    assert f"nova.test:{port}" in rendered["corefile"]
    assert 'quote \\" and slash \\\\' in rendered["zones"]["nova.test.zone"]
    assert not (root / "Corefile").exists()

    malformed = root / "invalid.json"
    cache = {"namespace": "west", "port": 6380 if port != 6380 else 6381}
    features = dict(fixture(port, "192.0.2.1"), redisCache=cache, rrl={"mode": "observe"})
    malformed.write_text(json.dumps(features))
    corefile = json.loads(run("plan", malformed))["corefile"]
    assert "report-only" in corefile and "key_prefix nova-west:nova.test-r" in corefile
    assert "password {$CELESTIA_DNS_REDIS_PASSWORD}" in corefile
    geo = dict(names=["api"], ttl=10, prefixes={"127.0.0.0/8":"fra"},
               endpoints=[dict(node="fra-a",region="fra",address="192.0.2.1")])
    for change in ({}, {"ttl":0}, {"names":["missing"]}, {"prefixes":{"127.0.0.1/8":"fra"}},
                   {"prefixes":{"127.0.0.0/8":"other"}}, {"prefixes":{"::/129":"fra"}},
                   {"endpoints":[dict(geo["endpoints"][0], node="../bad")]},
                   {"endpoints":[dict(geo["endpoints"][0], address="192.0.2.2")]}):
        candidate = json.loads(json.dumps(features))
        candidate["zones"][0]["geoDNS"] = dict(geo, **change)
        malformed.write_text(json.dumps(candidate))
        if change:
            run("plan", malformed, expected=1)
        else:
            text = json.loads(run("plan", malformed))["corefile"]
            assert text.index("rrl {") < text.index("nova_geo {") < text.index("redis_cache {")
            assert "name api.nova.test." in text and "prefix 127.0.0.0/8 fra" in text
    for extra in ({"rrl": {"mode": "enforce", "slip": 11}}, {"rrl": {"mode": "off"}},
                  {"redisCache": dict(cache, port=port)}, {"redisCache": dict(cache, namespace="../")},
                  {"redisCache": dict(cache, username="bad")}, {"redisCache": dict(cache, host="a\nb")},
                  {"redisCache": dict(cache, success=0)}, {"redisCache": dict(cache, password="plaintext")}):
        malformed.write_text(json.dumps({**features, **extra}))
        run("plan", malformed, expected=1)
    for field in ({"value": "192.0.2.1\n@ IN TXT injected"}, {"name": "@", "type": "CNAME", "value": "elsewhere.test"},
                  {"name": "../../../outside"}):
        bad = fixture(port, "192.0.2.10")
        bad["zones"][0]["records"][0].update(field)
        malformed.write_text(json.dumps(bad), encoding="utf-8")
        run("plan", malformed, expected=1)
    if os.name != "nt":
        external = root / "Corefile"
        external.write_text("# External configuration\n", encoding="utf-8")
        external.chmod(0o600)
        run("apply", root, first, 0, expected=1)
        assert external.read_text(encoding="utf-8") == "# External configuration\n"
        external.unlink()

        assert run("apply", root, first, 0) == "1"
        assert (root / "Corefile").read_text(encoding="utf-8").startswith("# Celestia CoreDNS revision 1\n")
        run("apply", root, second, 0, expected=1)
        moved_listener = fixture(port + 1 if port < 65535 else port - 1, "192.0.2.20")
        malformed.write_text(json.dumps(moved_listener), encoding="utf-8")
        run("apply", root, malformed, 1, expected=1)

        daemon = None
        try:
            if len(sys.argv) == 4:
                daemon = subprocess.Popen([sys.argv[2], "-conf", root / "Corefile"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                query(port, "api.nova.test", "192.0.2.10")
                query(port, "app.other.test", "::1", "AAAA")
            assert run("apply", root, second, 1) == "2"
            if daemon is not None:
                query(port, "api.nova.test", "192.0.2.20")
            assert run("rollback", root, 1, 2) == "3"
            assert " 3 3600 " in (root / "revisions/r3/nova.test.zone").read_text(encoding="utf-8")
            if daemon is not None:
                query(port, "api.nova.test", "192.0.2.10")
        finally:
            if daemon is not None:
                daemon.terminate()
                output, _ = daemon.communicate(timeout=5)
                if daemon.returncode not in (0, -15):
                    raise AssertionError(output.decode(errors="replace"))

    if os.name != "nt":
        def change(operations, expected, code=0):
            patch = root / "ops.json"
            patch.write_text(json.dumps(operations))
            return run("change", root, patch, expected, expected=code)

        assert json.loads(run("show", root, "active"))["revision"] == 3
        assert json.loads(run("show", root, "2"))["specification"] == json.loads(second.read_text())
        mail_zone = {"name": "mail.test", "ttl": 600, "refresh": 7200, "records": [
            {"name": "_dmarc", "type": "TXT", "value": "v=DMARC1; p=reject"},
            {"name": "dk._domainkey", "type": "TXT", "value": "a" * 412},
            {"name": "@", "type": "MX", "value": "10 mlsrv1.mail.test."},
            {"name": "_submission._tcp", "type": "SRV", "value": "0 1 587 mlsrv1.mail.test"},
            {"name": "*", "type": "CNAME", "value": "mlsrv1.mail.test."},
            {"name": "_25._tcp.mlsrv1", "type": "TLSA", "value": "3 1 1 " + "ab"*32},
        ]}
        assert change([{"op": "add", "path": "/zones/-", "value": mail_zone}], 3) == "4"
        text = (root / "revisions/r4/mail.test.zone").read_text()
        assert "4 7200 600" in text and 'a" "a' in text and "IN SRV 0 1 587 mlsrv1.mail.test." in text
        for path, value in [("/zones/2/records/3/value", "0 1 587 evil\n$INCLUDE file"),
                            ("/zones/2/records/0/name", "a.._txt"), ("/zones/2/records/5/value", "3 1 1 f0"),
                            ("/zones/2/records/1/type", "SOA"), ("/listenPort", 53)]:
            change([{"op": "replace", "path": path, "value": value}], 4, 1)
        change([{"op": "remove", "path": "/zones/1"}], 3, 1)
        assert change([{"op": "test", "path": "/zones/2/name", "value": "mail.test"},
                       {"op": "replace", "path": "/zones/2/records/2/value", "value": "0 ."},
                       {"op": "remove", "path": "/zones/2/records/1"},
                       {"op": "remove", "path": "/zones/1"}], 4) == "5"
        assert len(json.loads(run("show", root, "active"))["specification"]["zones"]) == 2
        public = {**fixture(53, "192.0.2.1"), "bindAddress": "0.0.0.0"}
        malformed.write_text(json.dumps(public))
        run("plan", malformed, expected=1)
        malformed.write_text(json.dumps({**public, "exposure": "authoritative"}))
        assert "bind 0.0.0.0" in json.loads(run("plan", malformed))["corefile"]

        assert change([{"op": "remove", "path": "/zones/1"}, {"op": "remove", "path": "/zones/0"}], 5) == "6"
        assert "rcode REFUSED" in (root / "Corefile").read_text()
        assert run("rollback", root, 5, 6) == "7"
