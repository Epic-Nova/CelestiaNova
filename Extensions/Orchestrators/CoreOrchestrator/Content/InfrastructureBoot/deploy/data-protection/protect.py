"""Version 1. No database or vault is contacted by the plan command."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
import uuid


def require(ok):
    if not ok:
        raise ValueError("data protection policy rejected")


def private(path, directory=False):
    p = Path(path)
    require(p.is_absolute() and p.resolve(strict=True) == p)
    st = p.stat()
    require(st.st_uid == os.geteuid() and st.st_mode & 0o077 == 0)
    require(stat.S_ISDIR(st.st_mode) if directory else
            stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= 65536)
    return p


def secret(path):
    value = private(path).read_text().removesuffix("\n")
    require(value and all(ch.isprintable() for ch in value))
    return value


def distinct(entries):
    data = dict(entries)
    require(len(entries) == len(data))
    return data


def identifier(value):
    require(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,62}", value))
    return value


def https(value):
    parsed = urlsplit(value)
    require(parsed.scheme == "https" and parsed.hostname and not parsed.username
            and not parsed.password and not parsed.query and not parsed.fragment
            and re.fullmatch(r"/[A-Za-z0-9._~/-]*", parsed.path)
            and not set(parsed.path.split("/")) & {".", ".."} and "//" not in parsed.path
            and "@" not in parsed.netloc and value == parsed.geturl())
    return parsed


def endpoint(db, staging=False):
    identifier(db["user"])
    name = identifier(db["database"])
    require(name.lower() not in {"postgres", "template0", "template1", "mysql",
                                 "performance_schema", "information_schema", "sys"})
    require(name.lower().startswith("staging_") == staging)
    require(db["environment"] == ("staging" if staging else "production"))
    require(type(db["port"]) is int and 1 <= db["port"] <= 65535)
    if "socket" in db:
        require("host" not in db and Path(db["socket"]).is_absolute())
    else:
        require(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", db["host"])
                and Path(db["ca"]).is_absolute())
    require(Path(db["password_file"]).is_absolute())


def validate(cfg):
    require(type(cfg["version"]) is int and cfg["version"] == 1 and type(cfg["enabled"]) is bool)
    require(cfg["driver"] in {"mariadb", "postgresql"})
    endpoint(cfg["source"])
    require(3600 <= cfg["max_age_seconds"] <= 604800)
    https(cfg["alarm"]["url"])
    if "heartbeat" in cfg:
        https(cfg["heartbeat"]["url"])
        require(cfg["heartbeat"]["url"] != cfg["alarm"]["url"])
    remote = cfg["offsite"]
    require(https(remote["url"]).path.startswith("/" + identifier(remote["user"]) + "/"))
    require(Path(cfg["local"]["repository"]).is_absolute())
    if "staging" in cfg:
        s = cfg["staging"]
        endpoint(s, True)
        require(s["user"] != cfg["source"]["user"])
        require(s["password_file"] != cfg["source"]["password_file"])
        require(s["target_id"] == str(uuid.UUID(s["target_id"])))
        projection(cfg, False)
        if "replication" in s:
            replica = s["replication"]
            require(set(replica) == {"version", "enabled", "isolated", "id", "max_age_seconds"}
                    and replica["version"] == 1 and type(replica["enabled"]) is bool
                    and type(replica["isolated"]) is bool and (not replica["enabled"] or replica["isolated"])
                    and replica["id"] == str(uuid.UUID(replica["id"]))
                    and replica["id"] != s["target_id"] and 1800 <= replica["max_age_seconds"] <= 86400)


def relation(name, pg):
    parts = name.split(".")
    require(len(parts) == 1 or pg and len(parts) == 2 and parts[0] != "public")
    for part in parts:
        identifier(part)
    if len(parts) == 2:
        require(not parts[0].lower().startswith("pg_") and parts[0].lower() != "information_schema")
    require(parts[-1].lower() not in ("celestia_staging_target", "celestia_staging_mirror"))
    return parts


def projection(cfg, users):
    """Only copy explicitly selected fields, even with user approval."""
    spec = cfg["staging"]["projection"]
    require(spec["version"] == 1 and type(spec["allow_users"]) is bool)
    require(not users or spec["allow_users"])
    tables = set()
    selected = []
    for item in spec["tables"]:
        table, cols, scope = item["name"], item["columns"], item["scope"]
        require(scope in ("reference", "user", "omit") and isinstance(cols, list)
                and bool(cols) == (scope != "omit"))
        parts = relation(table, cfg["driver"] == "postgresql")
        lower = table.lower()
        require(lower not in tables and len(set(cols)) == len(cols))
        tables.add(lower)
        excluded = item.get("excluded_columns", [])
        require(isinstance(excluded, list) and len(set(excluded + cols)) == len(cols) + len(excluded))
        for field in excluded:
            identifier(field)
        if scope == "omit":
            continue
        for field in parts + cols:
            normalized = identifier(field).replace("_", "").lower()
            require(not re.search("password|passwd|secret|token|credential|privatekey|attacheddata|attachabledata|"
                                  "authenticationproviders?parameter|attachedauthenticationprovider|"
                                  "authorizationcode|session|totp|"
                                  "authenticator|passkey|challenge|recoverycode|vpnprofile|apikey|"
                                  "appkey|signingkey|otpseed|passwordhash|remembertoken", normalized))
            if re.search("profile|account|authenticatable|user|email|phone|address|dateofbirth|"
                         "birthdate|firstname|lastname|fullname|contact|subscriber|customer", normalized):
                require(scope == "user")
        if users or scope == "reference":
            selected.append((table, cols))
    require(selected and (not users or any(t["scope"] == "user" for t in spec["tables"])))
    return selected


def check_socket(driver, db):
    if "socket" in db:
        path = Path(db["socket"])
        directory = path if driver == "postgresql" else path.parent
        require(path.resolve(strict=True) == path and directory.is_dir() and directory.stat().st_mode & 0o002 == 0)
        if driver != "postgresql":
            require(path.is_socket())


def connect(driver, db):
    check_socket(driver, db)
    common = dict(user=db["user"], password=secret(db["password_file"]), port=db["port"],
                  connect_timeout=10)
    if driver == "postgresql":
        import psycopg
        if "socket" in db:
            common.update(host=db["socket"])
        else:
            common.update(host=db["host"], sslmode="verify-full", gssencmode="disable", sslrootcert=db["ca"])
        return psycopg.connect(dbname=db["database"], autocommit=True, **common)
    import pymysql
    if "socket" in db:
        common.update(unix_socket=db["socket"])
    else:
        common.update(host=db["host"], ssl=ssl.create_default_context(cafile=db["ca"]))
    class StrictConnection(pymysql.connections.Connection):
        def _request_authentication(self):
            # Some PyMySQL versions silently fall back to plaintext if the server
            # doesn't advertise TLS. Reject before sending the login response.
            if "socket" not in db:
                require(self.ssl and self.server_capabilities & pymysql.constants.CLIENT.SSL)
            super()._request_authentication()
    conn = StrictConnection(database=db["database"], autocommit=True, charset="utf8mb4",
                            read_timeout=300, write_timeout=300, **common)
    if "socket" not in db:
        with conn.cursor() as c:
            c.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
            require(c.fetchone()[1])
    return conn


def scalar(cursor, sql, args=()):
    cursor.execute(sql, args)
    row = cursor.fetchone()
    require(row is not None)
    return row[0]


def check_engine(cursor, name):
    require(scalar(cursor, "SELECT ENGINE FROM information_schema.tables "
                   "WHERE table_schema=DATABASE() AND table_name=%s", (name,)) == "InnoDB")


def inventory(cursor, pg, target=False):
    """Whole base-table inventory. Refuse layouts where a snapshot can silently miss rows."""
    if pg:
        cursor.execute("""SELECT n.nspname, c.relname, a.attname, pg_catalog.format_type(a.atttypid,a.atttypmod),
                          a.attgenerated, c.relkind, c.relrowsecurity, c.relispartition,
                          EXISTS (SELECT FROM pg_catalog.pg_trigger t WHERE t.tgrelid=c.oid AND NOT t.tgisinternal)
                   FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                   JOIN pg_catalog.pg_attribute a ON c.oid=a.attrelid AND a.attnum>0 AND NOT a.attisdropped
                   WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                         AND c.relkind IN ('r','p','f','m') ORDER BY 1,2,a.attnum""")
    else:
        cursor.execute("""SELECT 'public', t.table_name, c.column_name, c.column_type, c.is_generated,
                          t.engine, 0, t.table_type <> 'BASE TABLE',
                          EXISTS (SELECT 1 FROM information_schema.triggers g WHERE g.event_object_schema=DATABASE()
                              AND g.event_object_table=t.table_name)
                   FROM information_schema.tables t JOIN information_schema.columns c
                     ON c.table_schema=t.table_schema AND c.table_name=t.table_name
                   WHERE t.table_schema=DATABASE() AND t.table_type <> 'VIEW' ORDER BY 1,2,c.ordinal_position""")
    found = {}
    for schema, table, column, kind, generated, engine, rls, inherited, trigger in cursor.fetchall():
        require(not rls and not inherited and (not target or not trigger)
                and engine == ("r" if pg else "InnoDB"))
        name = table if schema == "public" else schema + "." + table
        if target and name in ("celestia_staging_target", "celestia_staging_mirror"):
            continue
        relation(name, pg)
        found.setdefault(name, {})[identifier(column)] = (kind, generated)
    require(found)
    return found


def manifest(cfg):
    pg = cfg["driver"] == "postgresql"
    with closing(connect(cfg["driver"], cfg["source"])) as source, source.cursor() as cursor:
        tables = inventory(cursor, pg)
    # Explicit review is required. This output cannot copy any data initially.
    return {"version": 1, "allow_users": False, "tables": [
        {"name": name, "scope": "omit", "columns": [], "excluded_columns": list(cols)}
        for name, cols in tables.items()]}


def policy_id(cfg, users):
    staging = cfg["staging"]
    values = [identity(cfg), staging["database"], staging.get("host") or staging["socket"], staging["port"],
              staging["target_id"], staging["replication"]["id"], staging["projection"], users]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def transfer(cfg, users, mirror=False):
    """One consistent read-only source snapshot and one atomic staging transaction."""
    tables = projection(cfg, users)
    counts_to_copy = {name for name, _ in tables}
    driver = cfg["driver"]
    pg = driver == "postgresql"
    staging = cfg["staging"]
    require(secret(staging["password_file"]) != secret(cfg["source"]["password_file"]))
    quote = '"' if pg else chr(96)
    def sql(name):
        return quote + identifier(name) + quote
    def qualified(name):
        return ".".join(map(sql, relation(name, pg)))
    counts = {}
    with closing(connect(driver, cfg["source"])) as source, closing(connect(driver, staging)) as target, \
            source.cursor() as read, target.cursor() as write:
        if pg:
            read.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            write.execute("BEGIN")
            for c in (read, write):
                c.execute("SET LOCAL search_path = public")
                c.execute("SET LOCAL row_security = off")
                c.execute("SET LOCAL TIME ZONE 'UTC'")
                c.execute("SET LOCAL lock_timeout='10s'")
                c.execute("SET LOCAL statement_timeout='15min'")
            require(scalar(read, "SELECT current_database()") == cfg["source"]["database"])
            require(scalar(write, "SELECT current_database()") == staging["database"])
        else:
            for c in (read, write):
                c.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                c.execute("SET SESSION time_zone='+00:00'")
                c.execute("SET SESSION innodb_lock_wait_timeout=10")
            read.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            write.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_AUTO_VALUE_ON_ZERO'")
            write.execute("START TRANSACTION")
            require(scalar(read, "SELECT DATABASE()") == cfg["source"]["database"])
            require(scalar(write, "SELECT DATABASE()") == staging["database"])
            check_engine(write, "celestia_staging_target")
        try:
            write.execute("SELECT target_id, consumed_at FROM celestia_staging_target "
                          "WHERE environment='staging' FOR UPDATE")
            target_id, consumed = write.fetchone()
            require(target_id == staging["target_id"])
            generation = 0
            if mirror:
                replica = staging["replication"]
                require(replica["enabled"] and replica["isolated"])
                if not pg:
                    check_engine(write, "celestia_staging_mirror")
                write.execute("SELECT mirror_id, generation, policy_id FROM celestia_staging_mirror "
                              "WHERE target_id=%s FOR UPDATE", (target_id,))
                mirror_id, generation, applied = write.fetchone()
                fingerprint = policy_id(cfg, users)
                require(mirror_id == replica["id"] and
                        ((generation == 0 and applied is None and consumed is None)
                         or (generation > 0 and applied == fingerprint and consumed is not None)))
                catalog = inventory(read, pg)
                require(catalog == inventory(write, pg, True))
                require(set(catalog) == {t["name"] for t in staging["projection"]["tables"]})
                for item in staging["projection"]["tables"]:
                    columns = catalog[item["name"]]
                    require(set(columns) == set(item["columns"] + item.get("excluded_columns", [])))
                    require(all(columns[col][1] == ("" if pg else "NEVER") for col in item["columns"]))
                if pg:
                    write.execute("LOCK TABLE " + ",".join(map(qualified, sorted(catalog))) + " IN EXCLUSIVE MODE")
            else:
                require(consumed is None)
            # Check *all* managed tables, including user tables excluded for this run.
            for item in reversed(staging["projection"]["tables"]):
                name = item["name"]
                if not pg:
                    check_engine(write, name)
                if generation and name in counts_to_copy:
                    write.execute(f"DELETE FROM {qualified(name)}")
                else:
                    require(not scalar(write, f"SELECT EXISTS(SELECT 1 FROM {qualified(name)})"))
            for table, columns in tables:
                name, fields = qualified(table), ",".join(map(sql, columns))
                if not pg:
                    check_engine(read, table)
                rows = scalar(read, f"SELECT COUNT(*) FROM {name}")
                if pg:
                    with read.copy(f"COPY {name} ({fields}) TO STDOUT") as outgoing, \
                            write.copy(f"COPY {name} ({fields}) FROM STDIN") as incoming:
                        for block in outgoing:
                            incoming.write(block)
                else:
                    from pymysql.cursors import SSCursor
                    placeholders = ",".join(["%s"] * len(columns))
                    with source.cursor(SSCursor) as stream:
                        stream.execute(f"SELECT {fields} FROM {name}")
                        while batch := stream.fetchmany(256):
                            write.executemany(f"INSERT INTO {name} ({fields}) VALUES ({placeholders})", batch)
                require(scalar(write, f"SELECT COUNT(*) FROM {name}") == rows)
                counts[table] = rows
            if not generation:
                write.execute("UPDATE celestia_staging_target SET consumed_at=CURRENT_TIMESTAMP "
                              "WHERE target_id=%s AND consumed_at IS NULL", (target_id,))
                require(write.rowcount == 1)
            if mirror:
                write.execute("UPDATE celestia_staging_mirror SET generation=generation+1, policy_id=%s,"
                              " refreshed_at=CURRENT_TIMESTAMP WHERE target_id=%s AND generation=%s",
                              (fingerprint, target_id, generation))
                require(write.rowcount == 1)
            write.execute("COMMIT")
        except Exception:
            write.execute("ROLLBACK")
            raise
    return counts


def run(cmd, *, extra=None, **kw):
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C", **(extra or {})}
    return subprocess.run(cmd, check=True, timeout=3600, stderr=subprocess.DEVNULL,
                          env=env, **kw)


def dump(cfg, work, stream):
    db = cfg["source"]
    check_socket(cfg["driver"], db)
    password = secret(db["password_file"])
    # Open only anonymous handles. A killed worker must not leave a readable
    # SQL file or database password behind in the spool directory.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", dir=work) as auth:
        fd = auth.fileno()
        path = f"/proc/self/fd/{fd}"
        if cfg["driver"] == "postgresql":
            escaped = password.replace("\\", "\\\\").replace(":", "\\:")
            auth.write(f"*:*:*:*:{escaped}\n")
            auth.seek(0)
            env = dict(PGPASSFILE=path, PGCONNECT_TIMEOUT="10",
                       PGOPTIONS="-c default_transaction_read_only=on")
            if "socket" not in db:
                env.update(PGSSLMODE="verify-full", PGGSSENCMODE="disable", PGSSLROOTCERT=db["ca"])
            run(["pg_dump", "--no-password", "--format=custom", "--lock-wait-timeout=10000",
                 "-h", db.get("host") or db["socket"], "-p", str(db["port"]),
                 "-U", db["user"], db["database"]], stdout=stream, extra=env, pass_fds=(fd,))
        else:
            with closing(connect(cfg["driver"], db)) as conn, conn.cursor() as cursor:
                require(scalar(cursor, "SELECT COUNT(*) FROM information_schema.tables "
                               "WHERE table_schema=DATABASE() AND table_type='BASE TABLE' "
                               "AND ENGINE <> 'InnoDB'") == 0)
            escaped = password.replace("\\", "\\\\").replace('"', '\\"')
            auth.write('[client]\npassword="' + escaped + '"\n')
            auth.seek(0)
            if "socket" in db:
                address = ["--protocol=socket", "--skip-ssl", "--socket=" + db["socket"]]
            else:
                address = ["--protocol=tcp", "--host=" + db["host"], "--port=" + str(db["port"]),
                           "--ssl", "--ssl-verify-server-cert", "--ssl-ca=" + db["ca"]]
            run(["mariadb-dump", "--defaults-file=" + path, "--user=" + db["user"],
                 *address, "--single-transaction", "--quick", "--hex-blob", "--triggers",
                 "--routines", "--events", "--skip-add-drop-table", db["database"]],
                stdout=stream, pass_fds=(fd,))
    if cfg["driver"] == "postgresql":
        stream.seek(0)
        run(["pg_restore", "--list"], stdin=stream, stdout=subprocess.DEVNULL)


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def restic(cfg, which, args, **io):
    vault = cfg[which]
    encryption_key = secret(vault["key_file"])
    flags = ["restic", "--no-cache", "--password-file", vault["key_file"]]
    extra = {}
    if which == "local":
        repo = Path(vault["repository"])
        run(["mountpoint", "-q", str(repo.parent)])
        require(repo.parent != Path("/") and repo.resolve(strict=True) == repo
                and repo.stat().st_dev != Path(cfg["work_dir"]).stat().st_dev)
        flags.extend(["--repo", str(repo)])
    else:
        url = vault["url"]
        https(url)
        flags.extend(["--repo", "rest:" + url, "--cacert", vault["ca"]])
        extra.update(RESTIC_REST_USERNAME=identifier(vault["user"]),
                     RESTIC_REST_PASSWORD=secret(vault["password_file"]))
        require(extra["RESTIC_REST_PASSWORD"] != encryption_key)
    return run([*flags, *args], extra=extra, **io)


def retrieve(cfg, which, record, stream):
    snapshot = record["copies"][which]
    require(re.fullmatch("[0-9a-f]{64}", snapshot))
    require(record["name"] in ("database.dump", "database.sql"))
    restic(cfg, which, ["dump", snapshot, "/" + record["name"]], stdout=stream)


def identity(cfg):
    # Replacing a server or vault invalidates its old freshness marker.
    source = cfg["source"]
    values = [cfg["driver"], source["database"], source.get("host") or source["socket"],
              source["port"], cfg["local"]["repository"], cfg["offsite"]["url"]]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def backup(cfg, directory):
    started = int(time.time())
    with tempfile.TemporaryDirectory(dir=directory) as tmp, tempfile.TemporaryFile(dir=directory) as source:
        work = Path(tmp)
        dump(cfg, work, source)
        size = source.seek(0, os.SEEK_END)
        require(size > 0)
        source.seek(0)
        name = "database.dump" if cfg["driver"] == "postgresql" else "database.sql"
        record = {"version": 1, "profile": identity(cfg), "name": name, "database": cfg["source"]["database"],
                  "driver": cfg["driver"], "started": started,
                  "sha256": hashlib.file_digest(source, "sha256").hexdigest(), "copies": {}}
        failed, keys = [], set()
        for which in ("local", "offsite"):
            try:
                # Missing credentials for one vault must not skip the other one.
                key = secret(cfg[which]["key_file"])
                require(key not in keys)
                keys.add(key)
                source.seek(0)
                log = restic(cfg, which, ["backup", "--json", "--stdin", "--stdin-filename", name,
                             "--tag", record["database"]], stdin=source, stdout=subprocess.PIPE)
                summary = json.loads(log.stdout.splitlines()[-1])
                require(summary["message_type"] == "summary" and summary["total_bytes_processed"] == size)
                record["copies"][which] = summary["snapshot_id"]
                with tempfile.TemporaryFile(dir=directory) as target:
                    retrieve(cfg, which, record, target)
                    target.seek(0)
                    require(hashlib.file_digest(target, "sha256").hexdigest() == record["sha256"])
            except Exception:
                failed.append(which)
        if failed:
            print("<2>CRITICAL failed copy: " + ",".join(failed), file=sys.stderr)
            raise RuntimeError("unverified copies")
        # Two keys can open the same repository. Check repository identities
        # separately before recording either snapshot as a successful pair.
        probe_vaults(cfg)
        record["verified"] = int(time.time())
        fresh = work / "verified.json"
        fresh.write_text(json.dumps(record) + "\n")
        fresh.replace(directory / "verified.json")
        return record


def notify(cfg, channel, **info):
    dest = https(cfg[channel]["url"])
    ctx = ssl.create_default_context(cafile=cfg[channel]["ca"])
    body = json.dumps(dict(database=identifier(cfg["source"]["database"]), **info))
    with closing(http.client.HTTPSConnection(dest.hostname, dest.port, timeout=8, context=ctx)) as conn:
        conn.request("POST", dest.path, body, {"Content-Type": "application/json",
                     "Authorization": "Bearer " + secret(cfg[channel]["token_file"])})
        require(200 <= conn.getresponse().status < 300)


def alert(cfg, issue):
    print("<2>CRITICAL Celestia data protection: " + issue, file=sys.stderr, flush=True)
    if not cfg:
        return False
    try:
        notify(cfg, "alarm", severity="critical", event=issue)
        return True
    except Exception:
        print("<2>CRITICAL Celestia paging delivery failed", file=sys.stderr, flush=True)
        return False


@contextmanager
def lock(directory, wait=False):
    with (directory / "job.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def verified(cfg, directory, *, historical=False):
    record = json.loads(private(directory / "verified.json").read_text(), object_pairs_hook=distinct)
    require(record["database"] == cfg["source"]["database"] and record["driver"] == cfg["driver"]
            and record["version"] == 1 and record["profile"] == identity(cfg)
            and record["name"] == ("database.dump" if cfg["driver"] == "postgresql" else "database.sql")
            and re.fullmatch("[0-9a-f]{64}", record["sha256"])
            and set(record["copies"]) == {"local", "offsite"}
            and all(re.fullmatch("[0-9a-f]{64}", s) for s in record["copies"].values())
            and type(record["started"]) is int and type(record["verified"]) is int
            and 0 < record["started"] <= record["verified"] <= time.time()
            and (historical or (time.time() - record["started"] < cfg["max_age_seconds"]
                               and not (directory / "backup.failed").exists())))
    return record


@contextmanager
def track_failure(directory, command):
    # A previous success must not turn a failed job green on the next heartbeat.
    if command not in ("backup", "mirror"):
        yield
        return
    marker = directory / (command + ".failed")
    try:
        yield
    except Exception:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            path = Path(tmp) / "failed"
            path.write_text(str(int(time.time())) + "\n")
            path.replace(marker)
        raise
    else:
        marker.unlink(missing_ok=True)


def probe_vaults(cfg, record=None):
    seen = set()
    require(secret(cfg["local"]["key_file"]) != secret(cfg["offsite"]["key_file"]))
    for which in ("local", "offsite"):
        result = restic(cfg, which, ["--no-lock", "cat", "config"], stdout=subprocess.PIPE)
        repo = json.loads(result.stdout)["id"]
        require(re.fullmatch("[0-9a-f]{64}", repo) and repo not in seen)
        seen.add(repo)
        if record:
            snapshot = record["copies"][which]
            result = restic(cfg, which, ["--no-lock", "snapshots", "--json", snapshot], stdout=subprocess.PIPE)
            require([item["id"] for item in json.loads(result.stdout)] == [snapshot])
    return {"repositories": len(seen), "snapshots_checked": bool(record)}


def command(cfg, args):
    validate(cfg)
    if args.command == "plan":
        return {"driver": cfg["driver"], "source": cfg["source"]["database"], "enabled": cfg["enabled"],
                "tables": [t for t, _ in projection(cfg, args.include_users)] if "staging" in cfg else []}
    require(cfg["enabled"])
    if args.command == "alert":
        require(alert(cfg, "service-failed"))
        return {"delivered": True}
    directory = private(cfg["work_dir"], directory=True)
    if args.command == "watch":
        record = verified(cfg, directory)
        replica = cfg.get("staging", {}).get("replication", {})
        if replica.get("enabled"):
            require(not (directory / "mirror.failed").exists())
            applied = json.loads(private(directory / "mirrored.json").read_text(), object_pairs_hook=distinct)
            require(applied["policy"] == policy_id(cfg, applied["include_users"]) and
                    0 <= time.time() - applied["started"] < replica["max_age_seconds"])
        probe_vaults(cfg, record)
        if "heartbeat" in cfg:
            notify(cfg, "heartbeat", event="verified", verified=record["verified"])
        return record
    with lock(directory, wait=args.command in ("backup", "mirror")), track_failure(directory, args.command):
        if args.command == "manifest":
            return manifest(cfg)
        if args.command == "provision":
            require(args.confirm == cfg["source"]["database"])
            require(secret(cfg["local"]["key_file"]) != secret(cfg["offsite"]["key_file"]))
            restic(cfg, args.destination, ["init"], stdout=subprocess.PIPE)
            return {"initialized": args.destination}
        if args.command == "probe":
            return probe_vaults(cfg)
        if args.command == "backup":
            return backup(cfg, directory)
        if args.command == "recover":
            record = verified(cfg, directory, historical=True)
            dest = Path(args.output)
            private(dest.parent, directory=True)
            with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
                recovered = Path(tmp) / "recovered"
                with recovered.open("xb") as stream:
                    retrieve(cfg, args.copy, record, stream)
                require(checksum(recovered) == record["sha256"])
                os.link(recovered, dest)
            return {"sha256": record["sha256"]}
        if args.command == "mirror":
            spec = cfg["staging"]
            require(spec["replication"]["enabled"] and args.target_id == spec["target_id"]
                    and args.mirror_id == spec["replication"]["id"])
            projection(cfg, args.include_users)
            probe_vaults(cfg, verified(cfg, directory))
            result = {"policy": policy_id(cfg, args.include_users), "include_users": args.include_users,
                      "started": int(time.time())}
            result["synced"] = transfer(cfg, args.include_users, mirror=True)
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                receipt = Path(tmp) / "mirrored.json"
                receipt.write_text(json.dumps({k: v for k, v in result.items() if k != "synced"}) + "\n")
                receipt.replace(directory / "mirrored.json")
            return result
        require(args.command == "sync" and args.target_id == cfg["staging"]["target_id"]
                and "replication" not in cfg["staging"])
        verified(cfg, directory)
        return {"synced": transfer(cfg, args.include_users), "include_users": args.include_users}


def main():
    os.umask(0o077)
    for name in list(os.environ):
        if name.startswith(("PG", "MYSQL_", "MARIADB_", "RESTIC_")):
            del os.environ[name]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    actions = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "watch", "alert", "manifest", "probe"):
        actions.add_parser(name)
    provision = actions.add_parser("provision")
    provision.add_argument("--destination", choices=["local", "offsite"], required=True)
    provision.add_argument("--confirm", required=True)
    for name in ("plan", "sync", "mirror"):
        action = actions.add_parser(name)
        action.add_argument("--include-users", action="store_true")
        if name != "plan":
            action.add_argument("--target-id", required=True)
        if name == "mirror":
            action.add_argument("--mirror-id", required=True)
    restore = actions.add_parser("recover")
    restore.add_argument("--copy", choices=["local", "offsite"], required=True)
    restore.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cfg = None
    try:
        cfg = json.loads(private(args.config.absolute()).read_text(), object_pairs_hook=distinct)
        print(json.dumps(command(cfg, args)))
    except Exception:
        alert(cfg if args.command not in ("plan", "alert") and cfg and isinstance(cfg, dict)
              and cfg.get("enabled") is True else None, args.command + "-failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
