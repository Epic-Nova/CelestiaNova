"""Loopback CoreDNS build with the test directory linked in place of /run.
Usage: python3 GeoSmoke.py path/to/CoreDNSPlanTestHost path/to/dig path/to/redis-server [--postgres]
"""
import contextlib
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

base = Path(__file__).resolve().parents[1]
example = base.parents[1] / "CoreOrchestrator/Content/InfrastructureBoot/deploy/network/ingress-ha/gateway-geodns.example.json"


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(proc):
    proc.terminate()
    proc.wait(timeout=5)


def setup_postgres(root, stack, zones, rendered):
    # This isolated cluster holds just the read contract exercised by the DNS
    # replica. PostgresSmoke.py separately exercises the production role seeds.
    pg = root/"db"
    dbport = str(port())
    secret = secrets.token_hex(24)
    ca = root/"postgres-ca.pem"
    key = root/"pg.key"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt",
                    "ec_paramgen_curve:prime256v1", "-days", "1", "-subj", "/CN=dns.example.test",
                    "-addext", "subjectAltName=DNS:dns.example.test", "-keyout", key, "-out", ca],
                   check=True, capture_output=True)
    subprocess.run(["initdb", "-D", pg, "--no-locale", "-U", "postgres", "-A", "trust"],
                   check=True, stdout=subprocess.DEVNULL)
    (pg/"pg_hba.conf").write_text("local all postgres trust\nhostssl nova_dns_geo nova_dns_geo_reader 127.0.0.1/32 scram-sha-256\n")
    pgctl = ["pg_ctl", "-D", pg, "-w"]
    subprocess.run([*pgctl, "-l", root/"pg.log", "-o",
                    f"-k {root} -p {dbport} -h 127.0.0.1 -c ssl=on -c ssl_cert_file={ca} -c ssl_key_file={key}",
                    "start"], check=True)
    stack.callback(subprocess.run, [*pgctl, "-m", "fast", "stop"], check=True)
    sql = rf"""CREATE DATABASE nova_dns_geo;
    CREATE ROLE nova_dns_geo_reader LOGIN PASSWORD '{secret}';
    \connect nova_dns_geo
    CREATE SCHEMA dns;
    CREATE TABLE dns.catalog (singleton boolean PRIMARY KEY,revision bigint, zones jsonb, rendered jsonb);
    INSERT INTO dns.catalog VALUES (true,1,$data${json.dumps(zones)}$data$,$data${json.dumps({"epicnova.net":rendered})}$data$);
    GRANT USAGE ON SCHEMA dns TO nova_dns_geo_reader;
    GRANT SELECT ON dns.catalog TO nova_dns_geo_reader;"""
    subprocess.run(["psql","-X","-v","ON_ERROR_STOP=1","-h",root,"-p",dbport,"-U","postgres","-d","postgres"],
                   input=sql, text=True, check=True, stdout=subprocess.DEVNULL)
    (root/"postgres.json").write_text(json.dumps(dict(namespace="geo",host="dns.example.test",address="127.0.0.1",port=int(dbport))))
    (root/"postgres-password").write_text(secret)

    def publish(revision, policy):
        zone = dict(zones[0])
        if policy is None:
            del zone["geoDNS"]
        else:
            zone["geoDNS"] = policy
        data = {"epicnova.net": rendered.replace(" 1 ", f" {revision} ", 1)}
        update = f"""UPDATE dns.catalog SET revision={revision}, zones=$data${json.dumps([zone])}$data$,
                     rendered=$data${json.dumps(data)}$data$ WHERE singleton;"""
        subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1", "-h", root, "-p", dbport, "-U", "postgres",
                        "-d", "nova_dns_geo"], input=update, text=True, check=True, stdout=subprocess.DEVNULL)
    return publish


