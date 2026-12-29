#!/usr/bin/env python3
"""Offline, non-destructive split of a DeploymentKit registry into private services."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from fleet_common import digest
from registry_migrations import LEGACY_OPTIONAL, current_version, migrate


def split(source, policy, output):
    # A fresh directory and a completion marker make interrupted runs detectable.
    # No rollback step ever deletes the input, signed archives or operator files.
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    cfg = json.loads(policy.read_bytes())
    catalog = {"roles": {role: {k: spec[k] for k in ("package", "channel", "update_window") if k in spec}
                         for role, spec in cfg["roles"].items()},
               "subscribers": cfg.get("subscribers", [h for h, n in cfg["hosts"].items() if n.get("subscription")])}
    fleet_db, package_db = output / "fleet.sqlite", output / "packages.sqlite"
    for path in (fleet_db, package_db):
        path.touch(mode=0o600, exist_ok=False)
    migrate(fleet_db, "fleet")
    migrate(package_db, "packages")
    # Copy only whitelisted columns into newly created tables. Deleting Fleet
    # from a full copy would still leave sensitive rows in SQLite free pages.
    counts = {}
    with (
        closing(sqlite3.connect(source.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db,
        closing(sqlite3.connect(fleet_db)) as fleet,
        closing(sqlite3.connect(package_db)) as packages,
        db, fleet, packages,
    ):
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN")
        db_names = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "registry_migrations" in db_names:
            for service in ("fleet", "packages"):
                current_version(db, service)  # Reject a split that would downgrade the database.
        for table in ("fleet", "fleet_latest", "releases", "nonces", "audit", "fleet_broadcast"):
            if table not in db_names and table in ("fleet_latest", "fleet_broadcast"):
                continue
            if table not in db_names:
                raise ValueError(f"Missing legacy table {table}")
            target = fleet if table in ("fleet", "fleet_latest") else packages
            fields = [r[1] for r in target.execute(f"PRAGMA table_info({table})")]
            available = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            if set(fields) - available - set(LEGACY_OPTIONAL.get(table, {})):
                raise ValueError(f"Missing required legacy column in {table}")
            selected = [field for field in fields if field in available]
            columns = ",".join(selected)
            rows = db.execute(f"SELECT {columns} FROM {table} ORDER BY rowid")
            placeholders = ",".join("?" for _ in selected)
            target.executemany(f"INSERT INTO {table}({columns}) VALUES({placeholders})", rows)
            counts[table] = target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        # Co-hosted registries may have already created fleet_latest without
        # populating it. Preserve the rollback guard for each missing target.
        for host, role, target in fleet.execute("""
                SELECT host,role,target FROM fleet LEFT JOIN fleet_latest USING(host,role)
                WHERE target IS NOT NULL AND fleet_latest.host IS NULL"""):
            spec = cfg["roles"].get(role)
            if spec is None:
                continue  # historical role outside the active policy
            pkg, channel = spec["package"], spec["channel"]
            for version, sha in db.execute("SELECT version,sha256 FROM releases WHERE package_id=? AND channel=?",
                                           (pkg, channel)):
                if digest([host, role, pkg, channel, version, sha]) == target:
                    fleet.execute("INSERT INTO fleet_latest VALUES (?,?,?,?,?)", (host, role, pkg, version, sha))
                    break
            else:
                raise ValueError(f"Unmatched assigned release for {host}/{role}")
        counts["fleet_latest"] = fleet.execute("SELECT COUNT(*) FROM fleet_latest").fetchone()[0]
        for handle in (fleet, packages):
            if handle.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Database integrity check failed")
    out = output / "packages.json"
    out.touch(mode=0o600, exist_ok=False)
    out.write_text(json.dumps(catalog, indent=2) + "\n")
    (output / "COMPLETE.json").write_text(json.dumps(counts, indent=2) + "\n")
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("policy", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(split(args.source, args.policy, args.output)))
