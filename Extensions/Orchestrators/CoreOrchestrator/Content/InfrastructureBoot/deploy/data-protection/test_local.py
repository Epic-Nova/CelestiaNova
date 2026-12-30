"""Disposable DBs on private Unix sockets. No system service or operator config is read."""
import argparse
from contextlib import contextmanager, ExitStack
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import bcrypt
import protect


def run(*cmd, sql=None, **extra):
    extra.setdefault("stderr", subprocess.PIPE)
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE, input=sql, text=True, **extra).stdout


def file(path, data):
    path.write_text(data)
    return str(path)


@contextmanager
def process(root, *cmd):
    with (root / "log").open("a") as log, subprocess.Popen(cmd, stdout=log, stderr=log) as proc:
        try:
            yield
        except Exception:
            print((root / "log").read_text()[-1500:], file=sys.stderr)
            raise
        finally:
            proc.terminate()
            proc.wait(timeout=15)


def wait_ready(check):
    for _ in range(150):
        if check():
            return
        time.sleep(0.1)
    raise RuntimeError("local fixture not ready")


class Pager(http.server.BaseHTTPRequestHandler):
    messages = []

    def do_POST(self):
        assert self.headers["Authorization"] == "Bearer mock"
        self.messages.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


def vaults(stack, root):
    key, cert = root / "key", root / "cert"
    run("openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
        "-subj", "/CN=local", "-addext", "subjectAltName=IP:127.0.0.1",
        "-days", "1", "-keyout", key, "-out", cert, stderr=subprocess.PIPE)
    pager = stack.enter_context(http.server.HTTPServer(("127.0.0.1", 0), Pager))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    pager.socket = tls.wrap_socket(pager.socket, server_side=True)
    thread = threading.Thread(target=pager.serve_forever)
    thread.start()
    stack.callback(thread.join)
    stack.callback(pager.shutdown)
    alarm = {"url": f"https://127.0.0.1:{pager.server_port}/alert", "ca": str(cert),
             "token_file": file(root / "pager", "mock")}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    vault = root / "vault"
    vault.mkdir()
    (vault / ".htpasswd").write_bytes(b"fixture:" + bcrypt.hashpw(b"rest", bcrypt.gensalt(4)) + b"\n")
    stack.enter_context(process(root, "restic-rest-server", "--listen", f"127.0.0.1:{port}",
                                "--append-only", "--private-repos", "--path", vault, "--tls", "--tls-cert", cert,
                                "--tls-key", key))
    def ready():
        with socket.socket() as client:
            return client.connect_ex(("127.0.0.1", port)) == 0
    wait_ready(ready)
    local_dir = stack.enter_context(tempfile.TemporaryDirectory(dir="/dev/shm"))
    local = dict(repository=local_dir, key_file=file(root / "local", "fixture local distinct"))
    offsite = dict(url=f"https://127.0.0.1:{port}/fixture/", ca=str(cert), user="fixture",
                   password_file=file(root / "rest", "rest"),
                   key_file=file(root / "offsite", "fixture remote distinct"))
    cfg = dict(local=local, offsite=offsite, alarm=alarm, work_dir=str(root))
    return cfg


@contextmanager
def postgres(root):
    data = root / "pgdata"
    run("initdb", "-D", data, "-U", "postgres", "--no-sync", "-A", "trust", "--locale=C", "-E", "UTF8")
    with process(root, "postgres", "-D", data, "-k", root, "-h", "", "-p", "5432"):
        wait_ready(lambda: subprocess.run(["pg_isready", "-q", "-h", root, "-p", "5432",
                                           "-U", "postgres", "-d", "postgres"]).returncode == 0)
        def sql(name, script):
            return run("psql", "-XAt", "-h", root, "-p", "5432", "-U", "postgres", "-d", name,
                       "-v", "ON_ERROR_STOP=1", sql=script).strip()
        sql("postgres", "CREATE USER exporter; CREATE USER importer;")
        yield sql, str(root)


