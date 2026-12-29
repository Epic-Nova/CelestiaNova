"""Loopback PostgreSQL 15 + TLS, KeyForge seeds, two CoreDNS servers and Redis.
Requires native pg tools, dig, Docker with the plugin image and Redis 7.
Pass --sql-only to test just TLS, logins and replay without Docker or dig.
Uses an ephemeral cluster only. The VPN source IPs are simulated in pg_hba.
"""
import contextlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import socket
import ssl
import sys
import tempfile
import time

from PluginSmoke import eventually, free_port, write


def run(root, package, stack):
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("CELESTIA_", "KEYFORGE_", "PG", "STALWART_", "WIREGUARD_"))}
    runtime, seeds, vault, pki, pg = [root / n for n in ("runtime", "seeds", "vault", "pki", "database")]
    for d in (runtime, seeds, vault, pki, root / "mirai", root / "east"):
        d.mkdir(mode=0o700)
    write(vault / "keyforge_pki-ca-password", secrets.token_hex(32))
    ca = root / "ca.pem"
    env.update(KEYFORGE_PKI_ROOT=str(pki), KEYFORGE_SEED_ROOT=str(seeds), CREDENTIALS_DIRECTORY=str(vault),
               CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_RUNTIME_ROOT=str(runtime),
               CELESTIA_DNS_POSTGRES_CA=str(ca), CELESTIA_LOCAL_TEST_MODE="1",
               CELESTIA_DNS_REDIS_PASSWORD="keyforge://dns/cache")

    def cli(node, flag, *args, fail=False):
        mod = "corednsorchestrator" if node else "keyforge"
        res = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", mod,
                              "--status-file", root / "status", "--" + ("coredns-" if node else "keyforge-") + flag,
                              *map(str, args)], cwd=package, capture_output=True, timeout=60, text=True,
                             env=dict(env, CELESTIA_COREDNS_RUNTIME_ROOT=str(root / node)))
        data, = [json.loads(v) for v in res.stdout.splitlines() if v.startswith("{")]
        assert res.returncode == int(fail), (node, flag, data)
        return data

    def seed(service, fail=False, **settings):
        request = {"service": service, "cluster": "staging", **settings}
        cli("", "seed", write(root / "seed", json.dumps(request)), fail=fail)
        return seeds / (service + "-staging")

    cli("", "ca", "init")
    seed("dbvpn", fail=True, mail=["mlsrv1"], dns=["east"], endpoint="192.0.2.2")
    kf = seed("kfvpn", peers=["mirai", "mlsrv1"], endpoint="192.0.2.3")
    assert "AllowedIPs = 10.76.30.1/32" in (kf / "mirai.wg-keyforge.conf").read_text()
    assert "KEYFORGE_HOST=10.76.30.1" in (kf / "keyforge.env").read_text()
    vpn = seed("dbvpn", mail=["mlsrv1", "mlsrv2"], dns=["mirai", "east"], endpoint="192.0.2.2")
    dns = seed("dnsdb")
    seed("dnsdb")
    mail = seed("mail", host="pg.staging.epicnova.net", redisHost="redis.test")
    keys = [(vpn / f"keyforge_wireguard-wg-db-{name}").read_text()
            for name in ("mail", "dns", "mail-mlsrv1", "mail-mlsrv2", "dns-mirai", "dns-east")]
    assert len(set(keys)) == 6 and all(len(k) == 44 for k in keys)
    for service, idx, peers in (("mail", 10, ["mlsrv1", "mlsrv2"]), ("dns", 20, ["mirai", "east"])):
        host = (vpn / f"wg-db-{service}.conf").read_text()
        for i, peer in enumerate(peers, 2):
            assert f"AllowedIPs = 10.76.{idx}.{i}/32" in host
            assert f"AllowedIPs = 10.76.{idx}.1/32" in (vpn / f"{peer}.wg-db-{service}.conf").read_text()
    for access in ("reader", "writer"):
        f = dns / f"keyforge_postgresql-dns-staging-{access}"
        write(vault / f.name, f.read_text())
    write(vault / "keyforge_dns-cache", secrets.token_hex(32))
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=pg.staging.epicnova.net", "-addext", "subjectAltName=DNS:pg.staging.epicnova.net",
                    "-keyout", root / "server.key", "-out", ca], capture_output=True, check=True)
    ca.chmod(0o600)
    ports = set()
    while len(ports) < 9:
        ports.add(free_port())
    port, p1, p2, r1, r2, health, ready, metrics, dot = ports
    pgctl = ["pg_ctl", "-D", pg, "-w"]
    def pgcommand(*args):
        return subprocess.run(args, check=True, capture_output=True, timeout=40)
    pgcommand("initdb", "-D", pg, "--no-locale", "-U", "postgres", "-A", "trust")
    base_rules = (vpn / "pg_hba.conf").read_text()
    def rules(address):
        write(pg / "pg_hba.conf", "local all postgres trust\n" + base_rules.replace(address, "127.0.0.1/32"))
    rules("10.76.20.2/32")
    pgcommand(*pgctl, "-l", root / "pg.log", "-o",
              f"-k {root} -p {port} -h 127.0.0.1 -c ssl=on -c ssl_cert_file={ca} "
              f"-c ssl_key_file={root}/server.key -c log_min_error_statement=panic", "start")
    stack.callback(lambda: (pg / "postmaster.pid").exists() and pgcommand(*pgctl, "-m", "fast", "stop"))
    def install():
        for folder in (mail, dns):
            pgcommand("psql", "-X", "-U", "postgres", "-d", "postgres", "-h", root, "-p", str(port),
                      "-f", folder / "postgresql.sql")
    install()
    install()

    def login(role, db, sql="select 1", allowed=False):
        password = ((mail / "keyforge_postgresql-mail-staging-application") if role == "mail" else
                    (dns / ("keyforge_postgresql-dns-staging-" + role))).read_text()
        username = "nova_mail_staging" if role == "mail" else "nova_dns_staging_" + role
        result = subprocess.run(["psql", "-X", "-w", "-Atq", "-h", "127.0.0.1", "-p", str(port),
                                 "-U", username, "-d", "nova_" + db + "_staging", "-c", sql],
                                env=dict(env, PGPASSWORD=password, PGSSLMODE="require"), capture_output=True, timeout=10)
        assert (result.returncode == 0) == allowed, (role, db, allowed)
    for ip, allowed in [("10.76.10.2/32", ["mail"]), ("10.76.20.3/32", ["reader"]),
                        ("10.76.20.2/32", ["reader", "writer"])]:
        rules(ip)
        pgcommand(*pgctl, "reload")
        time.sleep(.2)
        for role in ("mail", "reader", "writer"):
            for database in ("dns", "mail"):
                login(role, database, allowed=role in allowed and (role == "mail") == (database == "mail"))
    login("reader", "dns", "UPDATE dns.catalog SET revision=7")
    login("writer", "dns", "DELETE FROM dns.catalog")
    print("Mail/DNS ACLs after replay, replica read-only access and PostgreSQL grants passed.", flush=True)
    if "--sql-only" in sys.argv:
        return

    def bind(node, listen, cache):
        settings = cli(node, "setup", node)["derived"]
        conn = settings["membership"]
        conn.update(address="127.0.0.1", port=port)
        conn["listener"].update(listenPort=listen, redisCache={"port": cache, "namespace": "staging"})
        if node == "mirai":
            conn["listener"]["telemetry"] = dict(healthPort=health, readyPort=ready, metricsPort=metrics)
            conn["listener"]["dnsOverTls"] = dict(hostname="mirai.epicnova.net", port=dot)
        else:
            del conn["listener"]["telemetry"]
        return write(root / (node + ".json"), json.dumps(conn)), conn["listener"]
    config, spec = bind("mirai", p1, r1)
    assert cli("mirai", "service", "bootstrap")["status"] == "available"
    assert cli("mirai", "join", config)["revision"] == 0
    spec["zones"] = [{"name": "epicnova.net", "records": [
        {"name": "mail", "type": "A", "value": "192.0.2.1"},
        {"name": "fresh", "type": "A", "value": "192.0.2.2"}]}]
    plan = write(root / "plan.json", json.dumps(spec))
    def publish(expected, fail=False, node="mirai"):
        return cli(node, "publish", plan, "--coredns-expect", expected, fail=fail)
    assert publish(0)["revision"] == 1
    install()
    publish(0, fail=True)
    cli("mirai", "apply", plan, "--coredns-expect", 1, fail=True)
    assert cli("mirai", "sync", "show")["zones"] == spec["zones"]
    assert cli("east", "join", bind("east", p2, r2)[0])["revision"] == 1
    publish(1, fail=True, node="east")
    for node in ("mirai","east"):
        assert not list((root / node).rglob("*.zone"))
        stack.callback(cli, node, "service", "down")
        cli(node, "service", "up")
        assert "nova_postgres" in (root / node / "Corefile").read_text()
        assert "writer" not in (root / node / "compose.json").read_text()
    def ask(port, name="mail", status=False):
        return subprocess.run(["dig", "-r", "@127.0.0.1", "-p", str(port), name+".epicnova.net", "A",
                               "+norecurse", "+tries=1", "+time=3", "+comments" if status else "+short"],
                              timeout=6, capture_output=True, text=True).stdout.strip()
    for listener in (p1,p2):
        eventually(lambda: ask(listener) == "192.0.2.1")
    anonymous = cli("mirai", "service", "sanitize")
    assert not any(t in json.dumps(anonymous) for t in ("epicnova", "staging", "fresh", "192.0.2.2", "redisCache"))
    assert cli("mirai", "service", "update")["status"] == "current"
    values = cli("mirai", "service", "telemetry")["samples"]
    assert values["healthy"] == values["ready"] == values["scrape_ok"] == 1 and values["requests"] > 0, values
    identity = cli("", "client", "workstation.example.test")["id"]
    context = ssl.create_default_context(cafile=str(pki / "authority/ca.pem"))
    def query_dot():
        # Length-prefixed DNS message for mail.epicnova.net IN A.
        message = bytes.fromhex("1234 0000 0001 0000 0000 0000") + b"\x04mail\x08epicnova\x03net\x00\x00\x01\x00\x01"
        with socket.create_connection(("127.0.0.1", dot), timeout=4) as connection:
            with context.wrap_socket(connection, server_hostname="mirai.epicnova.net") as channel:
                channel.sendall(len(message).to_bytes(2, "big") + message)
                size = int.from_bytes(channel.recv(2), "big")
                return channel.recv(size)
    try:
        assert not query_dot(), "DNS over TLS accepted an unauthenticated client"
    except (ssl.SSLError, ConnectionResetError):
        pass
    context.load_cert_chain(pki / identity / "fullchain.pem", pki / identity / "privkey.pem")
    assert socket.inet_aton("192.0.2.1") in query_dot()
    print("Docker bootstrap, sanitize, PulseCore and KeyForge mutual TLS passed.", flush=True)
    spec["zones"][0]["records"][0]["value"] = "192.0.2.3"
    write(plan, json.dumps(spec))
    assert publish(1)["revision"] == 2
    assert cli("east", "sync", "refresh")["revision"] == 2
    for listener in (p1,p2):
        eventually(lambda: ask(listener) == "192.0.2.3")
    time.sleep(.5)
    pgcommand(*pgctl, "-m", "fast", "stop")
    assert ask(p1) == "192.0.2.3"
    assert "status: SERVFAIL" in ask(p1,"fresh",True)
    print("PostgreSQL CAS, two listeners, reload, Redis hit and fail-closed miss passed.")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="dns-postgres-") as tmp, contextlib.ExitStack() as stack:
        run(Path(tmp), Path(sys.argv[1]).resolve(), stack)
