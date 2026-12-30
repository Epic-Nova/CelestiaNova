"""Loopback-only Redis cache, response rate limit and replication smoke test.

Requires the prebuilt Celestia CoreDNS image, Redis 7, OpenSSL, dig and
a local Linux Docker daemon with host networking and matching bind-mount UIDs.
No registry pulls or access to existing databases.
"""
import contextlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import time


IMAGE = "celestia/coredns:1.15.0-redis-cache-1.3.2-rrl-ac1135e-pg1-geo2"
REDIS = "redis:7-alpine"
USER = f"{os.geteuid()}:{os.getegid()}"
RUNTIME = ["--pull", "never", "--network", "host", "--user", USER, "--cap-drop", "ALL",
           "--read-only", "--security-opt=no-new-privileges"]


def docker(*args, check=True):
    return subprocess.run(["docker", *args], text=True, capture_output=True,
                          timeout=45, check=check).stdout.strip()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def eventually(check):
    for _ in range(60):
        try:
            if check():
                return
        except ConnectionRefusedError:
            pass
        time.sleep(.15)
    raise AssertionError("Expected service state was not observed")


def write(path, value):
    path.write_text(value)
    path.chmod(0o600)
    return path


def main():
    with contextlib.ExitStack() as cleanup:
        root = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
        zones, backend, staging = [root / name for name in ("zones", "backend", "staging")]
        for directory in (zones, backend, staging):
            directory.mkdir(mode=0o700)
        dns = free_port()
        redis = free_port()
        while redis == dns:
            redis = free_port()
        metrics = free_port()
        while metrics in (dns, redis):
            metrics = free_port()
        passwords = {name: secrets.token_hex(24) for name in ("cache", "writer", "reader", "default")}
        for name, value in passwords.items():
            write(root / name, value + "\n")

        def start(image, args, *command):
            container = docker("run", "-d", *RUNTIME, *args, image, *command)
            cleanup.callback(docker, "rm", "-fv", container, check=False)
            return container

        def query(name, rrtype="A", short=True, tcp=False):
            flags = ["+short"] if short else ["+noall", "+comments"]
            proc = subprocess.run(["dig", "-r", "@127.0.0.1", "-p", str(dns), name,
                                   rrtype, "+tries=1", "+time=1", "+norecurse", "+ignore",
                                   "+tcp" if tcp else "+notcp", *flags],
                                  timeout=4, capture_output=True, text=True)
            return proc.stdout.strip() if not proc.returncode else ""

        def publish(revision):
            extra = "new IN A 192.0.2.99\n" if revision > 1 else ""
            write(zones / f"r{revision}.zone", f"""$ORIGIN cache.test.
$TTL 300
@ IN SOA ns.cache.test. hostmaster.cache.test. {revision} 3600 60 86400 30
@ IN NS ns.cache.test.
www IN A 192.0.2.{revision}
limited IN A 192.0.2.88
{extra}""")
            write(zones / "observed.zone", """$ORIGIN observe.test.
$TTL 300
@ IN SOA ns.observe.test. hostmaster.observe.test. 1 3600 60 86400 30
@ IN NS ns.observe.test.
www IN A 192.0.2.77
""")
            write(zones / "pending", f"""cache.test:{dns} {{
    bind 127.0.0.1
    errors
    reload 2s 0s
    rrl limited.cache.test {{
        window 2
        responses-per-second 1
        nxdomains-per-second 1
        max-table-size 4096
        slip-ratio 1
    }}
    redis_cache {{
        endpoint 127.0.0.1:{redis}
        key_prefix nova-example:cache.test-r{revision}
        username cache
        password {{$CELESTIA_DNS_REDIS_PASSWORD}}
        success 60s
        denial 15s
        tls
        tls_ca /run/secrets/redis-ca.pem
    }}
    file /zones/r{revision}.zone cache.test {{
        reload 0
    }}
}}
observe.test:{dns} {{
    bind 127.0.0.1
    prometheus 127.0.0.1:{metrics}
    rrl {{
        responses-per-second 1
        requests-per-second 1
        slip-ratio 1
        report-only
    }}
    file /zones/observed.zone observe.test
}}
""").replace(zones / "Corefile")

        ca = backend / "ca.pem"
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec",
                        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-days", "1",
                        "-subj", "/CN=Cache fixture", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", backend / "key.pem", "-out", ca], capture_output=True, check=True)
        write(backend / "redis.conf", f"""bind 127.0.0.1
port 0
tls-port {redis}
tls-cert-file /backend/ca.pem
tls-key-file /backend/key.pem
tls-ca-cert-file /backend/ca.pem
tls-auth-clients no
save ""
appendonly no
user default on >{passwords['default']} allkeys allcommands
user cache on >{passwords['cache']} ~nova-example:* +get +ttl +set +expire +ping
user reader on >{passwords['reader']} ~nova:snapshot:example +hmget
user writer on >{passwords['writer']} ~nova:snapshot:example +hmget +hset +watch +multi +exec +unwatch
""")
        db = start(REDIS, ["-v", f"{backend}:/backend:ro", "--entrypoint", "redis-server"], "/backend/redis.conf")
        ctx = ssl.create_default_context(cafile=str(ca))

        def redis_info(command):
            sock = socket.create_connection(("127.0.0.1", redis), timeout=2)
            with ctx.wrap_socket(sock, server_hostname="127.0.0.1") as con:
                con.sendall(f"AUTH {passwords['default']}\r\n{command}\r\n".encode())
                stream = con.makefile("rb")
                assert stream.readline() == b"+OK\r\n"
                line = stream.readline()
                if line.startswith(b"$"):
                    return stream.read(int(line[1:])).decode()
                return line.decode().strip()

        def credentials(user):
            return ["-v", f"{root / user}:/run/secrets/redis-password:ro",
                    "-v", f"{ca}:/run/secrets/redis-ca.pem:ro"]

        def snapshot(action, revision, expected, user):
            mode = "ro" if action == "push" else "rw"
            result = subprocess.run(["docker", "run", "--rm", *RUNTIME, *credentials(user),
                                     "-v", f"{staging}:/run/snapshot:{mode}", IMAGE, "snapshot",
                                     action, f"tls://127.0.0.1:{redis}", user, "example", str(revision)],
                                    capture_output=True, text=True, timeout=45)
            assert all(p not in result.stdout + result.stderr for p in passwords.values())
            assert result.returncode == int(expected is None), (action, result.returncode, result.stderr)
            if expected:
                assert json.loads(result.stdout) == {"status": expected, "revision": 2}

        eventually(lambda: redis_info("PING") == "+PONG")
        publish(1)
        server = start(IMAGE, [*credentials("cache"), "-v", f"{zones}:/zones:ro"], "-conf", "/zones/Corefile")
        eventually(lambda: query("www.cache.test") == "192.0.2.1")
        assert "status: NXDOMAIN" in query("new.cache.test", short=False)
        eventually(lambda: redis_info("DBSIZE") == ":2")
        assert query("www.cache.test") == "192.0.2.1"
        denial = query("new.cache.test", short=False)
        assert "status: NXDOMAIN" in denial and "flags: qr aa" in denial
        hits = int(redis_info("INFO stats").split("keyspace_hits:")[1].splitlines()[0])
        assert hits >= 2
        publish(2)
        eventually(lambda: query("www.cache.test") == "192.0.2.2")
        assert query("new.cache.test") == "192.0.2.99"
        assert query("cache.test", "SOA").split()[2] == "2"
        print("TLS Redis hits, NXDOMAIN and cache invalidation passed.", flush=True)

        # Exercise only two requests per category on the private test socket.
        # With one response per second and slip-ratio 1 the second UDP reply
        # must carry TC. TCP retries still receive a complete authoritative answer.
        for name, status in (("limited.cache.test", "NOERROR"), ("none.limited.cache.test", "NXDOMAIN")):
            first = query(name, short=False)
            assert "status: " + status in first and " tc" not in first
            limited = query(name, short=False)
            assert " tc" in limited and "ANSWER: 0" in limited, limited
            assert "status: " + status in query(name, short=False, tcp=True)
        assert query("limited.cache.test", tcp=True) == "192.0.2.88"
        for _ in range(2):
            assert query("www.observe.test") == "192.0.2.77"
        with contextlib.closing(HTTPConnection("127.0.0.1", metrics, timeout=2)) as client:
            client.request("GET", "/metrics")
            response = client.getresponse()
            assert response.status == 200
            counters = response.read().decode().splitlines()
        for kind, expected in (("requests", 1), ("responses", 3)):
            metric = f"coredns_rrl_{kind}_exceeded_total"
            total = sum(float(line.split()[-1]) for line in counters if line.startswith(metric + "{"))
            assert total == expected, (metric, total)
        print("Positive and NXDOMAIN limits, TCP fallback and report-only metrics passed.", flush=True)

        data = '{"zones":[{"name":"cache.test","records":[]}]}'
        target = write(staging / "zone.json", data)
        snapshot("push", 2, "published", "writer")
        snapshot("push", 2, "unchanged", "writer")
        write(target, '{"zones":[]}')
        snapshot("push", 2, None, "writer")
        snapshot("push", 1, None, "writer")
        snapshot("push", 3, None, "reader")
        snapshot("pull", 0, None, "cache")
        snapshot("pull", 3, None, "reader")
        assert target.read_text() == '{"zones":[]}'
        snapshot("pull", 2, "received", "reader")
        assert target.read_text() == data and target.stat().st_mode & 0o777 == 0o600
        print("TLS snapshot publication, replay, stale revision, ACL and pull passed.", flush=True)
        docker("stop", "--time", "1", db)
        assert query("www.cache.test") == "192.0.2.2"
        assert passwords["cache"] not in docker("inspect", server)
        print("Authoritative fallback during cache outage passed.")


if __name__ == "__main__":
    main()