@contextmanager
def maria(root):
    data, sock = root / "maria", root / "maria.sock"
    prefix = Path(shutil.which("mariadbd")).parent.parent
    run("mariadb-install-db", "--no-defaults", f"--basedir={prefix}", f"--datadir={data}",
        "--auth-root-authentication-method=normal", "--skip-test-db", stderr=subprocess.PIPE)
    with process(root, "mariadbd", "--no-defaults", f"--basedir={prefix}", f"--datadir={data}",
                 "--skip-networking", f"--socket={sock}", f"--pid-file={root / 'pid'}",
                 "--innodb-buffer-pool-size=32M", "--innodb-log-file-size=8M"):
        wait_ready(sock.exists)
        def sql(name, script):
            return run("mariadb", "--no-defaults", "--protocol=socket", f"--socket={sock}",
                       "-uroot", "-BN", name, sql=script).strip()
        sql("mysql", "CREATE USER exporter@localhost IDENTIFIED BY 'source';"
                     "CREATE USER importer@localhost IDENTIFIED BY 'target';")
        yield sql, str(sock)


def command(config, name, **kwargs):
    return protect.command(config, argparse.Namespace(command=name, **kwargs))


def exercise(root, cfg, driver, sql, endpoint):
    pg = driver == "postgresql"
    core = "postgres" if pg else "mysql"
    source = "lab_pg" if pg else "lab_ma"
    cfg.update(version=1, enabled=True, driver=driver, max_age_seconds=7200,
               source=dict(environment="production", user="exporter", database=source, socket=endpoint,
                           password_file=file(root / "reader", "source"), port=5432 if pg else 3306))
    schema = ("CREATE TABLE catalog (id INT PRIMARY KEY, title VARCHAR(40));"
              "CREATE TABLE users (id INT PRIMARY KEY, email VARCHAR(40), password VARCHAR(40));")
    sql(core, f"CREATE DATABASE {source}; CREATE DATABASE restored;")
    sql(source, schema + "INSERT INTO catalog VALUES (1,'sample');"
        "INSERT INTO users VALUES (1,'fixture@example.invalid','never-sync');")
    sql(source, "GRANT SELECT ON ALL TABLES IN SCHEMA public TO exporter;" if pg else
        f"GRANT SELECT, SHOW VIEW, TRIGGER, EVENT ON {source}.* TO exporter@localhost;"
        "GRANT SELECT ON mysql.proc TO exporter@localhost;")
    if pg:
        for which in ("local", "offsite"):
            command(cfg, "provision", destination=which, confirm=source)
    assert command(cfg, "probe")["repositories"] == 2
    result = command(cfg, "backup")
    assert set(result["copies"]) == {"local", "offsite"}
    assert command(cfg, "watch") == result
    for target in ("offsite", "local"):
        recovered = root / (target + source)
        command(cfg, "recover", copy=target, output=recovered)
        if target == "offsite":
            if pg:
                run("pg_restore", "-h", endpoint, "-p", "5432", "-U", "postgres", "--exit-on-error",
                    "-d", "restored", recovered)
            else:
                sql("restored", recovered.read_text())
            assert sql("restored", "SELECT password FROM users;") == "never-sync"
        recovered.unlink()
    migration = Path(__file__).with_name(f"staging.{driver}.sql").read_text()
    try:
        sql(source, migration)
        raise AssertionError("migration must refuse non-staging databases")
    except subprocess.CalledProcessError:
        pass
    for users in (False, True):
        target = "staging_" + ("users" if users else "clean")
        sql(core, f"CREATE DATABASE {target};")
        sql(target, schema)
        sql(target, migration)
        sql(target, migration)
        target_id = sql(target, "SELECT target_id FROM celestia_staging_target;")
        sql(target, "GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO importer;" if pg else
            f"GRANT SELECT, INSERT, UPDATE ON {target}.* TO importer@localhost;")
        spec = dict(version=1, allow_users=users,
                    tables=[dict(name="catalog", scope="reference", columns=["id", "title"]),
                            dict(name="users", scope="user", columns=["id", "email"])])
        cfg["staging"] = dict(cfg["source"], environment="staging", database=target, user="importer",
                              projection=spec, target_id=target_id, password_file=file(root / "writer", "target"))
        if users:
            spec["tables"][1]["columns"].append("missing")
            try:
                command(cfg, "sync", target_id=target_id, include_users=True)
                raise AssertionError("invalid projection accepted")
            except Exception as exc:
                assert not isinstance(exc, AssertionError)
            assert sql(target, "SELECT COUNT(*) FROM catalog;") == "0"
            spec["tables"][1]["columns"].pop()
        command(cfg, "sync", target_id=target_id, include_users=users)
        assert sql(target, "SELECT title FROM catalog;") == "sample"
        assert sql(target, "SELECT COUNT(*) FROM users;") == str(int(users))
        assert sql(target, "SELECT COUNT(password) FROM users;") == "0"
        try:
            command(cfg, "sync", target_id=target_id, include_users=users)
            raise AssertionError("used target accepted")
        except ValueError:
            pass
    del cfg["staging"]
    inventory = command(cfg, "manifest")
    assert all(t["scope"] == "omit" for t in inventory["tables"])
    assert {t["name"] for t in inventory["tables"]} == {"catalog", "users"}
    for users in (False, True):
        target = "staging_mirror_" + str(int(users))
        sql(core, f"CREATE DATABASE {target};")
        sql(target, schema)
        sql(target, migration)
        mirror_sql = Path(__file__).with_name(f"mirror.{driver}.sql").read_text()
        sql(target, mirror_sql)
        sql(target, mirror_sql)
        target_id = sql(target, "SELECT target_id FROM celestia_staging_target;")
        mirror_id = sql(target, "SELECT mirror_id FROM celestia_staging_mirror;")
        sql(target, "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO importer;" if pg else
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {target}.* TO importer@localhost;")
        spec = dict(version=1, allow_users=users,
                    tables=[dict(name="catalog", scope="reference", columns=["id", "title"]),
                            dict(name="users", scope="user", columns=["id", "email"], excluded_columns=["password"])])
        cfg["staging"] = dict(cfg["source"], environment="staging", database=target, user="importer",
                              projection=spec, target_id=target_id, password_file=file(root / "writer", "target"),
                              replication=dict(version=1, id=mirror_id, enabled=True, isolated=True,
                                               max_age_seconds=7200))
        def mirror():
            return command(cfg, "mirror", target_id=target_id, mirror_id=mirror_id, include_users=users)
        mirror()
        assert command(cfg, "watch") == result
        assert sql(target, "SELECT COUNT(*) FROM users;") == str(int(users))
        assert sql(target, "SELECT COUNT(password) FROM users;") == "0"
        sql(source, "DELETE FROM catalog; INSERT INTO catalog VALUES (2,'new');")
        mirror()
        assert sql(target, "SELECT title FROM catalog;") == "new"
        assert sql(target, "SELECT generation FROM celestia_staging_mirror;") == "2"
        sql(source, "ALTER TABLE catalog ADD COLUMN unreviewed VARCHAR(5);")
        try:
            mirror()
            raise AssertionError("unapproved source column")
        except ValueError:
            pass
        sql(source, "ALTER TABLE catalog DROP COLUMN unreviewed; DELETE FROM catalog;"
                    "INSERT INTO catalog VALUES (1,'sample');")
        sql(target, "ALTER TABLE catalog ADD CONSTRAINT force_error CHECK (id <> 1);")
        try:
            mirror()
            raise AssertionError("target constraint ignored")
        except Exception as exc:
            assert not isinstance(exc, AssertionError)
        assert sql(target, "SELECT title FROM catalog;") == "new"
        assert sql(target, "SELECT generation FROM celestia_staging_mirror;") == "2"
    print(f"PASS {driver} encrypted backups, full restore, staging with/without users, repeated mirrors, drift and rollback")


def main():
    assert os.geteuid() and __debug__, "run unprivileged with assertions enabled"
    os.umask(0o077)
    for k in list(os.environ):
        if k.startswith(("PG", "RESTIC_", "MYSQL_", "MARIADB_")):
            del os.environ[k]
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        cfg = vaults(stack, root)
        for driver, engine in [("postgresql", postgres), ("mariadb", maria)]:
            with engine(root) as (sql, endpoint):
                exercise(root, dict(cfg), driver, sql, endpoint)
        # No valid backup receipt exists for this endpoint. Exercise the real CLI failure path.
        config = dict(cfg, version=1, enabled=True, driver="mariadb", max_age_seconds=7200,
                      source=dict(database="fixture", socket=str(root / "absent.sock"), port=3306,
                                  user="exporter", environment="production", password_file=str(root / "reader")))
        path = file(root / "alert.json", json.dumps(config))
        with patch.object(sys, "argv", ["protect.py", path, "watch"]):
            assert protect.main() == 1
        assert Pager.messages == [{"severity": "critical", "event": "watch-failed", "database": "fixture"}]
        print("PASS failed watchdog triggers HTTPS pager")


if __name__ == "__main__":
    main()
