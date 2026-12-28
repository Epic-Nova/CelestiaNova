"""Run with <installed Linux package> and an optional libykpiv include directory."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile


def run(*args, **kwargs):
    return subprocess.run(args, timeout=30, check=True, capture_output=True, **kwargs)


with tempfile.TemporaryDirectory(prefix="nova-piv-") as tmp:
    os.umask(0o077)
    root = Path(tmp)
    package = root / "install"
    shutil.copytree(Path(sys.argv[1]).resolve(), package, symlinks=True)
    lib = package / "Binaries/deps/keyforge"
    lib.mkdir(parents=True, exist_ok=True)
    fake = lib / "libykpiv.so.2"
    fake.unlink(missing_ok=True)
    include = ["-I", sys.argv[2]] if len(sys.argv) > 2 else []
    run("c++", "-shared", "-fPIC", "-std=c++17", *include, Path(__file__).with_name("PivFixture.cpp"),
        "-lcrypto", "-o", fake)
    pki = root / "pki"
    pki.mkdir()
    password = secrets.token_hex(32)
    (root / "keyforge_pki-ca-password").write_text(password)
    (root / "keyforge_piv-import-password").write_text(secrets.token_hex(32))
    env = dict(os.environ, CELESTIA_LOG_DIRECTORY=str(root / "logs"), CREDENTIALS_DIRECTORY=tmp,
               KEYFORGE_PKI_ROOT=str(pki), KEYFORGE_PIV_IMPORT_DIRECTORY=tmp)

    def cli(flag, value, fail=False, **settings):
        result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
                                 "--status-file", root / "status.json", "--keyforge-" + flag, value],
                                cwd=package, env={**env, **settings}, timeout=30, text=True, capture_output=True)
        for secret in (password, '"729136"', "ab" * 32, "PRIVATE KEY"):
            assert secret not in result.stdout + result.stderr
        response, = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert result.returncode == int(fail), (flag, response.get("error"))
        return response

    def card(serial, action, slot="9a", source="", fail=False, **extra):
        folder = root / (str(serial) + slot)
        if not folder.exists():
            folder.mkdir()
            run("openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-out", folder / "device.pem")
            (root / f"keyforge_piv-{serial}-pin").write_text("729136")
            (root / f"keyforge_piv-{serial}-management").write_text("ab" * 32)
        request = dict(action=action, serial=serial, slot=slot, role="main" if serial == 1 else "backup",
                       identity=dict(account="test", name="Test User", email="test@example.test",
                                     givenName="Test", surname="User", department="Lab"),
                       confirm=f"{action}/{serial}/{slot}", sourceId=source)
        path = root / "request.json"
        if "spki" in extra:
            request["expectedSpki"] = extra.pop("spki")
        path.write_text(json.dumps(request))
        return cli("piv", path, fail, TEST_CARD=str(folder), TEST_SERIAL=str(extra.pop("device", serial)), **extra)

    (root / "ca.pem").write_text(cli("ca", "init")["certificate"])
    # The update broker and subscriber can share a DNS identity, never an EKU or key.
    client = cli("client", "updates.internal")
    server = cli("internal", "updates.internal")
    assert cli("client", "updates.internal")["id"] == client["id"]
    assert client["id"] != server["id"]
    for entry, purpose, wrong in ((client, "sslclient", "sslserver"), (server, "sslserver", "sslclient")):
        leaf = pki / entry["id"] / "fullchain.pem"
        run("openssl", "verify", "-purpose", purpose, "-CAfile", root / "ca.pem", leaf)
        assert b"prime256v1" in run("openssl", "x509", "-in", leaf, "-noout", "-text").stdout
        assert subprocess.run(["openssl", "verify", "-purpose", wrong, "-CAfile", root / "ca.pem", leaf],
                              capture_output=True).returncode != 0
    assert cli("renew", "client/updates.internal")["id"] != client["id"]
    cli("revoke", client["id"])
    assert client["id"] in cli("ca", "list")["revoked"]
    assert cli("internal", "updates.internal")["id"] == server["id"]
    card(1, "generate", fail=True, device=2)
    assert not (root / "19a/active").exists()
    assert not card(1, "inspect")["certificatePresent"]
    (root / "19a/active").touch()
    fingerprint = card(1, "inspect")["spkiSha256"]
    card(1, "enroll", spki="incorrect", fail=True)
    main = card(1, "enroll", spki=fingerprint)
    card(1, "generate", fail=True)
    card(1, "resume", fail=True)
    card(1, "renew", source=main["id"], fail=True, TEST_BAD_SIGNATURE="1")
    renewed = card(1, "renew", source=main["id"])
    assert renewed["spkiSha256"] == main["spkiSha256"] and renewed["id"] != main["id"]
    backup = card(2, "generate")
    assert backup["spkiSha256"] != main["spkiSha256"]
    card(3, "rotate", source=renewed["id"], fail=True, TEST_INTERRUPT="1")
    assert cli("ca", "list")["piv"]["3/9a"]["status"] == "pending"
    replacement = card(3, "resume")
    card(3, "resume", fail=True)
    assert replacement["sourceId"] == renewed["id"] and replacement["spkiSha256"] != main["spkiSha256"]
    for entry in (main, renewed, backup, replacement):
        path = pki / entry["id"]
        assert not (path / "privkey.pem").exists()
        run("openssl", "req", "-in", path / "request.pem", "-verify", "-noout")
        run("openssl", "verify", "-purpose", "sslclient", "-CAfile", root / "ca.pem", path / "fullchain.pem")
        assert subprocess.run(["openssl", "verify", "-purpose", "sslserver", "-CAfile", root / "ca.pem",
                               path / "fullchain.pem"], capture_output=True).returncode != 0
    cli("revoke", renewed["id"])
    assert main["id"] in cli("ca", "list")["revoked"]
    card(1, "renew", source=renewed["id"], fail=True)
    for slot in ("9c", "9e"):
        card(1, "generate", slot)
    for n in (1, 2, 3):
        card(n, "inspect", "9d")
    run("openssl", "pkcs8", "-topk8", "-in", root / "19d/device.pem", "-out", root / "key.pem",
        "-passout", "file:" + str(root / "keyforge_piv-import-password"))
    shared = card(1, "import", "9d")
    for n in (2, 3):
        shutil.copyfile(root / "19d/device.pem", root / f"{n}9d/device.pem")
        mirror = card(n, "mirror", "9d", shared["id"])
        assert mirror["id"] == shared["id"] and mirror["certificate"] == shared["certificate"]
    cli("revoke", shared["id"])
    inventory = cli("ca", "list")["piv"]
    assert all(inventory[f"{n}/9d"]["status"] == "revoked" for n in (1, 2, 3))
    assert inventory["2/9a"]["status"] == "active"
    assert subprocess.run(["openssl", "verify", "-crl_check", "-CAfile", root / "ca.pem", "-CRLfile",
                           pki / "authority/crl.pem", pki / shared["id"] / "fullchain.pem"],
                          capture_output=True).returncode != 0
    print("PIV fixture: CSR, four slots, independent backup, rotation, resume, import, two mirrors and CRL passed.")
