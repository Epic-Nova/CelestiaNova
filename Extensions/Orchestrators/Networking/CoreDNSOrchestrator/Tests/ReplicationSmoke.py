"""Two CoreDNS instances and an isolated TLS Redis. No public listeners.

Add --with-auth to include the MariaDB-backed Auth API contract fixture.
"""
import contextlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

from PluginSmoke import REDIS, RUNTIME, docker, free_port, write


def run(package, root, cleanup):
    ports = set()
    while len(ports) < 3:
        ports.add(free_port())
    redis, primary, replica = ports
    auth, runtime, backend = [root / name for name in ("credentials", "runtime", "redis")]
    for directory in (auth, runtime, backend, root / "primary", root / "replica"):
        directory.mkdir(mode=0o700)
    passwords = {name: secrets.token_hex(24) for name in ("cache", "writer", "reader")}
    for name, password in passwords.items():
        write(auth / f"keyforge_dns-{name}", password)
    ca = backend / "ca.pem"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-days", "1",
                    "-subj", "/CN=Cache fixture", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", backend / "key.pem", "-out", ca], capture_output=True, check=True)
    ca.chmod(0o600)
    write(backend / "redis.conf", f"""bind 127.0.0.1
port 0
tls-port {redis}
tls-cert-file /backend/ca.pem
tls-key-file /backend/key.pem
tls-ca-cert-file /backend/ca.pem
tls-auth-clients no
save ""
appendonly no
user default off
user cache on >{passwords['cache']} ~nova-example:* +get +ttl +set +expire +ping
user reader on >{passwords['reader']} ~nova:snapshot:example +hmget
user writer on >{passwords['writer']} ~nova:snapshot:example +hmget +hset +watch +multi +exec +unwatch
""")
    db = docker("run", "-d", *RUNTIME, "-v", f"{backend}:/backend:ro",
                "--entrypoint", "redis-server", REDIS, "/backend/redis.conf")
    cleanup.callback(docker, "rm", "-fv", db, check=False)

    primary_env = {}

    def cli(role, flag, *values, fail=False):
        user = "writer" if role == "primary" else "reader"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CELESTIA_DNS_", "KEYFORGE_"))}
        env.update(CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_RUNTIME_ROOT=str(runtime),
                   CELESTIA_COREDNS_RUNTIME_ROOT=str(root / role), CREDENTIALS_DIRECTORY=str(auth),
                   CELESTIA_DNS_REDIS_PASSWORD="keyforge://dns/cache", CELESTIA_DNS_REDIS_CA=str(ca),
                   CELESTIA_DNS_SYNC_PASSWORD=f"keyforge://dns/{user}")
        if role == "primary":
            env.update(primary_env)
        proc = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", "corednsorchestrator",
                               "--status-file", root / "status.json", "--coredns-" + flag, *map(str, values)],
                              capture_output=True, text=True, timeout=90, cwd=package, env=env)
        assert not any(password in proc.stdout + proc.stderr for password in passwords.values())
        response, = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
        assert proc.returncode == int(fail), (role, flag, response)
        return response

    endpoint = dict(host="127.0.0.1", port=redis, namespace="example")
    listener = dict(schema_version=1, bindAddress="127.0.0.1", listenPort=primary, zones=[],
                    redisCache=dict(**endpoint, username="cache", usePrivateCA=True), rrl={"mode": "observe"})
    plan = dict(listener, zones=[{"name": "example.test", "records": [
        {"name": "mail", "type": "A", "value": "192.0.2.1"}]}])
    spec = write(root / "plan.json", json.dumps(plan))
    cli("primary", "apply", spec, "--coredns-expect", 0)
    for role, config in (("primary", {"username": "writer"}),
                         ("replica", {"username": "reader", "listener": dict(listener, listenPort=replica)})):
        arg = write(root / (role + ".json"), json.dumps(dict(role=role, **endpoint, **config)))
        assert cli(role, "join", arg)["revision"] == 1
        cleanup.callback(cli, role, "service", "down")
        cli(role, "service", "up")
        assert cli(role, "service", "status")["role"] == role
        assert cli(role, "service", "probe")["status"] == "healthy"
        assert not any(value in (root / role / f).read_text() for value in passwords.values()
                       for f in ("Corefile", "compose.json", "cluster.json"))
    cli("replica", "apply", spec, "--coredns-expect", 1, fail=True)
    cli("replica", "rollback", 1, "--coredns-expect", 1, fail=True)
    patch = write(root / "change.json", json.dumps([
        {"op": "replace", "path": "/zones/0/records/0/value", "value": "192.0.2.2"}]))
    cli("replica", "change", patch, "--coredns-expect", 1, fail=True)
    assert cli("primary", "change", patch, "--coredns-expect", 1)["redis"]["revision"] == 2
    assert cli("replica", "sync", "refresh")["revision"] == 2
    assert cli("replica", "sync", "refresh")["revision"] == 2
    before = cli("replica", "show", "active")
    assert before["specification"]["zones"] == cli("primary", "show", "active")["specification"]["zones"]
    assert before["specification"]["listenPort"] == replica
    time.sleep(3)
    for role in ("primary", "replica"):
        assert cli(role, "service", "probe")["revision"] == 2

    docker("stop", "-t", "1", db)
    cli("replica", "sync", "refresh", fail=True)
    assert before == cli("replica", "show", "active")
    for port in (primary, replica):
        ip = subprocess.check_output([os.environ.get("CELESTIA_DIG_BINARY", "dig"), "-r", "@127.0.0.1",
                                      "-p", str(port), "mail.example.test", "+short", "+tries=1", "+time=3"],
                                     timeout=6, text=True)
        assert ip.strip() == "192.0.2.2"
    # A confirmed primary edit during a Redis outage must survive retry.
    patch = write(root / "change.json", json.dumps([
        {"op": "replace", "path": "/zones/0/records/0/value", "value": "192.0.2.3"}]))
    pending = cli("primary", "change", patch, "--coredns-expect", 2, fail=True)
    assert "publication pending" in pending["error"]
    assert cli("primary", "show", "active")["revision"] == 3
    assert cli("replica", "show", "active") == before
    docker("start", db)
    time.sleep(1)
    assert cli("primary", "sync", "retry")["revision"] == 3
    assert cli("replica", "sync", "refresh")["revision"] == 3
    assert cli("replica", "show", "active")["specification"]["zones"][0]["records"][0]["value"] == "192.0.2.3"
    print("Primary, read-only replica, TLS Redis, hot reload, outage fallback and recovery passed.")

    if "--with-auth" in sys.argv[2:]:
        import http.server
        import threading
        from AttachmentSmoke import SERVER, TYPE, adapter, database

        token = secrets.token_urlsafe(32)
        with database(root) as query, http.server.HTTPServer(("127.0.0.1", 0), adapter(query, token)) as httpd:
            origin = f"http://127.0.0.1:{httpd.server_port}"
            binding = write(root / "binding.json", json.dumps(
                {"scope": "test", "serverId": SERVER, "domains": ["example.test"]}))
            write(auth / "keyforge_dns-attachment-session", json.dumps({"origin": origin, "token": token}))
            primary_env.update(CELESTIA_DNS_BINDING=str(binding), CELESTIA_AUTH_API_BASE_URL=origin,
                               CELESTIA_LOCAL_TEST_MODE="1")
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                cli("primary", "sync", "init")
                plan["zones"][0]["records"][0]["value"] = "192.0.2.4"
                publication = cli("primary", "publish", write(spec, json.dumps(plan)), "--coredns-expect", 0)
                assert publication["generation"] == 1 and publication["redis"]["revision"] == 4
                assert json.loads(query("SELECT AttachedData FROM AttachedData WHERE AttachedDataType=?", TYPE))[
                    "zones"] == plan["zones"]
                assert cli("primary", "sync", "refresh")["revision"] == 4
                assert cli("replica", "sync", "refresh")["revision"] == 4
                assert cli("replica", "show", "active")["specification"]["zones"] == plan["zones"]
                time.sleep(3)
                assert cli("replica", "service", "probe")["revision"] == 4
            finally:
                httpd.shutdown()
                thread.join()
        print("Primary, MariaDB attachment, Redis and secondary DNS round trip passed.")

    # Separate loopback-only cache managed by Compose.
    (root / "local").mkdir(mode=0o700)
    port, cache = free_port(), free_port()
    while port == cache:
        cache = free_port()
    local = dict(plan, listenPort=port, redisCache={"namespace": "private", "port": cache})
    cli("local", "apply", write(root / "local.json", json.dumps(local)), "--coredns-expect", 0)
    cleanup.callback(cli, "local", "service", "down")
    cli("local", "service", "up")
    status = cli("local", "service", "status")
    assert {s["service"] for s in status["services"] if s["state"] == "running"} == {"cache", "dns"}, status
    assert cli("local", "service", "probe")["status"] == "healthy"
    del local["redisCache"]
    cli("local", "apply", write(root / "local.json", json.dumps(local)), "--coredns-expect", 1)
    cli("local", "service", "up")
    assert [s["service"] for s in cli("local", "service", "status")["services"]] == ["dns"]
    print("Managed loopback cache startup and removal passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="dns-replication-") as tmp, contextlib.ExitStack() as stack:
        run(Path(sys.argv[1]).resolve(), Path(tmp).resolve(), stack)
