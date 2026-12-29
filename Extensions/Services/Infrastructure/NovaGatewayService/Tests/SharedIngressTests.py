"""One real TLS ingress, two TLS Rust gateways, one TLS verifier and PostgreSQL over TLS/SCRAM.

Run with gateway_test_host, openssl, NovaGatewayService.json, IngressHost and ingress library.
PostgreSQL tools must be on PATH. The test only uses ephemeral loopback ports and private files.
"""
from contextlib import ExitStack, closing
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time

from SharedWorkloadTests import QUERY, command, database, free_port, gateway
from WorkloadGatewayHttpTests import http_fixture, running_gateway, shard

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "NovaLoadBalancerService/Tests"))
from test_ingress import eventually, write


def sql(root, port, statement):
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
    return subprocess.run(["psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1",
                           "-h", str(root), "-p", str(port), "-U", "postgres", "gwtest"],
                          input=statement, env=env, text=True, timeout=8, check=True,
                          stdout=subprocess.PIPE).stdout.strip()


def enroll_second_writer(root, port):
    # The TLS fixture permits one SCRAM login. Admit only its second pre-enrolled peer.
    hba = root / "data/pg_hba.conf"
    hba.write_text("hostssl gwtest gateway_b 127.0.0.1/32 scram-sha-256\n" + hba.read_text())
    secret = secrets.token_hex(32)
    (root / "password-b").write_text(secret + "\n")
    # Capture the PostgreSQL login for each committed revision without changing the gateway.
    sql(root, port, f"ALTER ROLE gateway_b PASSWORD '{secret}';" + """
        SELECT pg_reload_conf();
        SET ROLE gateway_workload_owner;
        CREATE TABLE gateway_workload.test_writes (revision bigint PRIMARY KEY, actor name);
        CREATE FUNCTION gateway_workload.record_actor() RETURNS trigger LANGUAGE plpgsql
            SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            INSERT INTO gateway_workload.test_writes VALUES (NEW.revision, session_user);
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER record_writer AFTER INSERT OR UPDATE ON gateway_workload.record
            FOR EACH ROW EXECUTE FUNCTION gateway_workload.record_actor();
    """)


