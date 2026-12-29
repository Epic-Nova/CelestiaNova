"""Exercise setup, two mail nodes and DNS roles. --native runs isolated
Debian PostgreSQL and MariaDB binaries without Docker or external listeners.
Use --postgres to run just the PostgreSQL part of that suite.
Run as an ordinary account with the database tools on PATH."""
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

package = Path(sys.argv[1]).resolve()


def check_redis(directory, seeds):
    for service in ("dns", "mail"):
        folder = seeds / (service + "-staging")
        sock = directory / (service + ".sock")
        with (directory / (service + ".log")).open("wb") as stream:
            process = subprocess.Popen(["redis-server", "--port", "0", "--dir", directory, "--unixsocket",
                                        sock, "--save", "", "--aclfile", folder / (service + ".acl")],
                                       stdout=stream, stderr=stream)
            try:
                for _ in range(100):
                    if sock.exists():
                        break
                    time.sleep(0.05)

                def check(user, cmd, expected):
                    key = "dns-" + user if service == "dns" else "stalwart-coordinator-staging"
                    secret = (folder / ("keyforge_" + key)).read_bytes()
                    with socket.socket(socket.AF_UNIX) as connection:
                        connection.settimeout(3)
                        connection.connect(str(sock))
                        connection.sendall(b"AUTH " + user.encode() + b" " + secret + b"\r\n" + cmd + b"\r\n")
                        with connection.makefile("rb") as response:
                            assert response.readline() == b"+OK\r\n"
                            assert response.readline().startswith(expected), (user, cmd)

                if service == "dns":
                    check("writer", b"HSET nova:snapshot:staging revision 3", b":1")
                    check("reader", b"HMGET nova:snapshot:staging revision", b"*1")
                    check("reader", b"HSET nova:snapshot:staging revision 4", b"-NOPERM")
                    check("cache", b"SET nova-staging:answer hit", b"+OK")
                    check("cache", b"GET nova:snapshot:staging", b"-NOPERM")
                    check("writer", b"HSET nova:snapshot:production revision 5", b"-NOPERM")
                else:
                    check("default", b"PUBLISH stwt.agora message", b":0")
                    check("default", b"FLUSHALL", b"-NOPERM")
            finally:
                process.terminate()
                process.wait(timeout=10)
    print("Native Redis 7 cache, writer, read-only replica and separate coordinator ACLs passed.")


