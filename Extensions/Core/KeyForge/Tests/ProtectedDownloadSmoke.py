"""Exercise the local PS512 release boundary using disposable identities.

Add AUTH_API_CHECKOUT --totp after PACKAGE for the separate integration test.
That mode runs the installed cryptography TOTP verifier, a socket-only test
MariaDB and Laravel's Encrypter in isolated PHP processes. The adjacent API
delegates TOTP to a provider. Neither that live provider nor a login UI runs.
"""
import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa, x25519
from cryptography.hazmat.primitives import serialization


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@contextmanager
def mariadb(root):
    base = os.environ.get("MARIADB_BASEDIR", "/usr")
    args = ["--no-defaults", "--basedir=" + base, "--datadir=" + str(root / "db")]
    subprocess.run(["mariadb-install-db", *args, "--auth-root-authentication-method=normal", "--skip-test-db"],
                   timeout=60, capture_output=True, check=True)
    sock = "--socket=" + str(root / "db.sock")
    db = subprocess.Popen(["mariadbd", *args, "--skip-networking", sock, "--pid-file=" + str(root / "db.pid")],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        client = ["mariadb", "--no-defaults", sock, "-uroot", "-BN"]
        for _ in range(100):
            if not subprocess.run(client + ["-e", "SELECT 1"], timeout=5, capture_output=True).returncode:
                break
            time.sleep(.1)
        else:
            raise TimeoutError("Isolated MariaDB did not start")

        def query(sql):
            return subprocess.run(client, input=sql, check=True, capture_output=True, timeout=10).stdout.strip()

        yield query
    finally:
        db.terminate()
        db.wait(timeout=30)


def database_roundtrip(root, vendor, envelope):
    """Test the planned LONGTEXT contract without using a running Auth-API."""
    from AuthKeySmoke import laravel
    app_key = root / "app-key"
    app_key.write_bytes(b"base64:" + base64.b64encode(os.urandom(32)))
    inner = envelope.read_bytes()
    outer = laravel(vendor, app_key, "encrypt", inner)
    assert inner not in outer and b"PrivateKey" not in outer
    with mariadb(root) as query:
        sql = (b"CREATE DATABASE fixture; USE fixture; CREATE TABLE profiles (AttachedData LONGTEXT); "
               b"INSERT INTO profiles VALUES (UNHEX('" + outer.hex().encode() + b"')); SELECT AttachedData FROM profiles;")
        stored = query(sql)
        assert stored == outer
    recovered = laravel(vendor, app_key, "decrypt", stored)
    assert recovered == inner and b"PrivateKey" not in recovered
    envelope.write_bytes(recovered)
    print("MariaDB LONGTEXT round trip through two Laravel processes exposed only the KeyForge envelope.")


def personal_totp(root, vendor, records, action, sign):
    """Test adapter only. Signing follows factor verification and atomic consumption."""
    from AuthKeySmoke import laravel
    from cryptography.hazmat.primitives.twofactor import InvalidToken
    from cryptography.hazmat.primitives.twofactor.totp import TOTP

    app_key = root / "app-key"
    app_key.write_bytes(b"base64:" + base64.b64encode(os.urandom(32)))
    with mariadb(root) as query:
        query(b"CREATE DATABASE fixture; "
              b"CREATE TABLE fixture.profiles (id INT PRIMARY KEY, AttachedData LONGTEXT NOT NULL); "
              b"CREATE TABLE fixture.spent (id INT, tick BIGINT, PRIMARY KEY(id,tick));")
        for idx, (_, _, envelope, _) in enumerate(records):
            inner = envelope.read_bytes()
            outer = laravel(vendor, app_key, "encrypt", inner)
            assert inner not in outer and b"PrivateKey" not in outer
            query(b"INSERT INTO fixture.profiles VALUES (%d,UNHEX('%s'));" % (idx, outer.hex().encode()))
            envelope.unlink()

        # Fixed verification instant for this one challenge batch. Avoid flaky
        # six-digit collisions between test accounts or adjacent time steps.
        period = 30
        at = int(time.time())
        while True:
            factors = [TOTP(os.urandom(32), 6, hashes.SHA1(), period) for _ in records]
            codes = [f.generate(at) for f in factors]
            stale = factors[0].generate(at - period)
            if len(set(codes + [stale])) == len(records) + 1:
                break

        def approve(idx, code):
            account, device, _, _ = records[idx]
            try:
                factors[idx].verify(code, at)
            except InvalidToken:
                return None
            # A fresh connection per verification. Only one issuer may spend
            # this account's time step, even with a different grant ID.
            accepted = query(b"INSERT IGNORE INTO fixture.spent VALUES (%d,%d); SELECT ROW_COUNT();" %
                             (idx, at // period))
            if accepted != b"1":
                return None
            return sign(account=account, device=device, mfa_at=at)

        wrong = b"000001" if codes[0] == b"000000" else b"000000"
        assert approve(0, wrong) is None
        assert approve(0, stale) is None
        assert approve(0, codes[1]) is None and approve(1, codes[0]) is None
        assert query(b"SELECT COUNT(*) FROM fixture.spent;") == b"0"
        assert not (root / "outbox").exists()
        for idx, (_, _, envelope, profile) in enumerate(records):
            ticket = approve(idx, codes[idx])
            assert ticket is not None and approve(idx, codes[idx]) is None
            stored = query(b"SELECT AttachedData FROM fixture.profiles WHERE id=%d;" % idx)
            recovered = laravel(vendor, app_key, "decrypt", stored)
            assert b"PrivateKey" not in recovered and json.loads(recovered)["version"] == 1
            envelope.write_bytes(recovered)
            result = action("download", ticket)
            assert result["downloadName"].endswith(".conf")
            assert (root / "outbox" / result["file"]).read_text() == profile
            action("download", ticket, True)
        assert query(b"SELECT COUNT(*) FROM fixture.spent;") == b"2"
        assert len(list((root / "outbox").glob("*.conf"))) == 2
    print("Two personal TOTPs, Laravel/MariaDB and distinct KeyForge profiles passed. "
          "Wrong, expired and foreign factors, code reuse and signed ticket replay rejected.")


def run(package, root, vendor=None, totp=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KEYFORGE_", "CELESTIA_"))}
    for path in ["credentials", "pki", "inbox"]:
        (root / path).mkdir(mode=0o700)
    env.update(KEYFORGE_PKI_ROOT=str(root / "pki"), KEYFORGE_DOWNLOAD_ROOT=str(root),
               CELESTIA_LOG_DIRECTORY=str(root / "logs"), CREDENTIALS_DIRECTORY=str(root / "credentials"))
    (root / "credentials/keyforge_pki-ca-password").write_text(secrets.token_hex(32))
    (root / "credentials/keyforge_pki-download-mail").write_text(b64(os.urandom(32)))

    def action(flag, value, fail=False):
        if isinstance(value, dict):
            (root / "request").write_text(json.dumps(value))
            value = root / "request"
        proc = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
                               "--status-file", root / "status", "--keyforge-" + flag, value], cwd=package,
                              env=env, text=True, capture_output=True, timeout=30)
        assert "PrivateKey" not in proc.stdout + proc.stderr
        response, = [json.loads(v) for v in proc.stdout.splitlines() if v.startswith("{")]
        assert proc.returncode == int(fail), (flag, response.get("status"), response.get("error"))
        return response

    action("ca", "init")
    issuance = action("internal", "mlsrv1.example.test")["id"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key().public_numbers()
    permissions = {"alice": ["network-admin", "mail-admin"], "bob": ["network-admin", "mail-admin"],
                   "carol": ["mail-admin"], "dan": ["vpn-user"]}
    def wg():
        return base64.b64encode(os.urandom(32)).decode()
    peer = wg()
    def public_key(secret):
        pub = x25519.X25519PrivateKey.from_private_bytes(base64.b64decode(secret)).public_key()
        return base64.b64encode(pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()

    first_key, second_key = wg(), wg()

    def config(address, secret):
        return dict(address=address, clientPublicKey=public_key(secret), enabled=True, endpoint="example.test:51820",
                    peerPublicKey=peer, allowedIPs="10.77.1.1/32")
    profiles = {"alice": {"pc1": config("10.77.1.2/32", first_key)}, "carol": {"pc2": config("10.77.1.3/32", second_key)}}
    policy = dict(issuer="auth.test", jwk=dict(kid="test", alg="PS512", kty="RSA", use="sig",
                  n=b64(pub.n.to_bytes(256, "big")), e="AQAB"), networks={"first": permissions}, resources={
        "mail": dict(kind="wireguard", network="first", roles=["mail-admin"], enabled=True,
                     revision=1, profiles=profiles),
        "panel": dict(kind="server-certificate", network="first", target="internal/mlsrv1.example.test",
                      issuance=issuance, enabled=True, revision=1)})
    policy_file = root / "policy.json"
    policy_file.write_text(json.dumps(policy))
    profile = ("[Interface]\nPrivateKey = " + first_key + "\nAddress = 10.77.1.2/32\n\n[Peer]\nPublicKey = " +
               peer + "\nEndpoint = example.test:51820\nAllowedIPs = 10.77.1.1/32\n")
    for account in profiles:
        (root / "inbox/mail" / account).mkdir(parents=True, mode=0o700)
    src = root / "inbox/mail/alice/pc1.conf"
    prepare = dict(resource="mail", account="alice", device="pc1")
    src.write_text(profile + "PostUp = false\n")
    action("protect", prepare, True)
    for altered_profile in [profile.replace(first_key, second_key), profile.replace("10.77.1.1/32", "10.0.0.0/8"), profile.replace(peer, wg()),
                            profile.replace("example.test", "other.test"), profile.replace("1.2/32", "1.3/32"),
                            profile.replace("[Peer]", "DNS = 10.77.1.1\n[Peer]")]:
        src.write_text(altered_profile)
        action("protect", prepare, True)
    src.write_text(profile)
    name = action("protect", prepare)["envelope"]
    src.unlink()
    envelope = root / "envelopes" / name
    if vendor and not totp:
        database_roundtrip(root, vendor, envelope)
    original = envelope.read_text()
    assert "PrivateKey" not in original

    second = root / "inbox/mail/carol/pc2.conf"
    other_profile = profile.replace(first_key, second_key).replace("1.2/32", "1.3/32")
    second.write_text(other_profile)
    second_name = action("protect", dict(resource="mail", account="carol", device="pc2"))["envelope"]
    second.unlink()

    def request(resource="mail", account="alice", device="pc1", **override):
        now = int(time.time())
        claims = dict(iss="auth.test", aud="keyforge-download", action="download", sub=account,
                      sid="testsession", jti=secrets.token_hex(16), iat=now, mfa_at=now, exp=now+50,
                      network="first", role="mail-admin" if resource == "mail" else permissions[account][0],
                      resource=resource, revision=1, amr="totp")
        if resource == "mail":
            claims["device"] = device
            claims["clientPublicKey"] = public_key(first_key if device == "pc1" else second_key)
        claims.update(override)
        head = dict(alg="PS512", typ="keyforge-download+jwt", kid="test")
        data = ".".join(b64(json.dumps(d).encode()) for d in (head, claims))
        sig = key.sign(data.encode(), padding.PSS(mgf=padding.MGF1(hashes.SHA512()), salt_length=64), hashes.SHA512())
        return dict(account=account, device=device, session="testsession", resource=resource, grant=data+"."+b64(sig))

    if totp:
        return personal_totp(root, vendor, [
            ("alice", "pc1", envelope, profile),
            ("carol", "pc2", root / "envelopes" / second_name, other_profile),
        ], action, request)

    for invalid in [request("panel", "carol"), request("panel", "carol", role="network-admin"),
                    request("panel", amr="password"), request(network="third"), request(revision=2),
                    request(account="bob"), request(clientPublicKey=public_key(second_key)), request(role="network-admin"), dict(request(), device="pc2"),
                    request(account="dan"), request(account="carol", device="pc1"), request(mfa_at=int(time.time())-80), request(sid="different")]:
        action("download", invalid, True)
    grant = request()
    action("download", dict(grant, grant=grant["grant"][:-3]+"xxx"), True)
    permissions["alice"].remove("mail-admin")
    policy_file.write_text(json.dumps(policy))
    action("download", grant, True)
    permissions["alice"].append("mail-admin")
    policy_file.write_text(json.dumps(policy))
    altered = json.loads(original)
    altered["data"][1] = "AAAA"
    envelope.write_text(json.dumps(altered))
    action("download", grant, True)
    envelope.write_text(original)
    action("download", grant, True)  # signed ticket spent even when the ciphertext was invalid
    grant = request()
    result = action("download", grant)
    assert result["downloadName"].endswith(".conf")
    assert (root / "outbox" / result["file"]).read_text() == profile
    action("download", grant, True)
    other = action("download", request(account="carol", device="pc2"))
    assert (root / "outbox" / other["file"]).read_text() == other_profile != profile
    other_grant = request(account="carol", device="pc2")
    profiles["carol"]["pc2"]["enabled"] = False
    policy_file.write_text(json.dumps(policy))
    action("download", other_grant, True)
    for account in ("alice", "bob"):
        issued = action("download", request("panel", account))
        pem = (root / "outbox" / issued["file"]).read_text()
        assert "BEGIN CERTIFICATE" in pem and "PRIVATE KEY" not in pem
    action("revoke", issuance)
    action("download", request("panel"), True)
    print("Signed grants, roles, MFA age, device ownership, tamper rejection, replay, two mail admins with distinct peers, two network admins and revocation passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("auth_api", type=Path, nargs="?")
    parser.add_argument("--totp", action="store_true", help="Run the independent personal TOTP scenario")
    args = parser.parse_args()
    if args.totp and not args.auth_api:
        parser.error("--totp requires an Auth-API checkout with Composer dependencies")
    if not __debug__:
        parser.error("Tests require Python assertions")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        run(args.package.resolve(), Path(tmp), args.auth_api.resolve() / "vendor" if args.auth_api else None, args.totp)
