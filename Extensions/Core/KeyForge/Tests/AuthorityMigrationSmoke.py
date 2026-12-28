"""Generate a fresh offline CA. No credentials or keys from the example repository."""
from pathlib import Path
import json
import os
import secrets
import subprocess
import sys
import tempfile


def main(root, package):
    ca, legacy, vault = [root / n for n in ("ca", "legacy", "credentials")]
    for directory in (ca, legacy, vault, legacy / "private", legacy / "certs"):
        directory.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KEYFORGE_", "CELESTIA_"))}
    env.update(KEYFORGE_PKI_ROOT=str(ca), CREDENTIALS_DIRECTORY=str(vault),
               KEYFORGE_LEGACY_CA_ROOT=str(legacy), CELESTIA_LOG_DIRECTORY=str(root / "logs"))
    (vault / "keyforge_pki-ca-password").write_text(secrets.token_hex(32))
    password = legacy / "import-password"
    password.write_text(secrets.token_hex(32))
    subprocess.run(["openssl", "req", "-newkey", "rsa:3072", "-x509", "-days", "365", "-subj", "/CN=Lab CA",
                    "-keyout", legacy / "private/ca.key.pem", "-out", legacy / "certs/ca.cert.pem",
                    "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                    "-passout", f"file:{password}"], check=True, capture_output=True)
    (legacy / "serial").write_text("1002\n")
    index = legacy / "index.txt"
    index.write_text("invalid\n")

    def cli(value, flag="ca", fail=False):
        result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
                                 "--status-file", root / "status", "--keyforge-" + flag, value], cwd=package,
                                env=env, text=True, capture_output=True, timeout=40)
        data, = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert result.returncode == int(fail), (flag, data.get("status"), data.get("error"))
        return data

    cli("adopt", fail=True)
    assert not (ca / "authority").exists()
    valid = "V\t300101010000Z\t\t1000\tunknown\t/CN=valid\n"
    index.write_text(valid + valid)
    cli("adopt", fail=True)
    index.write_text(valid + "R\t300101010000Z\t250101000000Z,keyCompromise\t1001\tunknown\t/CN=old\n")
    result = cli("adopt")
    assert result["issued"] == 2 and result["revoked"] == 1
    cli("adopt", fail=True)
    assert cli("fingerprint")["sha256"] == result["sha256"]
    assert cli("certificate")["certificate"] == (legacy / "certs/ca.cert.pem").read_text()
    cli("1000".zfill(32), "revoke")
    crl = subprocess.run(["openssl", "crl", "-noout", "-text", "-verify", "-CAfile", legacy / "certs/ca.cert.pem"],
                         text=True, input=cli("crl")["crl"], capture_output=True, check=True)
    assert "Serial Number: 1000" in crl.stdout and "Serial Number: 1001" in crl.stdout
    cli("dns.example.test", "internal")
    cli("reset-" + "0"*64, fail=True)
    assert len(cli("list")["revoked"]) == 2
    assert cli("reset-" + result["sha256"])["requiresInit"]
    archive = ca / "archive" / result["sha256"]
    assert (archive / "authority/index.txt").read_bytes() == index.read_bytes()
    assert len(json.loads((archive / "index.json").read_text())["revoked"]) == 2
    assert cli("list")["issued"] == []
    cli("init")
    assert cli("fingerprint")["sha256"] != result["sha256"]
    print("CA adoption, CRL, issuance, guarded archival and fresh root passed.")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp), Path(sys.argv[1]).resolve())