def native(directory, seeds):
    def run(*cmd, stdin=None, ok=True):
        result = subprocess.run(cmd, input=stdin, timeout=50, capture_output=True)
        if ok != (result.returncode == 0):
            raise RuntimeError(f"Native test failed for {Path(cmd[0]).name} ({result.returncode})")
        return result.stdout.strip()

    pg = directory / "pg"
    run("initdb", "-D", pg, "-U", "postgres", "--no-locale", "-A", "trust")
    run("pg_ctl", "-D", pg, "-l", directory / "pg.log", "-o",
        f"-k {directory} -c listen_addresses='' -c log_min_error_statement=panic", "-w", "start")
    try:
        base = ("psql", "-X", "-w", "-Atq", "-v", "ON_ERROR_STOP=1", "-h", directory, "-U", "postgres", "-d")
        psql = (*base, "postgres")
        def replay(sql, roles):
            query = ("SELECT rolname,oid,rolpassword FROM pg_authid WHERE rolname IN (" +
                     ",".join(f"'{role}'" for role in roles) + ") ORDER BY rolname")
            before = run(*psql, "-c", query)
            run(*psql, stdin=sql)
            assert before and before == run(*psql, "-c", query)

        for app in ("routing", "mail"):
            sql = (seeds / (app + "-staging/postgresql.sql")).read_bytes()
            role = "nova_" + app + "_staging"
            run(*psql, stdin=sql)
            run(*base, role, "-c", f"SET ROLE {role}; CREATE TABLE sentinel AS SELECT 17 AS value")
            replay(sql, [role])
            assert run(*base, role, "-c", "SELECT value FROM sentinel") == b"17"
            assert run(*psql, "-c", f"SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolpassword LIKE "
                       f"'SCRAM-SHA-256$%' FROM pg_authid WHERE rolname='{role}'") == b"f|f|f|f|t"
            assert run(*psql, "-c", f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='{role}'") == role.encode()

        dns = (seeds / "dnsdb-staging/postgresql.sql").read_bytes()
        owner = "nova_dns_staging"
        reader, writer = owner + "_reader", owner + "_writer"
        run(*psql, "-c", f"CREATE ROLE {owner} NOLOGIN")
        run(*psql, stdin=dns, ok=False)  # never adopt a pre-existing owner
        run(*psql, "-c", f"DROP ROLE {owner}")
        run(*psql, stdin=dns)
        catalog = (*base, owner, "-c")
        query = f"SET ROLE {reader}; SELECT revision,zones,rendered FROM dns.catalog"
        assert run(*catalog, query) == b"0|[]|{}"
        for role, command in ((reader, "UPDATE dns.catalog SET revision=7"),
                              (writer, "DELETE FROM dns.catalog"),
                              (writer, "UPDATE dns.catalog SET singleton=true"),
                              (writer, "CREATE TABLE public.extra (id int)")):
            run(*catalog, f"SET ROLE {role}; {command}", ok=False)
        run(*catalog, f"SET ROLE {writer}; UPDATE dns.catalog SET revision=7, "
            """zones='[{"name":"example.test"}]', rendered='{"example.test":"zone"}' WHERE singleton""")
        saved = run(*catalog, query)
        assert saved.startswith(b"7|") and b"example.test" in saved
        replay(dns, [owner, reader, writer])
        assert run(*catalog, query) == saved
        run(*psql, "-c", f"ALTER ROLE {reader} CREATEDB")
        run(*psql, stdin=dns, ok=False)
        run(*psql, "-c", f"ALTER ROLE {reader} NOCREATEDB")
        assert run(*catalog, query) == saved

        # Exercise the Docker entrypoint SQL without Docker. Simulate only
        # the file mount, in the same private directory as this cluster.
        app = directory / "application"
        app.write_text(secrets.token_hex(32))
        managed = (Path(__file__).resolve().parents[3] / "Orchestrators/Database/"
                   "PostgreSQLOrchestrator/Content/init-application.sql").read_text()
        managed = managed.replace("/run/private/application", str(app)).encode()
        run(*psql, "-c", "CREATE DATABASE celestia")
        run(*base, "celestia", stdin=managed)
        run(*base, "celestia", "-c", "SET ROLE celestia; CREATE TABLE sentinel AS SELECT 17 AS value")
        replay(b"\\connect celestia\n" + managed, ["celestia"])
        assert run(*base, "celestia", "-c", "SELECT value FROM sentinel") == b"17"
        # Verify the generated password through SCRAM over a private Unix socket.
        (pg / "pg_hba.conf").write_text("local all all scram-sha-256\n")
        run("pg_ctl", "-D", pg, "reload")
        time.sleep(0.5)
        password = json.loads((seeds / "mail-staging/keyforge_stalwart-registry-staging").read_text())["authSecret"]["secret"]
        password_file = directory / "pgpass"
        password_file.write_text("*:*:*:*:" + password + "\n")
        env = dict(os.environ, PGPASSFILE=str(password_file))
        command = ["psql", "-X", "-w", "-Atq", "-h", directory, "-U", "nova_mail_staging", "-d",
                   "nova_mail_staging", "-c", "select current_user"]
        assert subprocess.run(command, env=env, timeout=20, capture_output=True).stdout.strip() == b"nova_mail_staging"
        password_file.write_text("*:*:*:*:wrong\n")
        assert subprocess.run(command, env=env, timeout=20, capture_output=True).returncode
    finally:
        run("pg_ctl", "-D", pg, "-m", "fast", "-w", "stop")
    print("Native and managed PostgreSQL replay, roles, DNS catalog and SCRAM login passed.")
    if "--native" not in sys.argv:
        return
    mysql = directory / "mysql"
    basedir = os.getenv("MARIADB_BASEDIR", "/usr")
    sock = directory / "mariadb.sock"
    run("mariadb-install-db", "--no-defaults", "--basedir=" + basedir, "--datadir=" + str(mysql),
        "--auth-root-authentication-method=normal", "--skip-test-db")
    with (directory / "db.log").open("wb") as stream:
        process = subprocess.Popen(["mariadbd", "--no-defaults", "--basedir=" + basedir, "--datadir=" + str(mysql),
                                    "--skip-networking", "--socket=" + str(sock), "--pid-file=" + str(directory / "pid")],
                                   stdout=stream, stderr=stream)
        try:
            client = ["mariadb", "--no-defaults", "--socket=" + str(sock), "-uroot", "-BN"]
            for _ in range(100):
                if not subprocess.run(client + ["-e", "SELECT 1"], timeout=5, capture_output=True).returncode:
                    break
                time.sleep(0.1)
            sql = (seeds / "api-staging/mariadb.sql").read_bytes()
            ddl = seeds / "authddl-staging"
            provisioning = (ddl / "provision.sql").read_bytes()
            teardown = (ddl / "teardown.sql").read_bytes()
            bindings = json.loads((ddl / "migration-bindings.json").read_text())
            logins = [bindings[prefix + "_DB_USERNAME"] for prefix in ("AUTH", "RESTRICTIONS")]
            accounts = [f"'{login}'@'10.77.0.4'" for login in logins]

            def present():
                return run(*client, "-e", f"SELECT User FROM mysql.user WHERE Host='10.77.0.4' AND "
                           f"User IN ('{logins[0]}','{logins[1]}') ORDER BY User").decode().splitlines()

            run(*client, stdin=provisioning, ok=False)  # absent application schemas
            assert not present()
            run(*client, stdin=sql)
            run(*client, stdin=sql, ok=False)
            # A collision on the second account must leave both untouched,
            # including when the operator attempts cleanup after a failure.
            run(*client, "-e", f"CREATE USER {accounts[1]} REQUIRE SSL")
            run(*client, stdin=provisioning, ok=False)
            run(*client, stdin=teardown, ok=False)
            assert present() == [logins[1]]
            assert b" ON \x60" not in run(*client, "-e", f"SHOW GRANTS FOR {accounts[1]}")
            run(*client, "-e", f"DROP USER {accounts[1]}")
            run(*client, stdin=provisioning)
            run(*client, stdin=provisioning)
            assert present() == logins
            for account, name in zip(accounts, ("auth", "restrictions")):
                grants = run(*client, "-e", f"SHOW GRANTS FOR {account}").replace(b'\x60', b'')
                assert b"REQUIRE SSL" in grants and b"GRANT OPTION" not in grants
                assert len(grants.splitlines()) == 2 and f" ON novastaging{name}.* TO ".encode() in grants
                privileges = grants.splitlines()[1].split(b" ON ")[0].removeprefix(b"GRANT ").split(b", ")
                assert set(privileges) == {b"SELECT", b"INSERT", b"UPDATE", b"DELETE", b"CREATE",
                                           b"ALTER", b"INDEX", b"REFERENCES"}
            run(*client, stdin=teardown)
            run(*client, stdin=teardown)
            assert not present()
            for service in ("api", "auth", "restrictions"):
                name = "novastaging" + service
                result = run(*client, "-e", f"SHOW GRANTS FOR '{name}'@'10.77.0.4'")
                assert b"REQUIRE SSL" in result and b"GRANT OPTION" not in result
                assert (b"SELECT, INSERT, UPDATE, DELETE ON " + name.encode() + b".*") in result.replace(b'\x60', b'')
        finally:
            process.terminate()
            process.wait(timeout=30)
    print("Native MariaDB runtime and temporary DDL grants, SSL, IP, collision and cleanup checks passed.")


with tempfile.TemporaryDirectory(prefix="nova-seed-") as tmp:
    os.umask(0o077)
    root = Path(tmp)
    vault, pki, seeds, runtime = [root / name for name in ("vault", "pki", "seeds", "runtime")]
    for folder in (pki, vault, seeds, runtime):
        folder.mkdir()
    (vault / "keyforge_pki-ca-password").write_text(secrets.token_hex(32))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STALWART_", "WIREGUARD_", "KEYFORGE_", "CELESTIA_"))}
    env.update(KEYFORGE_PKI_ROOT=str(pki), KEYFORGE_SEED_ROOT=str(seeds), CREDENTIALS_DIRECTORY=str(vault),
               CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_RUNTIME_ROOT=str(runtime))

    def action(flag, value, *args, fail=False, **settings):
        extension = {"keyforge": "keyforge", "stalwart": "stalwartorchestrator",
                     "coredns": "corednsorchestrator"}[flag.split("-")[0]]
        process = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", extension,
                                  "--status-file", root / "status", "--" + flag, value, *args],
                                 env={**env, **settings}, cwd=package, capture_output=True, stdin=subprocess.DEVNULL,
                                 text=True, timeout=20)
        assert "PRIVATE KEY" not in process.stdout and "authSecret" not in process.stdout
        data, = [json.loads(line) for line in process.stdout.splitlines() if line.startswith("{")]
        assert process.returncode == int(fail), (flag, data.get("error"))
        return data

    def seed(plan, fail=False):
        path = root / "seed"
        path.write_text(json.dumps(plan))
        result = action("keyforge-seed", path, fail=fail)
        if not fail:
            assert not result["applied"]
            return seeds / result["bundle"]

    action("keyforge-ca", "init")
    for mode in ("auto", "minimal", "normal", "advanced"):
        dns = action("coredns-setup", "mirai", "--configuration-depth", mode, CELESTIA_DNS_REDIS_HOST="redis.svc.test")
        assert dns["configurationDepth"] == mode and dns["derived"]["hostname"] == "mirai.epicnova.net"
        assert dns["derived"]["membership"]["backend"] == "postgresql"
        assert dns["secretRefs"]["databaseWriter"].endswith("/writer")
    prior = root / "previous"
    prior.write_text(json.dumps(dns))
    other = action("coredns-setup", "east", CELESTIA_SETUP_SOURCE=str(prior))
    assert other["derived"]["membership"]["listener"]["redisCache"]["host"] == "redis.svc.test"
    assert other["secretRefs"]["databaseReader"].endswith("/reader")
    assert "writer" not in json.dumps(other) and "initialSpecification" not in other["derived"]
    action("coredns-setup", "mirai", "--configuration-depth", "invalid", fail=True)
    action("stalwart-setup", "first", CELESTIA_SETUP_SOURCE=str(prior), fail=True)
    acl = seed(dns["derived"]["seed"])
    database = seed(dns["derived"]["databaseSeed"])
    assert (database / "postgresql.sql").read_bytes() == (
        seed(dns["derived"]["databaseSeed"]) / "postgresql.sql").read_bytes()
    for role in ("reader", "writer", "cache"):
        secret = (acl / ("keyforge_dns-" + role)).read_bytes()
        assert hashlib.sha256(secret).hexdigest() in (acl / "dns.acl").read_text()
    seed({"service": "api", "cluster": "staging", "client": "%", "host": "db.test"}, True)
    seed({"service": "api", "cluster": "staging", "client": "10.77.0.4", "host": "db.test"})
    ddl = {"service": "authddl", "cluster": "staging", "client": "10.77.0.4", "host": "db.test"}
    seed({**ddl, "client": "%"}, True)
    migration = seed(ddl)
    seed(ddl)
    bindings = json.loads((migration / "migration-bindings.json").read_text())
    assert bindings["DB_CONNECTION"] == "AuthConnection" and "DB_PASSWORD" not in bindings
    for service in ("auth", "restrictions"):
        prefix = service.upper()
        assert bindings[prefix + "_DB_PASSWORD"] == f"keyforge://mariadb/staging/migration/{service}"
        assert bindings[prefix + "_DB_DATABASE"] == "novastaging" + service
        assert bindings[prefix + "_MYSQL_ATTR_SSL_CA"] == "/run/trust/internal-ca.pem"
        credential = migration / ("keyforge_mariadb-staging-migration-" + service)
        assert credential.stat().st_mode & 0o777 == 0o600
        assert credential.read_bytes() not in (migration / "migration-bindings.json").read_bytes()
    seed({"service": "routing", "cluster": "staging", "host": "pg.test"})
    for index, profile in enumerate(("first", "second"), 1):
        previous = {} if index == 1 else {"CELESTIA_SETUP_SOURCE": str(prior)}
        draft = action("stalwart-setup", profile, "--configuration-depth", "auto", **previous)
        assert draft["derived"]["hostname"] == f"mlsrv{index}.epicnova.net"
        assert draft["derived"]["needsPeerKey"] and not draft["derived"]["reservation"]
        prior.write_text(json.dumps(draft))
        folder = seed(draft["derived"]["seed"])
        key = seed(draft["derived"]["tunnelSeed"])
        if index == 1:
            state = (folder / "postgresql.sql").read_bytes()
            seed({**draft["derived"]["seed"], "host": "another.test"}, True)
        assert state == (folder / "postgresql.sql").read_bytes()
        for source in (key, folder):
            for entry in source.glob("keyforge_*"):
                assert entry.stat().st_mode & 0o777 == 0o600
                (vault / entry.name).write_bytes(entry.read_bytes())
        values = {**draft["public"], "WIREGUARD_PRIVATE_KEY": draft["secretRefs"]["WIREGUARD_PRIVATE_KEY"],
                  "WIREGUARD_PEER_PUBLIC_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
                  "STALWART_MAIL_TLS": "native"}
        if index == 1:
            values["STALWART_REGISTRY"] = "native"
        result = action("stalwart-prepare", profile, **values)
        assert result["registry"] == "native" and result["hostname"] == draft["derived"]["hostname"]
        files = runtime / "stalwart" / profile
        compose = (files / "compose.json").read_text()
        assert "postgres:" not in compose and "redis:" not in compose and "authSecret" not in compose
        db = json.loads((files / "credential").read_text().split("=", 1)[1])
        assert json.loads(compose)["services"]["wireguard"]["extra_hosts"] == [db["host"] + "=10.76.10.1"]
        assert db["useTls"] and not db["allowInvalidCerts"] and db["tlsSettings"]["verifyHostname"]
    assert (vault / "keyforge_wireguard-mlsrv1").read_bytes() != (vault / "keyforge_wireguard-mlsrv2").read_bytes()
    print("Four setup depths, DNS membership, private seeds and two native mail manifests passed.")
    if "--native" in sys.argv or "--postgres" in sys.argv:
        native(root, seeds)
    if "--redis" in sys.argv:
        check_redis(root, seeds)