def serve(root, pg_port, base, stack):
    cert, key = str(root / "pool.crt"), str(root / "pool.key")
    subprocess.run([sys.argv[2], "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-x509", "-days", "1", "-subj", "/CN=gateway.example.test",
                    "-addext", "subjectAltName=DNS:gateway.example.test,IP:127.0.0.1",
                    "-addext", "basicConstraints=critical,CA:FALSE", "-keyout", key, "-out", cert],
                   stdout=subprocess.DEVNULL, check=True, timeout=10)
    client = ssl.create_default_context(cafile=cert)
    ca = root / "pool-ca.pem"
    ca.write_bytes(Path(cert).read_bytes() + Path(base["SSL_CERT_FILE"]).read_bytes())
    gateways, targets = {}, []
    for user, password in (("gateway_a", "password"), ("gateway_b", "password-b")):
        service = gateways[user] = stack.enter_context(ExitStack())
        connection = dict(host="pg.internal.test", address="127.0.0.1", port=pg_port,
                          ca=str(root / "ca.pem"), password_file=str(root / password))
        env, port = gateway(root, base, user, connection)
        env.update(GATEWAY_TLS_CERT_FILE=cert, GATEWAY_TLS_KEY_FILE=key, GATEWAY_DEFAULT_HOST="gateway.example.test",
                   GATEWAY_CATALOG_ENVIRONMENT="production", GATEWAY_CATALOG_DEPLOYMENT="release")
        service.enter_context(running_gateway(env, crash=True))
        targets.append(dict(group="live", id=user, host_id=user, primary=False,
                            origin=f"https://127.0.0.1:{port}"))

    # Both endpoints stay approved. The ingress must notice the loss by itself.
    now = int(time.time())
    snapshot = root / "snapshot.json"
    write(snapshot, dict(schema_version=1, term=1, revision=1, primary="p1", valid_until=now+14,
                         environment="production", deployment="release", instances=[
                             dict(service="novagatewayservice", id=user, host_id=user, state="ready",
                                  health="healthy", observed=now, activated=now-60, weight=100, due=0)
                             for user in gateways]))
    entry = free_port()
    group = dict(name="live", hosts=["gateway.example.test"], default=True, shard=shard, snapshot=str(snapshot),
                 environment="production", deployment="release", workload_cluster="lab")
    cfg = root / "ingress.json"
    write(cfg, dict(listen=f"127.0.0.1:{entry}", hosts=["gateway.example.test"], workers=3, max_connections=48,
                    max_per_target=8, timeout_ms=4000, certificate=cert, key=key, ca=str(ca),
                    verifier=base["GATEWAY_AUTHORITY_URL"], verifier_token_file=base["INFRA_AUTHORITY_TOKEN_FILE"],
                    groups=[group], targets=targets))
    env = {k: base[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in base}
    env["NOVA_INGRESS_CONFIG"] = str(cfg)
    ingress = stack.enter_context(subprocess.Popen(sys.argv[4:6], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    stack.callback(ingress.stdin.close)
    assert ingress.stdout.readline() == b"started\n"

    def request(body, token="writer"):
        path = "/gateway/v1/query" if body == QUERY else "/gateway/v1/command"
        headers = {"Host": "gateway.example.test", "Content-Type": "application/json",
                   "Authorization": f"Bearer jwt.{token}.sig", "X-Nova-Workload-Cluster": "untrusted"}
        with closing(http.client.HTTPSConnection("gateway.example.test", entry, context=client, timeout=6)) as conn:
            conn._create_connection = lambda *a: socket.create_connection(("127.0.0.1", entry), timeout=5)
            conn.request("POST", path, json.dumps(body), headers)
            assert conn.sock.version() == "TLSv1.3"
            reply = conn.getresponse()
            assert not any(key.lower().startswith("x-nova-") for key, _ in reply.getheaders())
            data = reply.read()
            return reply.status, json.loads(data) if data else None

    return request, gateways, ingress


def exercise(root, pg_port, base, verifier, stack):
    enroll_second_writer(root, pg_port)
    request, gateways, ingress = serve(root, pg_port, base, stack)
    eventually(lambda: request(QUERY, "reader")[0] == 200)
    assert request(command(0, 100), "reader")[0] == 403
    code, reply = request(command(0, 500))
    assert code == 200 and reply["data"]["revision"] == 1, (code, reply)
    committed = reply["data"]
    writer = sql(root, pg_port, "SELECT actor FROM gateway_workload.test_writes WHERE revision=1;")
    assert writer in gateways
    survivor, = set(gateways) - {writer}
    gateways[writer].close()  # SIGKILL and wait. No update to the routing snapshot.
    start = time.monotonic()
    # The first client call must succeed, even if the dead peer still has a
    # fresh probe. Only the ingress may recover this idempotent query.
    status, response = request(QUERY, "reader")
    assert status == 200 and response["data"] == committed, (status, response)
    elapsed = time.monotonic() - start
    # Allow one full probe interval after the crash before a non-retriable write.
    time.sleep(1)
    verifier.revoked.set()
    try:
        assert request(command(1, 600))[0] == 403
    finally:
        verifier.revoked.clear()
    code, reply = request(command(1, 750))
    assert code == 200 and reply["data"]["revision"] == 2, (code, reply)
    code, readback = request(QUERY, "reader")
    assert code == 200 and readback["data"] == reply["data"], (code, readback)
    assert request(command(1, 1000))[0] == 409
    assert ingress.poll() is None
    actors = sql(root, pg_port, "SELECT actor FROM gateway_workload.test_writes ORDER BY revision;")
    assert actors.splitlines() == [writer, survivor], actors
    assert not list(root.glob("state-*/*"))
    print(f"PASS TLS ingress, gateway SIGKILL, PostgreSQL SCRAM, revision 1 by {writer}, "
          f"first surviving read after {elapsed*1000:.1f} ms, revision 2 by {survivor}")


if __name__ == "__main__":
    if len(sys.argv) != 6 or not __debug__:
        sys.exit("Run python3 -B SharedIngressTests.py GATEWAY_TEST_HOST OPENSSL DESCRIPTOR INGRESS_HOST LIBRARY")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="gw-ingress-") as directory:
        root = Path(directory).resolve()
        pg_port = free_port()
        with database(root, pg_port), http_fixture(root) as (verifier, _, base), ExitStack() as stack:
            exercise(root, pg_port, base, verifier, stack)
