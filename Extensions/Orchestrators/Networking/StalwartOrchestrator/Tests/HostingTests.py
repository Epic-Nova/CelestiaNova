"""Run against the combined Linux Celestia package. No production resources."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import time


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


parser = argparse.ArgumentParser()
parser.add_argument("package", type=Path)
parser.add_argument("--docker-dns", action="store_true", help="Exercise Docker and dig on loopback")
parser.add_argument("--service-gateway", action="store_true", help="Requires a read-only package and read-only ancestors")
args = parser.parse_args()
package = args.package.resolve()
binary = package / "bin/CelestiaNova"
with tempfile.TemporaryDirectory(prefix="celestia-hosting-") as tmp:
    root = Path(tmp).resolve()
    pki, vault, dns, runtime = [root / name for name in ("pki", "credentials", "dns", "runtime")]
    for directory in (pki, vault, dns, runtime):
        directory.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("KEYFORGE_", "GATEWAY_", "CELESTIA_", "WIREGUARD_", "STALWART_"))}
    env.update(CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_RUNTIME_ROOT=str(runtime),
               CREDENTIALS_DIRECTORY=str(vault), KEYFORGE_PKI_ROOT=str(pki), CELESTIA_COREDNS_RUNTIME_ROOT=str(dns),
               WIREGUARD_ADDRESS="10.77.51.1/30", WIREGUARD_PEER_ADDRESS="10.77.51.2", WIREGUARD_LISTEN_PORT="51820",
               WIREGUARD_PRIVATE_KEY="keyforge://wireguard/test", STALWART_MAIL_ADDRESS="127.0.0.1",
               WIREGUARD_PEER_PUBLIC_KEY=base64.b64encode(secrets.token_bytes(32)).decode())
    if args.docker_dns and "CELESTIA_DIG_BINARY" in os.environ:
        env["CELESTIA_DIG_BINARY"] = os.environ["CELESTIA_DIG_BINARY"]
    credentials = {
        "pki-ca-password": secrets.token_hex(32),
        "wireguard-test": base64.b64encode(secrets.token_bytes(32)).decode(),
        "stalwart-bootstrap-first": secrets.token_hex(24),
        "postgresql-mail-west-admin": secrets.token_hex(32),
        "postgresql-mail-west-application": secrets.token_hex(32),
        "stalwart-coordinator-west": secrets.token_hex(32),
        "stalwart-registry-team": '{"@type":"PostgreSql","host":"db.example.test","database":"test"}',
    }
    for name, value in credentials.items():
        path = vault / ("keyforge_" + name)
        path.write_text(value + "\n")
        path.chmod(0o600)

    def cli(flag, *values, fail=False, **settings):
        extension = flag.split("-")[0]
        if extension != "keyforge":
            extension += "orchestrator"
        result = subprocess.run([binary, "--run-once", "--load-extension", extension, "--status-file",
                                 root / "status/status.json", "--" + flag, *map(str, values)], cwd=package,
                                capture_output=True, text=True, timeout=60, env={**env, **settings})
        assert all(value not in result.stdout + result.stderr for value in credentials.values())
        assert "PRIVATE KEY" not in result.stdout + result.stderr
        outputs = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert len(outputs) == 1, (flag, result.returncode, result.stderr[-250:])
        assert result.returncode == int(fail), (flag, outputs[0])
        if fail:
            assert outputs[0]["status"] == "failed"
        return outputs[0]

    # Status publication must preserve pre-existing private parent modes.
    (root / "status").mkdir(mode=0o700, exist_ok=True)
    # Issue, reuse, revoke and rotate. Check with an independent TLS consumer.
    cli("keyforge-ca", "init", fail=True, CREDENTIALS_DIRECTORY=str(root))
    ca = cli("keyforge-ca", "init")["certificate"]
    cli("keyforge-ca", "init", fail=True)
    assert cli("keyforge-ca", "certificate")["certificate"] == ca
    assert (root / "status").stat().st_mode & 0o777 == 0o700
    cli("keyforge-internal", "../escape", fail=True)
    host = "mlsrv1.epicnova.net"
    first = cli("keyforge-internal", host)["id"]
    assert cli("keyforge-internal", host)["id"] == first
    exported = cli("keyforge-export", "internal/" + host)
    assert exported["publicKey"].startswith("-----BEGIN PUBLIC KEY-----")
    assert "ENCRYPTED PRIVATE KEY" in (pki / "authority/ca.key").read_text()
    assert (pki / first / "privkey.pem").stat().st_mode & 0o777 == 0o600
    check = ["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", host,
             "-CAfile", pki / "authority/ca.pem", "-crl_check", "-CRLfile", pki / "authority/crl.pem", pki / first / "fullchain.pem"]
    subprocess.run(check, check=True, capture_output=True)
    # A machine that trusts both issuers must still keep the two scopes separate.
    cli("keyforge-import", host, fail=True, KEYFORGE_IMPORT_DIRECTORY=str(pki / first),
        SSL_CERT_FILE=str(pki / "authority/ca.pem"))
    cli("keyforge-revoke", first)
    assert "revoked" in subprocess.run(check, text=True, capture_output=True).stderr
    cli("keyforge-internal", host, fail=True)
    cli("keyforge-export", "internal/" + host, fail=True)
    assert cli("keyforge-renew", "internal/" + host)["id"] != first

    # Private material must not be used as a fallback for public issuance.
    original = set(pki.iterdir())
    cli("keyforge-public", host, fail=True)
    cli("keyforge-import", host, fail=True, KEYFORGE_IMPORT_DIRECTORY=str(pki / first))
    assert set(pki.iterdir()) == original
    issuer = root / "issuer"
    issuer.write_text('#!/bin/sh\nset -eu\numask 077\n'
                      'openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes '
                      '-keyout "$2/privkey.pem" -subj "/CN=$1" -addext "subjectAltName=DNS:$1" -out "$2/test.csr"\n'
                      'openssl x509 -req -in "$2/test.csr" -copy_extensions copy -CA "$TEST_ROOT/ca.pem" '
                      '-CAkey "$TEST_ROOT/key.pem" -days 30 -out "$2/fullchain.pem"\n')
    issuer.chmod(0o700)
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-days", "90", "-subj", "/CN=External test CA", "-keyout", root / "key.pem", "-out", root / "ca.pem"],
                   check=True, capture_output=True)
    provider = dict(KEYFORGE_PUBLIC_ISSUER=str(issuer), TEST_ROOT=str(root), SSL_CERT_FILE=str(root / "ca.pem"))
    external = cli("keyforge-public", host, **provider)["id"]
    cli("keyforge-import", "wrong.example.test", fail=True, KEYFORGE_IMPORT_DIRECTORY=str(pki / external), **provider)
    cli("keyforge-import", host, KEYFORGE_IMPORT_DIRECTORY=str(pki / external), **provider)
    assert cli("keyforge-export", "public/" + host)["certificate"] != exported["certificate"]

    # Real gateway process with automatic internal issuance and hostname verification.
    token = root / "token"
    token.write_text(secrets.token_urlsafe(32))
    token.chmod(0o600)
    listener = port()
    gateway = dict(env, GATEWAY_TLS_SCOPE="internal", GATEWAY_DEFAULT_HOST="gateway.example.test",
                   GATEWAY_BIND_ADDRESS="127.0.0.1", GATEWAY_PORT=str(listener), GATEWAY_STATE_DIRECTORY=str(root / "gateway"),
                   INFRA_AUTHORITY_TOKEN_FILE=str(token), GATEWAY_AUTHORITY_URL="https://127.0.0.1:1")
    if not args.service_gateway:
        subprocess.run([binary, "--run-once", "--load-extension", "novagatewayservice", "--status-file", root / "status/gw.json"],
                       env=gateway, cwd=package, capture_output=True, check=True, timeout=15)
        private_gateway = cli("keyforge-export", "internal/gateway.example.test")
        assert private_gateway["publicKey"]
        subprocess.run([binary, "--run-once", "--load-extension", "novagatewayservice", "--status-file", root / "status/public.json"],
                       env={**gateway, **provider, "GATEWAY_TLS_SCOPE": "public"}, cwd=package,
                       capture_output=True, check=True, timeout=15)
        assert cli("keyforge-export", "public/gateway.example.test")["id"] != private_gateway["id"]
    else:
        with subprocess.Popen([binary, "--service-mode", "--load-extension", "novagatewayservice",
                               "--status-file", root / "status/gateway.json", "--stop-file", root / "stop"],
                              cwd=package, env=gateway, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as proc:
            try:
                context = ssl.create_default_context(cadata=ca)
                for _ in range(80):
                    if proc.poll() is not None:
                        raise AssertionError(proc.stderr.read()[-300:])
                    try:
                        sock = socket.create_connection(("127.0.0.1", listener), timeout=3)
                    except ConnectionRefusedError:
                        time.sleep(.1)
                        continue
                    with context.wrap_socket(sock, server_hostname="gateway.example.test") as https:
                        https.sendall(b"GET /gateway/v1/status HTTP/1.1\r\nHost: gateway.example.test\r\nConnection: close\r\n\r\n")
                        assert b" 200 " in https.recv(256)
                    break
                else:
                    raise AssertionError("Gateway did not start")
            finally:
                (root / "stop").touch()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()

    # Profiles share an inventory and have distinct identities. Only the proxy sees private HTTPS keys.
    cli("stalwart-plan", "first", fail=True, WIREGUARD_ADDRESS="0.0.0.0/0")
    cli("stalwart-plan", "first", fail=True, STALWART_MAIL_ADDRESS="127.0.0.1:80")
    cli("stalwart-plan", "../outside", fail=True)
    local = cli("stalwart-plan", "first")
    assert local["hostname"] == host and not local["endpoints"]["public"]
    assert local["endpoints"]["internal"][0]["requiresVpn"]
    assert local["endpoints"]["internal"][0]["ports"] == [80, 443]
    public = cli("stalwart-plan", "first", STALWART_MAIL_ADDRESS="192.0.2.25")["endpoints"]["public"]
    assert {port for item in public for port in item["ports"]}.isdisjoint({80, 443, 8080, 8443})
    cli("stalwart-plan", "first", fail=True, STALWART_REGISTRY="unknown")
    cli("stalwart-plan", "first", fail=True, STALWART_REGISTRY="managed", STALWART_INVENTORY=str(root))
    cli("postgresql-prepare", "../escape", fail=True)
    assert cli("stalwart-list")["nodes"] == {}
    for _ in range(2):
        assert cli("stalwart-prepare", "first", STALWART_MAIL_TLS="public", **provider)["hostname"] == host
    cli("stalwart-prepare", "first", fail=True, WIREGUARD_LISTEN_PORT="1212")
    cli("stalwart-prepare", "first", fail=True, STALWART_CLUSTER="team")
    # Each device gets one distinct /32 in WireGuard and the private portal.
    keys = [base64.b64encode(secrets.token_bytes(32)).decode() for _ in range(12)]
    devices = ",".join(f"10.77.3.{i}:{key}" for i, key in enumerate(keys, 3))
    settings = dict(WIREGUARD_ADDRESS="10.77.3.1/27", WIREGUARD_PEER_ADDRESS="10.77.3.2")
    for bad in ("10.77.3.1", "10.77.3.2", "10.77.3.31", "10.77.3.0", "10.77.3.32", "10.77.3.3/32", "10.77.3.03"):
        cli("stalwart-plan", "third", fail=True, WIREGUARD_ADDITIONAL_PEERS=f"{bad}:{keys[0]}", **settings)
    for bad in ("x", devices + ",", "10.77.3.3:bad", "10.77.3.3:" + env["WIREGUARD_PEER_PUBLIC_KEY"],
                f"10.77.3.3:{keys[0]},10.77.3.3:{keys[1]}", f"10.77.3.3:{keys[0]},10.77.3.4:{keys[0]}"):
        cli("stalwart-plan", "third", fail=True, WIREGUARD_ADDITIONAL_PEERS=bad, **settings)
    for profile, number in (("second", 2), ("third", 3)):
        plan = cli("stalwart-prepare", profile, STALWART_CLUSTER="team", STALWART_ROLE="worker",
                   STALWART_PUSH_SHARD=str(number), WIREGUARD_LISTEN_PORT=str(51820 + number),
                   WIREGUARD_ADDRESS=f"10.77.{number}.1/27", WIREGUARD_PEER_ADDRESS=f"10.77.{number}.2",
                   WIREGUARD_ADDITIONAL_PEERS=devices if number == 3 else "")
        assert plan["hostname"] == f"mlsrv{number}.epicnova.net"
        assert plan["cluster"] == "team"
    wg = (runtime / "wireguard/mail-third/wg0.conf").read_text()
    proxy = (runtime / "stalwart/third/nginx.conf").read_text()
    assert wg.count("[Peer]") == len(keys) + 1 and proxy.count("    allow ") == len(keys) + 1
    assert "deny all;" in proxy
    for i, key in enumerate(keys, 3):
        assert f"PublicKey = {key}\nAllowedIPs = 10.77.3.{i}/32\n" in wg
        assert f"allow 10.77.3.{i};" in proxy.split("deny all;")[0]
    # Repeat preparation of a config over 1 KiB and refuse unnoticed peer changes.
    for peers, fail in ((devices, False), ("", True)):
        cli("stalwart-prepare", "third", STALWART_CLUSTER="team", STALWART_ROLE="worker",
            STALWART_PUSH_SHARD="3", WIREGUARD_LISTEN_PORT="51823",
            WIREGUARD_ADDITIONAL_PEERS=peers, fail=fail, **settings)
    assert (runtime / "wireguard/mail-third/wg0.conf").read_text() == wg
    assert len(cli("stalwart-list")["nodes"]) == 3
    # Prepare a managed group without Docker. Later profiles join automatically.
    managed = cli("stalwart-prepare", "fourth", STALWART_REGISTRY="managed", STALWART_CLUSTER="west")
    assert managed["registry"] == "managed" and managed["cluster"] == "west"
    assert cli("stalwart-plan", "fifth")["cluster"] == "west"
    assert cli("stalwart-plan", "first")["registry"] == "standalone"
    assert cli("stalwart-plan", "second")["registry"] == "external"
    cli("stalwart-prepare", "first", fail=True, STALWART_REGISTRY="managed")
    cli("stalwart-prepare", "fourth", fail=True, STALWART_REGISTRY="external")
    pg = runtime / "postgresql/mail-west"
    assert (pg / "credentials").stat().st_mode & 0o777 == 0o600
    db = json.loads((pg / "compose.json").read_text())
    assert db["networks"]["private"]["internal"] and not db["services"]["database"].get("ports")
    for folder in (pg, runtime / "stalwart/fourth", runtime / "stalwart-registry/west"):
        assert all(value not in (folder / "compose.json").read_text() for value in credentials.values())
    directory = runtime / "stalwart/first"
    manifest = directory / "compose.json"
    assert all(value not in manifest.read_text() for value in credentials.values())
    assert (directory / "credential").stat().st_mode & 0o777 == 0o600
    services = json.loads(manifest.read_text())["services"]
    assert all("ports" not in services[k] and services[k]["network_mode"] == "service:wireguard" for k in ("panel", "mail"))
    assert {p.rsplit(":", 1)[1] for p in services["wireguard"]["ports"]} == {
        "51820/udp", "25/tcp", "465/tcp", "587/tcp", "143/tcp", "993/tcp", "110/tcp", "995/tcp", "4190/tcp"}
    assert "listen 10.77.51.1:8443 ssl" in (directory / "nginx.conf").read_text()
    assert "port_in_redirect off;" in (directory / "nginx.conf").read_text()
    assert "deny all;" in (directory / "nginx.conf").read_text()
    mounts = lambda role: set(v.split(":")[0] for v in services[role]["volumes"])
    assert not mounts("panel") & mounts("mail")
    assert not any("authority" in v for v in mounts("panel") | mounts("mail"))
    if args.docker_dns:
        subprocess.run(["docker", "compose", "--env-file", "/dev/null", "-f", manifest, "config", "--quiet"], check=True)
        status = cli("stalwart-status", "first")
        assert status["node"]["hostname"] == host
        assert status["handshake"] == "unavailable" and not status["services"]

    zone_file = root / "dns.json"
    zone_file.write_text(json.dumps({"schema_version": 1, "bindAddress": "127.0.0.1", "listenPort": port(),
                                     "zones": [{"name": "example.test", "records": []}]}))
    assert cli("coredns-apply", zone_file, "--coredns-expect", 0)["revision"] == 1
    assert cli("coredns-show", "active")["specification"] == json.loads(zone_file.read_text())
    assert "example.test.zone" in cli("coredns-export", "active")["zones"]
    if args.docker_dns:
        try:
            cli("coredns-service", "up")
            assert cli("coredns-service", "status")["services"][0]["state"] == "running"
            assert cli("coredns-service", "probe")["status"] == "healthy"
            patch = root / "patch.json"
            patch.write_text(json.dumps([{"op": "add", "path": "/zones/0/records/-",
                                          "value": {"name": "_dmarc", "type": "TXT", "value": "v=DMARC1; p=reject"}}]))
            assert cli("coredns-change", patch, "--coredns-expect", 1)["revision"] == 2
            cli("coredns-change", patch, "--coredns-expect", 1, fail=True)
            time.sleep(3)
            assert cli("coredns-service", "probe")["revision"] == 2
            patch.write_text(json.dumps([{"op": "remove", "path": "/zones/0"}]))
            assert cli("coredns-change", patch, "--coredns-expect", 2)["revision"] == 3
            time.sleep(3)
            assert cli("coredns-service", "probe")["status"] == "empty"
            assert cli("coredns-rollback", 1, "--coredns-expect", 3)["revision"] == 4
            time.sleep(3)
            assert cli("coredns-service", "probe")["revision"] == 4
        finally:
            cli("coredns-service", "down")
    print("Combined package hosting tests passed.")
