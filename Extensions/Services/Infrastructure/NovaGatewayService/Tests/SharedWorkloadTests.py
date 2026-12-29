"""Integration with two native gateways, one TLS verifier and an isolated PostgreSQL writer.

Use the same arguments as WorkloadGatewayHttpTests.py. Add --tls-scram to test the
loopback TLS setup instead of socket failover. PostgreSQL tools must be on PATH.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from threading import Barrier
import time

from WorkloadGatewayHttpTests import envelope, http_fixture, running_gateway, shard


SCHEMA = Path(__file__).resolve().parents[1] / "Content/Workload/install.sql"
QUERY = envelope("workload.config.get", {})


def command(revision, cpu):
    config = {"cpu_millicores": cpu, "memory_bytes": 536870912}
    return envelope("workload.config.set", {"expected_revision": revision, "configuration": config})


def provision_tls(root, run):
    # The leaf has a DNS SAN only. The client must verify it against the configured
    # hostname even though it connects directly to the pinned loopback address.
    run(sys.argv[2], "req", "-newkey", "rsa:2048", "-nodes", "-x509", "-days", "1",
        "-subj", "/CN=Workload test CA", "-addext", "basicConstraints=critical,CA:TRUE",
        "-keyout", "ca.key", "-out", "ca.pem")
    run(sys.argv[2], "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=pg.internal.test",
        "-keyout", "data/server.key", "-out", "server.csr")
    (root / "leaf.ext").write_text("basicConstraints=critical,CA:FALSE\n"
                                   "subjectAltName=DNS:pg.internal.test\nextendedKeyUsage=serverAuth\n")
    run(sys.argv[2], "x509", "-req", "-in", "server.csr", "-days", "1", "-CA", "ca.pem",
        "-CAkey", "ca.key", "-CAcreateserial", "-extfile", "leaf.ext", "-out", "data/server.crt")
    (root / "ca.pem").chmod(0o600)
    (root / "data/server.key").chmod(0o600)
    hba = root / "data/pg_hba.conf"
    hba.write_text("hostssl gwtest gateway_a 127.0.0.1/32 scram-sha-256\n" + hba.read_text())
    with (root / "data/postgresql.conf").open("a") as settings:
        settings.write("ssl = on\nssl_min_protocol_version = 'TLSv1.3'\n"
                       "ssl_max_protocol_version = 'TLSv1.3'\npassword_encryption = 'scram-sha-256'\n")
    password = secrets.token_hex(32)
    (root / "password").write_text(password + "\n")
    (root / "password").chmod(0o600)
    return f"ALTER ROLE gateway_a PASSWORD '{password}';"


@contextmanager
def database(root, tls_port=None):
    # Only the private Unix socket permits local trust. Network clients require TLS and SCRAM.
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
    port = tls_port or 5432
    address = "127.0.0.1" if tls_port else ""
    env.update(PGHOST=str(root), PGUSER="postgres", PGDATABASE="postgres", PGPORT=str(port))

    def run(*args, sql=None):
        subprocess.run(args, input=sql, env=env, cwd=root, text=True, timeout=30,
                       stdout=subprocess.DEVNULL, check=True)

    run("initdb", "-D", "data", "-U", "postgres", "--no-locale", "--no-sync",
        "--auth-local=trust", "--auth-host=reject", "--wal-segsize=1")
    with (root / "data/postgresql.conf").open("a") as settings:
        settings.write(f"\nlisten_addresses = '{address}'\nport = {port}\nunix_socket_directories = '"
                       + str(root).replace("\\", "\\\\").replace("'", "''") + "'\n")

    password_sql = provision_tls(root, run) if tls_port else ""

    def control(action):
        run("pg_ctl", "-D", "data", "-l", "postgres.log", "-w", "-m", "fast", action)

    control("start")
    try:
        run("psql", "-X", "-w", "-v", "ON_ERROR_STOP=1",
            sql="CREATE DATABASE gwtest;\n\\connect gwtest\n" + SCHEMA.read_text() + """
