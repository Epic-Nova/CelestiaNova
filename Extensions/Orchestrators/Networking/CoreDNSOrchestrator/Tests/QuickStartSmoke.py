"""Preview QuickStart zones with the installed CLI, without touching live DNS."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

package = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = dict(os.environ, CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_COREDNS_RUNTIME_ROOT=tmp)

    def cli(*args, fail=False):
        result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension",
                                 "corednsorchestrator", "--status-file", root / "status.json", *args],
                                text=True, capture_output=True, timeout=30, cwd=package, env=env)
        reply, = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert result.returncode == int(fail), (args, reply)
        return reply

    def preview(path, **kw):
        return cli("--coredns-import", path, "--coredns-origin", "example.net", **kw)

    if len(sys.argv) > 2:
        reference = preview(Path(sys.argv[2]).resolve())
        assert reference["sourceSerial"] == 2025010101 and "@ A" in reference["normalizedTTL"]
        assert len(reference["specification"]["zones"][0]["records"]) == 21
    zone = root / "example.zone"
    data = """$ORIGIN example.net.
$TTL 3600
@ IN SOA ns.example.net. admin.example.net. 15 3600 600 604800 60
@ IN NS ns.example.net.
ns 60 IN A 192.0.2.1
ns 90 IN A 192.0.2.2
@ IN MX 10 ns.example.net.
_dmarc IN TXT "v=DMARC1; p=none" ; comment
@ IN CAA 0 issue "example.net"
"""
    for bad in ("$INCLUDE secrets", "unrelated.invalid. IN A 192.0.2.1", "ns IN CNAME invalid.",
                '$ORIGIN unrelated.test.', 'mail IN TXT "unterminated', 'mail IN A 192.0.2.1 garbage'):
        zone.write_text(data + bad)
        preview(zone, fail=True)
    zone.write_text(data)
    result = preview(zone)
    assert result["status"] == "preview" and result["normalizedTTL"] == ["ns A"]
    assert not (root / "Corefile").exists()
    spec = result["specification"]
    records = spec["zones"][0]["records"]
    assert [rr["ttl"] for rr in records[:2]] == [60, 60]
    assert records[3]["value"] == "v=DMARC1; p=none"
    plan = root / "spec.json"
    plan.write_text(json.dumps(spec))
    assert cli("--coredns-apply", plan, "--coredns-expect", "0")["revision"] == 1
    print("QuickStart import, scope, TTL normalization, rejected directives and activation passed.")
