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