CREATE ROLE gateway_a LOGIN IN ROLE gateway_workload_node;
CREATE ROLE gateway_b LOGIN IN ROLE gateway_workload_node;
INSERT INTO gateway_workload.member(role_id,login,cluster)
VALUES ('gateway_a','gateway_a','lab'), ('gateway_b','gateway_b','lab');
""" + password_sql)
        yield control
    finally:
        if (root / "data/postmaster.pid").exists():
            control("stop")


def free_port():
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def gateway(root, base, user, connection=None):
    config = root / (user + ".json")
    connection = connection or {"socket": str(root), "port": 5432}
    config.write_text(json.dumps({**connection, "user": user, "database": "gwtest"}))
    config.chmod(0o600)
    env = {k: base[k] for k in (
        "PATH", "LD_LIBRARY_PATH", "SSL_CERT_FILE", "INFRA_AUTHORITY_TOKEN_FILE",
        "GATEWAY_AUTHORITY_URL", "GATEWAY_PRIMARY_CATALOG_URL", "GATEWAY_BIND_ADDRESS",
        "GATEWAY_HTTP_MAX_WORKERS", "GATEWAY_HTTP_PENDING_CONNECTIONS",
    ) if k in base}
    port = free_port()
    env.update(GATEWAY_PORT=str(port), GATEWAY_SHARD=shard, GATEWAY_ROLE="shared",
               GATEWAY_STATE_DIRECTORY=str(root / ("state-" + user)),
               GATEWAY_WORKLOAD_CLUSTER="lab", GATEWAY_WORKLOAD_PG_CONFIG=str(config))
    return env, port


def check_probe(port, ready):
    # The normal HTTP service must stay available throughout a database outage.
    deadline = time.monotonic() + 6
    while True:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as client:
            client.request("GET", "/gateway/v1/status")
            response = client.getresponse()
            assert response.status == 200 and json.load(response)["status"] == "ready"
            assert response.getheader("x-nova-gateway-role") == "shared"
            assert response.getheader("x-nova-workload-cluster") == "lab"
            current = response.getheader("x-nova-workload-ready")
            assert current in ("0", "1"), current
            assert time.monotonic() <= deadline, ("workload readiness timeout", ready, current)
            if current == str(int(ready)):
                return
        time.sleep(0.1)


def request(port, body, token="writer", clusters=("lab",)):
    kind = "query" if body["operation"] == "workload.config.get" else "command"
    payload = json.dumps(body).encode()
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=6)) as client:
        client.putrequest("POST", "/gateway/v1/" + kind)
        client.putheader("Content-Type", "application/json")
        client.putheader("Content-Length", str(len(payload)))
        client.putheader("Authorization", f"Bearer jwt.{token}.sig")
        for cluster in clusters:
            client.putheader("X-Nova-Workload-Cluster", cluster)
        client.endheaders(payload)
        response = client.getresponse()
        return response.status, json.load(response)


def read(port, expected):
    status, body = request(port, QUERY, "reader")
    assert status == 200 and body["data"] == expected, (status, body)


def exercise(root, base, verifier, control):
    survivor, b = gateway(root, base, "gateway_b")
    with running_gateway(survivor):
        first, a = gateway(root, base, "gateway_a")
        with running_gateway(first, crash=True):
            for port in (a, b):
                check_probe(port, True)
                read(port, {"revision": 0, "configuration": None})
                for clusters in ((), ("other",), ("lab", "lab")):
                    for body in (QUERY, command(0, 100)):
                        code, reply = request(port, body, clusters=clusters)
                        assert code == 503, (code, reply)
                assert request(port, command(0, 200), "reader")[0] == 403
            barrier = Barrier(2, timeout=5)

            def write(port):
                barrier.wait()
                return request(port, command(0, 500 if port == a else 750))

            with ThreadPoolExecutor(max_workers=2) as workers:
                results = dict(workers.map(write, (a, b)))
            assert set(results) == {200, 409}, results
            assert results[409]["error"]["code"] == "revision_conflict"
            assert results[409]["error"]["details"]["current_revision"] == 1
            winner = results[200]["data"]
            assert winner["revision"] == 1 and winner["configuration"]["cpu_millicores"] in (500, 750)
            read(a, winner)
            read(b, winner)
            # Make the final write on the node that will be killed before the next request.
            code, reply = request(a, command(1, 1000))
            expected = {"revision": 2, "configuration": command(1, 1000)["input"]["configuration"]}
            assert code == 200 and reply["data"] == expected, (code, reply)
        read(b, expected)
        assert request(b, command(1, 1100))[0] == 409
        verifier.revoked.set()
        try:
            assert request(b, command(2, 1200))[0] == 403
        finally:
            verifier.revoked.clear()
        code, reply = request(b, command(2, 1300))
        assert code == 200 and reply["data"]["revision"] == 3, (code, reply)
        committed = reply["data"]
        # The same process must neither write locally nor serve stale state on loss of its DB.
        control("stop")
        check_probe(b, False)
        for body in (QUERY, command(3, 1500)):
            code, reply = request(b, body)
            assert code == 503 and reply["error"]["code"] == "state_unavailable", (code, reply)
        control("start")
        check_probe(b, True)
        read(b, committed)
        with running_gateway(first):
            check_probe(a, True)
            read(a, committed)
    assert not list(root.glob("state-*/*")), "Shared gateways wrote local workload state"


def exercise_tls(root, base, pg_port):
    secret = root / "password"
    connection = {"host": "pg.internal.test", "address": "127.0.0.1", "port": pg_port,
                  "ca": str(root / "ca.pem"), "password_file": str(secret)}
    valid, port = gateway(root, base, "gateway_a", connection)
    with running_gateway(valid):
        check_probe(port, True)
        status, reply = request(port, command(0, 1000))
        assert status == 200 and reply["data"]["revision"] == 1, (status, reply)
        committed = reply["data"]
        read(port, committed)

    wrong = root / "wrong-password"
    wrong.write_text(secrets.token_hex(32) + "\n")
    wrong.chmod(0o600)
    for change in ({"host": "wrong.internal.test"}, {"password_file": str(wrong)}):
        env, port = gateway(root, base, "gateway_a", {**connection, **change})
        with running_gateway(env):
            # Allow the initial background probe to finish before checking rejection.
            time.sleep(2)
            check_probe(port, False)
            for body in (QUERY, command(1, 2000)):
                code, reply = request(port, body)
                assert code == 503 and reply["error"]["code"] == "state_unavailable", (code, reply)

    valid, port = gateway(root, base, "gateway_a", connection)
    for protected in (secret, Path(valid["GATEWAY_WORKLOAD_PG_CONFIG"])):
        protected.chmod(0o644)
        try:
            result = subprocess.run([sys.argv[1], sys.argv[3]], input="", capture_output=True,
                                    text=True, timeout=8, env=valid)
            assert result.returncode == 1 and not result.stdout
            assert secret.read_text().strip() not in result.stderr
        finally:
            protected.chmod(0o600)
    with running_gateway(valid):
        check_probe(port, True)
        read(port, committed)
    assert not list(root.glob("state-*/*"))


if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[4:] not in ([], ["--tls-scram"]) or not __debug__:
        sys.exit("Run python3 -B SharedWorkloadTests.py GATEWAY_TEST_HOST OPENSSL DESCRIPTOR [--tls-scram]")
    with tempfile.TemporaryDirectory(prefix="gw-pg-") as directory:
        root = Path(directory).resolve()
        tls_port = free_port() if sys.argv[4:] else None
        with database(root, tls_port) as control, http_fixture(root) as (verifier, _, base):
            if tls_port:
                exercise_tls(root, base, tls_port)
                print("PASS TLS 1.3, SCRAM and rejection of wrong hostname, password and file permissions")
            else:
                exercise(root, base, verifier, control)
                print("PASS native shared gateway CAS, owner loss, revocation, DB outage and recovery")
