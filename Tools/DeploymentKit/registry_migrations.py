"""Forward-only SQLite migrations for separate or co-hosted registries."""
from contextlib import closing
from pathlib import Path
import sqlite3


# Only fields with a safe default may be added to populated legacy tables.
# The offline splitter uses the same list when it reads older databases.
LEGACY_OPTIONAL = {
    "fleet": {"assigned": "INTEGER DEFAULT 0", "target": "TEXT", "released": "INTEGER",
              "report": "TEXT", "last_notice": "INTEGER DEFAULT 0"},
    "audit": {"package_id": "TEXT", "version": "TEXT", "detail": "TEXT"},
}


def _add_missing(db, table):
    present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, definition in LEGACY_OPTIONAL[table].items():
        if name not in present:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _fleet_v1(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fleet (
        host TEXT, role TEXT, assigned INTEGER DEFAULT 0, target TEXT, released INTEGER,
        report TEXT, last_notice INTEGER DEFAULT 0, PRIMARY KEY(host,role))""")
    _add_missing(db, "fleet")
    db.execute("""CREATE TABLE IF NOT EXISTS fleet_latest (
        host TEXT, role TEXT, package TEXT, version TEXT, sha256 TEXT, PRIMARY KEY(host,role))""")


def _packages_v1(db):
    db.execute("""CREATE TABLE IF NOT EXISTS nonces (
        nonce TEXT PRIMARY KEY, used_at TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS releases (
        package_id TEXT NOT NULL, version TEXT NOT NULL, channel TEXT NOT NULL,
        sha256 TEXT NOT NULL, accepted_at TEXT NOT NULL, PRIMARY KEY(package_id,version))""")
    db.execute("""CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
        package_id TEXT, version TEXT, result TEXT NOT NULL, detail TEXT)""")
    _add_missing(db, "audit")
    db.execute("""CREATE TABLE IF NOT EXISTS fleet_broadcast (
        role TEXT, package TEXT, channel TEXT, version TEXT, sent INTEGER,
        PRIMARY KEY(role,package,channel))""")


# Each service can initialize its own database. The compatibility publisher
# also needs releases when it starts before the co-hosted upload server.
_MIGRATIONS = {"fleet": (_fleet_v1,), "packages": (_packages_v1,)}
_REQUIRED = {
    "fleet": {
        "fleet": (("host", "role"), "assigned target released report last_notice"),
        "fleet_latest": (("host", "role"), "package version sha256"),
    },
    "packages": {
        "nonces": (("nonce",), "used_at"),
        "releases": (("package_id", "version"), "channel sha256 accepted_at"),
        "audit": (("id",), "at actor action package_id version result detail"),
        "fleet_broadcast": (("role", "package", "channel"), "version sent"),
    },
}


def current_version(db, service):
    versions = [row[0] for row in db.execute(
        "SELECT version FROM registry_migrations WHERE service=? ORDER BY version", (service,))]
    if len(versions) > len(_MIGRATIONS[service]) or versions != list(range(1, len(versions) + 1)):
        raise ValueError(f"Unsupported migration history for {service}")
    return len(versions)


def migrate(database, *services):
    """Adopt unversioned databases and commit all pending steps atomically."""
    Path(database).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS registry_migrations (
            service TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(service,version))""")
        for service in services:
            applied = current_version(db, service)
            for version, step in enumerate(_MIGRATIONS[service], start=1):
                if version > applied:
                    step(db)
                    db.execute("INSERT INTO registry_migrations(service,version) VALUES(?,?)", (service, version))

            # Never stamp an incompatible unversioned table as migrated or
            # accept a damaged registry (e.g. nonces without a replay guard).
            for table, (primary_key, fields) in _REQUIRED[service].items():
                columns = list(db.execute(f"PRAGMA table_info({table})"))
                key = tuple(row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5])
                if key != primary_key or not set(fields.split()) <= {row[1] for row in columns}:
                    raise ValueError(f"Incompatible registry table {table}")