def run(host, dig, redis, mode=None):
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        root = Path(work)
        build = ["go", "build", "-mod=readonly", "-buildvcs=false", "-p", "2",
                 "-ldflags", f"-s -w -X main.healthDir={root} -X main.pgDir={root}/", "-o", root/"coredns", "."]
        subprocess.run(build, cwd=base/"Content/Plugins", check=True)
        dns_port, redis_port = port(), port()
        password = secrets.token_hex(24)
        plan = json.loads(example.read_text())
        plan.update(listenPort=dns_port, redisCache=dict(host="127.0.0.1", namespace="geo", port=redis_port))
        plan_file = root/"test.json"
        plan_file.write_text(json.dumps(plan))
        if mode == "--postgres":
            (root/"cluster.json").write_text(json.dumps({"role":"replica", "backend":"postgresql"}))
            document = json.loads(subprocess.check_output([host,"plan",plan_file]))
            publish = setup_postgres(root, stack, plan["zones"], document["zones"]["epicnova.net.zone"])
            subprocess.run([host, "replica", root, plan_file, "1"], check=True)
            assert not list((root/"revisions").rglob("*.zone"))
            assert "nova_postgres epicnova.net geo" in (root/"Corefile").read_text()
        else:
            assert mode is None
            subprocess.run([host, "apply", root, plan_file, "0"], check=True)
        core = root/"Corefile"
        core.write_text(core.read_text().replace("{$CELESTIA_DNS_REDIS_PASSWORD}", password))
        conf = root/"redis.conf"
        conf.write_text(f'bind 127.0.0.1\nport {redis_port}\nsave ""\nrequirepass {password}\n')
        cache = subprocess.Popen([redis, conf], cwd=root, stdout=subprocess.DEVNULL)
        stack.callback(stop, cache)
        entries = plan["zones"][0]["geoDNS"]["endpoints"]
        fra = {ep["address"] for ep in entries if ep["region"] == "fra"}
        iad = {ep["address"] for ep in entries if ep["region"] == "iad"}

        def leases(enabled):
            now = int(time.time())
            for ep in entries:
                tmp = root/"lease.new"
                tmp.write_text(json.dumps(dict(ep, schema_version=1, checked_at=now,
                                                expires_at=now+6, healthy=ep["address"] in enabled)))
                tmp.replace(root/(ep["node"]+".json"))

        leases(fra | iad)
        daemon = subprocess.Popen([root/"coredns", "-conf", core], cwd=root)
        stack.callback(stop, daemon)

        def query(source, answers, name="gateway", transport="+notcp", *, listener=dns_port, ttl=6):
            end = time.monotonic() + 4
            while daemon.poll() is None and time.monotonic() < end:
                cmd = [dig, "-r", "@127.0.0.1", "-p", str(listener), "-b", source, "+tries=1",
                       transport, "+time=1", "+noall", "+comments", "+answer", "+norecurse",
                       "+subnet=127.0.0.2/32", f"{name}.api.epicnova.net.", "A"]
                reply = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
                rows = [line.split() for line in reply.splitlines() if not line.startswith(";") and line.strip()]
                addresses = {r[4] for r in rows if len(r) == 5 and r[3] == "A"}
                if addresses == answers and ("status: NOERROR," if answers else "status: SERVFAIL,") in reply:
                    assert all(int(r[1]) <= ttl for r in rows if len(r) == 5 and r[3] == "A")
                    return
                time.sleep(0.1)
            raise AssertionError((source, answers, locals().get("reply"), daemon.poll()))

        query("127.0.0.1", fra)
        query("127.0.0.2", iad)
        query("127.0.0.3", fra | iad, transport="+tcp")
        query("127.0.0.1", fra, "auth")
        with socket.create_connection(("127.0.0.1", redis_port), timeout=2) as con:
            con.sendall(f"AUTH {password}\r\nINFO stats\r\n".encode())
            stream = con.makefile("rb")
            assert stream.readline() == b"+OK\r\n"
            data = stream.read(int(stream.readline()[1:]))
            assert any(row.startswith(b"keyspace_hits:") and int(row.split(b":")[1]) > 0
                       for row in data.splitlines()), "no Redis hit"
        leases(iad)
        query("127.0.0.1", iad)
        leases(set())
        query("127.0.0.2", set())
        leases(fra)
        query("127.0.0.2", fra)
        print("PASS CoreDNS GeoDNS, UDP/TCP, CNAME, untrusted ECS, shared Redis, withdrawal, SERVFAIL and recovery")
        if mode == "--postgres":
            # Two blocks model replicas on opposite sides of a rolling update.
            # No cache so every query must check the new catalog generation.
            plain, managed = port(), port()
            policy = plan["zones"][0]["geoDNS"]
            original = core.read_text()
            geo = original[original.index("    nova_geo {"):original.index("    redis_cache {")]
            config = root/"Transition"
            config.write_text(f"""epicnova.net:{plain} {{
    bind 127.0.0.1
    nova_postgres epicnova.net
}}
epicnova.net:{managed} {{
    bind 127.0.0.1
{geo}    nova_postgres epicnova.net geo
}}
""")
            barrier = subprocess.Popen([root/"coredns", "-conf", config], cwd=root)
            stack.callback(stop, barrier)
            for revision, expected in [(2, None), (3, policy), (4, dict(policy, ttl=11)), (5, policy)]:
                leases(fra | iad)
                publish(revision, expected)
                query("127.0.0.1", fra | iad if expected is None else set(), listener=plain, ttl=60)
                query("127.0.0.1", fra if expected == policy else set(), listener=managed)
            print("PASS PostgreSQL GeoDNS transition barrier, plain and filtered replicas, policy change and recovery")


if __name__ == "__main__":
    run(*sys.argv[1:])
