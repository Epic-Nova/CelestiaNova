"""Install isolated Celestia control databases from a reviewed, credential-free manifest."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys

import psycopg2
from psycopg2.extensions import encrypt_password
from psycopg2.sql import SQL, Identifier

EXT = Path(__file__).resolve().parents[5]
SERVICES = EXT / "Services/Infrastructure"
# Reuse the standalone DBA scripts as the canonical v1 migrations.
MIGRATIONS = {
    "mesh": (EXT / "Core/MeshCore/Content/RegistryLease", "mesh_lease",
             ("owner", "client"), ("member", "authority")),
    "coordination": (SERVICES / "NovaLoadBalancerService/Content/Coordination", "gateway_coord",
                     ("owner", "node", "admin"), ("pool", "member", "ballot", "policy", "publication")),
    "workload": (SERVICES / "NovaGatewayService/Content/Workload", "gateway_workload",
                 ("owner", "node"), ("member", "record")),
}


class Invalid(Exception):
    pass


def require(condition, reason="Invalid control database manifest"):
    if not condition:
        raise Invalid(reason)


def unique_pairs(items):
    result = dict(items)
    require(len(items) == len(result), "Duplicate JSON property")
    return result


def keys(obj, names):
    require(isinstance(obj, dict) and set(obj) == set(names.split()))


def label(value, pattern=r"[a-z0-9][a-z0-9.-]{0,62}"):
    require(isinstance(value, str) and re.fullmatch(pattern, value))


def number(value, lower, upper):
    require(type(value) is int and lower <= value <= upper)
    return value


def validate(plan):
    require(isinstance(plan, dict) and set(plan) <= set(MIGRATIONS) | {"version"} and len(plan) > 1)
    number(plan.get("version"), 1, 1)
    databases, logins = set(), set()
    for component in MIGRATIONS.keys() & plan.keys():
        spec = plan[component]
        keys(spec, {"mesh": "database members", "coordination": "database cluster members policy",
                    "workload": "database cluster members records"}[component])
        name = spec["database"]
        label(name, r"nova_[a-z0-9_]{1,58}")
        require(name not in databases, "Dedicated databases required")
        databases.add(name)
        if component != "mesh":
            label(spec["cluster"])
        if component == "coordination":
            p = spec["policy"]
            keys(p, "min_inflight max_inflight target_ms")
            number(p["max_inflight"], number(p["min_inflight"], 1, 4096), 4096)
            number(p["target_ms"], 5, 60000)
        if component == "workload":
            require(isinstance(spec["records"], list))
            shards = set()
            for row in spec["records"]:
                keys(row, "shard cpu_millicores memory_bytes")
                label(row["shard"], r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}")
                require(row["shard"] not in shards)
                shards.add(row["shard"])
                for key in ("cpu_millicores", "memory_bytes"):
                    number(row[key], 1, 9007199254740991)
        members = spec["members"]
        require(isinstance(members, list) and members)
        nodes = set()
        for m in members:
            require(isinstance(m, dict))
            if component == "mesh":
                keys(m, "login node candidate")
                require(type(m["candidate"]) is bool)
            elif component == "coordination":
                require(m.get("kind") in ("voter", "observer", "admin"))
                voter = m["kind"] == "voter"
                keys(m, "login node kind cpu_cap ram_cap" if voter else "login node kind")
                if voter:
                    number(m["cpu_cap"], 1, 10000000)
                    number(m["ram_cap"], 1, 1000000000)
            else:
                keys(m, "login")
            if component != "workload":
                label(m["node"])
                require(m["node"] not in nodes, "Duplicate node")
                nodes.add(m["node"])
            login = m["login"]
            label(login, r"(?!pg_|mesh_lease_|gateway_coord_|gateway_workload_)[a-z][a-z0-9_]{0,62}")
            require(login not in logins, "Use a separate login per service and member")
            logins.add(login)
        if component == "mesh":
            require(any(m["candidate"] for m in members), "Missing MeshCore candidate")
        if component == "coordination":
            require(any(m["kind"] == "voter" for m in members), "Missing gateway voter")


def migration(component):
    directory, schema, suffixes, _ = MIGRATIONS[component]
    source = (directory / "install.sql").read_text(encoding="utf-8").strip()
    # The outer transaction and cluster-wide roles belong to the installer.
    # Require the known framing before running the remainder verbatim.
    roles = tuple(f"{schema}_{suffix}" for suffix in suffixes)
    _, sep, body = source.partition("\nBEGIN;\n")
    prefix = "".join(f"CREATE ROLE {role} NOLOGIN;\n" for role in roles)
    require(sep and body.startswith(prefix) and body.endswith("\nCOMMIT;"), "Unexpected v1 SQL layout")
    return roles, body[len(prefix):-len("\nCOMMIT;")], sha256(source.encode()).hexdigest()


def credential(folder, name):
    name = "keyforge_postgresql-control-" + name
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(folder / name, flags), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_nlink == 1, "Unsafe credential file")
        data = f.read(1026).removesuffix(b"\n")
    require(re.fullmatch(rb"[!-~]{32,1024}", data), "Expected a unique random password per login")
    return data.decode("ascii")


def connect(database):
    host = os.environ.get("PGHOST", "")
    require(host and "," not in host and not os.getenv("PGSERVICE") and not os.getenv("PGHOSTADDR"),
            "Specify a single PGHOST")
    local = host.startswith("/")
    require(local or os.getenv("PGSSLMODE") == "verify-full", "TCP requires PGSSLMODE=verify-full")
    return psycopg2.connect(dbname=database, host=host, connect_timeout=6,
                            options="-c search_path=pg_catalog -c lock_timeout=5s -c statement_timeout=60s",
                            sslmode="disable" if local else "verify-full", gssencmode="disable",
                            application_name="celestia-bootstrap")


def groups(cur, roles, first):
    for group in roles:
        cur.execute("""SELECT NOT (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR
                    rolreplication OR rolbypassrls) AND NOT EXISTS
                    (SELECT FROM pg_auth_members WHERE member=r.oid OR
                       (roleid=r.oid AND (%s OR admin_option)))
                    FROM pg_roles r WHERE rolname=%s""", (group == roles[0], group))
        state = cur.fetchone()
        if first and state is None:
            cur.execute(SQL("CREATE ROLE {} NOLOGIN").format(Identifier(group)))
        else:
            require(state == (True,), "Missing or privileged PostgreSQL group")


def seed(cur, component, spec, passwords):
    cluster = spec.get("cluster")
    if component == "coordination":
        policy = spec["policy"]
        cur.execute("INSERT INTO gateway_coord.pool(cluster,requested) VALUES (%s,1)", (cluster,))
        cur.execute("""INSERT INTO gateway_coord.policy VALUES
                     (%s,1,session_user,clock_timestamp(),%s,%s,%s)""",
                    (cluster, policy["min_inflight"], policy["max_inflight"], policy["target_ms"]))
    for m in spec["members"]:
        login = m["login"]
        group = {"mesh": "mesh_lease_client", "workload": "gateway_workload_node",
                 "coordination": "gateway_coord_admin" if m.get("kind") == "admin" else "gateway_coord_node"}[component]
        verifier = encrypt_password(passwords[login], login, cur.connection, algorithm="scram-sha-256")
        cur.execute(SQL("CREATE ROLE {} LOGIN PASSWORD %s IN ROLE {}").format(
            Identifier(login), Identifier(group)), (verifier,))
        cur.execute(SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            Identifier(spec["database"]), Identifier(login)))
        if component == "mesh":
            cur.execute("INSERT INTO mesh_lease.member VALUES (%s::regrole,%s,%s,%s)",
                        (login, login, m["node"], m["candidate"]))
        elif component == "coordination":
            cur.execute("INSERT INTO gateway_coord.member VALUES (%s::regrole,%s,%s,%s,%s,%s,%s)",
                        (login, login, cluster, m["node"], m["kind"], m.get("cpu_cap"), m.get("ram_cap")))
        else:
            cur.execute("INSERT INTO gateway_workload.member VALUES (%s::regrole,%s,%s)",
                        (login, login, cluster))
    for record in spec.get("records", []):
        cur.execute("INSERT INTO gateway_workload.record VALUES (%s,%s,1,%s,%s)",
                    (cluster, record["shard"], record["cpu_millicores"], record["memory_bytes"]))


def provision(admin, component, spec, passwords, schema):
    name = spec["database"]
    roles, ddl, checksum = schema
    fingerprint = sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    pending = f"celestia-bootstrap/pending/{component}/{fingerprint}"
    admin.execute("""SELECT datdba=(current_user::regrole)::oid, datconnlimit,
                     shobj_description(oid, 'pg_database'), datacl IS NULL
                     FROM pg_database WHERE datname=%s""", (name,))
    db = admin.fetchone()
    if db is None:
        # A failed first transaction leaves only an empty, DBA-only database.
        admin.execute(SQL("CREATE DATABASE {} TEMPLATE template0 CONNECTION LIMIT 0").format(Identifier(name)))
        admin.execute(SQL("COMMENT ON DATABASE {} IS %s").format(Identifier(name)), (pending,))
    else:
        require(db[0], "Database belongs to another owner")
    with closing(connect(name)) as connection, connection, connection.cursor() as cur:
        cur.execute("SELECT to_regclass('celestia_boot.migration')")
        first = cur.fetchone()[0] is None
        if first:
            cur.execute("""SELECT EXISTS (SELECT FROM pg_namespace
                WHERE nspname NOT IN ('information_schema','public') AND nspname !~ '^pg_')
                OR EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)""")
            require((db is None or db[1:] == (0, pending, True)) and not cur.fetchone()[0],
                    "Unmanaged database, refusing to adopt")
            cur.execute(SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(Identifier(name)))
            cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            groups(cur, roles, True)
            cur.execute(ddl)
            cur.execute("RESET ROLE")
            cur.execute("""CREATE SCHEMA celestia_boot;
                        REVOKE ALL ON SCHEMA celestia_boot FROM PUBLIC;
                        CREATE TABLE celestia_boot.migration (
                            component text NOT NULL, version int PRIMARY KEY,
                            checksum text NOT NULL, seed_hash text NOT NULL,
                            applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
            seed(cur, component, spec, passwords)
            cur.execute("INSERT INTO celestia_boot.migration VALUES (%s,1,%s,%s,DEFAULT)",
                        (component, checksum, fingerprint))
            cur.execute(SQL("COMMENT ON DATABASE {} IS NULL").format(Identifier(name)))
            cur.execute(SQL("ALTER DATABASE {} CONNECTION LIMIT -1").format(Identifier(name)))
        else:
            cur.execute("""SELECT c.relkind='r' AND c.relowner=current_user::regrole
                           AND n.nspowner=c.relowner FROM pg_class c JOIN pg_namespace n
                           ON n.oid=c.relnamespace WHERE c.oid='celestia_boot.migration'::regclass""")
            require(cur.fetchone() == (True,), "Untrusted migration table")
            cur.execute("SELECT component,version,checksum,seed_hash FROM ONLY celestia_boot.migration")
            require(cur.fetchall() == [(component, 1, checksum, fingerprint)],
                    "Changed migration or initial manifest. Preserve the original and use operational commands")
            groups(cur, roles, False)
        _, namespace, _, tables = MIGRATIONS[component]
        cur.execute("""SELECT relname FROM pg_class WHERE relnamespace=%s::regnamespace AND relkind='r'""",
                    (namespace,))
        require(set(tables) <= {row[0] for row in cur}, "Incomplete v1 schema")
    print(f"{component}: {name} v1 " + ("installed" if first else "already installed"))


def run(plan, credentials):
    validate(plan)
    sources = {c: migration(c) for c in MIGRATIONS if c in plan}
    if credentials is None:
        print("Validated v1 manifest and SQL (offline). No changes.")
        return
    require(credentials.is_absolute() and not credentials.is_symlink() and credentials.is_dir()
            and credentials.stat().st_uid == os.geteuid() and not credentials.stat().st_mode & 0o077,
            "Expected private credential directory")
    passwords = {m["login"]: credential(credentials, m["login"])
                 for c in sources for m in plan[c]["members"]}
    require(len(set(passwords.values())) == len(passwords), "Credentials must be unique")
    with closing(connect("postgres")) as connection:
        connection.autocommit = True
        with connection.cursor() as admin:
            admin.execute("""SELECT current_setting('server_version_num')::int >= 150000
                          AND NOT pg_is_in_recovery() AND current_setting('is_superuser')::boolean""")
            require(admin.fetchone()[0], "Requires the PostgreSQL 15+ writer and a local DBA")
            admin.execute("SELECT pg_try_advisory_lock(184636, 1)")
            require(admin.fetchone()[0], "Bootstrap already running")
            for component, source in sources.items():
                provision(admin, component, plan[component], passwords, source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--keyforge-request", metavar="CLUSTER", help="Print seed request without secrets")
    parser.add_argument("--credentials", type=Path, help="Absolute path to the private KeyForge control bundle")
    args = parser.parse_args()
    if args.apply != bool(args.credentials):
        parser.error("--apply and --credentials must be used together")
    try:
        plan = json.loads(args.manifest.read_text(), object_pairs_hook=unique_pairs)
        if args.keyforge_request is not None:
            validate(plan)
            label(args.keyforge_request, "[a-z0-9]{1,24}")
            logins = sorted(m["login"] for c in MIGRATIONS if c in plan for m in plan[c]["members"])
            request = json.dumps(dict(service="control", cluster=args.keyforge_request, logins=logins))
            require(len(request) < 4096, "KeyForge request too large. Separate the services")
            print(request)
            return
        run(plan, args.credentials)
    except Invalid as exc:
        sys.exit(str(exc))
    except psycopg2.Error as exc:
        sys.exit("PostgreSQL bootstrap failed (SQLSTATE " + (exc.pgcode or "connection") + ")")
    except (ValueError, OSError):
        sys.exit("Cannot read manifest, SQL or credentials")


if __name__ == "__main__":
    main()
