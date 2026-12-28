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
    # Leading whitespace inherits a *previous* owner. Comment lines
    # never establish or change that owner.
    grouped = r"""$ORIGIN EXAMPLE.NET.
$ttl 1H30m
@ in soa ns.example.net. admin.example.net. (
  4294967295 ; serial
  2H         ; refresh
  15m30s     ; retry
  1w2D       ; expiry
  1M )       ; negative response
   ns ns.example.net.
ns IN 15M A 192.0.2.3
 ; comment with ) and (
   900 IN a 192.0.2.4
   in AAAA 2001:db8::3
mail 0 IN TXT "first;(" "second)" ; final segment
     TXT ( "v=DKIM1; p=" ; comment containing ) and "
           "abc" "def" )
quote TXT "ok \"quoted\" \\ slash"
"""
    zone.write_bytes(grouped.replace("\n", "\r\n").encode("ascii"))
    draft = preview(zone)
    parsed = draft["specification"]["zones"][0]
    assert draft["sourceSerial"] == 4294967295 and draft["normalizedTTL"] == ["mail TXT"]
    assert draft["normalizedTXT"] == ["mail TXT", "mail TXT"]
    assert parsed["ttl"] == 5400 and parsed["minimum"] == 60 and parsed["expire"] == 777600
    assert parsed["refresh"] == 7200 and parsed["retry"] == 930
    assert [(r["name"], r["type"], r["ttl"]) for r in parsed["records"][:3]] == [
        ("ns", "A", 900), ("ns", "A", 900), ("ns", "AAAA", 5400)]
    assert parsed["records"][3]["ttl"] == 0
    assert [r["value"] for r in parsed["records"][3:]] == [
        "first;(second)", "v=DKIM1; p=abcdef", 'ok "quoted" \\ slash']
    plan = root / "draft.json"
    plan.write_text(json.dumps(draft["specification"]))
    output = cli("--coredns-plan", plan)["zones"]["example.net.zone"]
    zone.write_text(output)
    assert preview(zone)["specification"] == draft["specification"]

    for bad in [
        '  IN A 192.0.2.1\n' + data, data + '  $include /private/forbidden',
        data + '$GENERATE 1-3 host$ A 192.0.2.$',
        data + 'x IN TXT ( "a" ( "b" ) )', data + 'x IN TXT ( "a"', data + 'x IN TXT "a")',
        data + 'x TXT "first\nsecond"', data + 'x TXT "' + 'a' * 256 + '"',
        data + 'x TXT ' + ('"'+ 'a' * 255 + '" ') * 17,
        data + 'x IN 1m 10m A 192.0.2.1', data + 'x IN IN A 192.0.2.1',
        data + 'x CH A 192.0.2.1', data + 'x 2147483648 A 192.0.2.1',
        data + 'x 4294967295w A 192.0.2.1', data + 'x 2h30 A 192.0.2.1',
        data + '$TTL 3q', grouped.replace('4294967295', '12h'),
    ]:
        zone.write_text(bad)
        preview(zone, fail=True)
    print("Multiline SOA/TXT, inherited owners, TTL units, portable round trip and invalid input checks passed.")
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
