"""Fleet assignments, durable release clocks and due work."""
from contextlib import closing
import hmac
import json
from pathlib import Path
import sqlite3
import time

from celestia_release import SAFE_ID, ALLOWED_CHANNELS, version_tuple
from fleet_updates import eligible, pending, validate, patch
from fleet_common import SOURCES, name, secret, check_job, digest


class Registry:
    def __init__(self, path, database, catalog=None):
        self.catalog = catalog
        self.path, self.database = Path(path), database
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS fleet (
                    host TEXT, role TEXT, assigned INTEGER DEFAULT 0, target TEXT, released INTEGER,
                    report TEXT, last_notice INTEGER DEFAULT 0, PRIMARY KEY(host,role));
                CREATE TABLE IF NOT EXISTS fleet_latest (
                    host TEXT, role TEXT, package TEXT, version TEXT, sha256 TEXT, PRIMARY KEY(host,role));
            """)
            if catalog is None:
                db.execute("""
                CREATE TABLE IF NOT EXISTS fleet_broadcast (
                    role TEXT, package TEXT, channel TEXT, version TEXT, sent INTEGER,
                    PRIMARY KEY(role,package,channel));
            """)

    def broadcasts(self, now):
        with closing(sqlite3.connect(self.database)) as db, db:
            return list(pending(db, self.config()["roles"], now))

    def sent(self, batch, now):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("INSERT OR REPLACE INTO fleet_broadcast VALUES(?,?,?,?,?)",
                           [(*validate(item), item["version"], now) for item in batch["releases"]])

    def config(self):
        return json.loads(self.path.read_bytes())

    def request(self, action, host, role, bearer, body):
        config = self.config()
        node = config["hosts"][name(host)]
        token = config["controller_token_file"] if action in {"assign", "approve"} else node["token_file"]
        if action not in {"plan", "report", "assign", "approve"} or not hmac.compare_digest(secret(token), bearer):
            raise PermissionError()
        if name(role) not in node["allowed"]:
            raise PermissionError()
        # No network wait while a SQLite write transaction is open.
        release = self.catalog(role, config["roles"][role]) if self.catalog and action != "assign" else None
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if action == "assign":
                db.execute("""INSERT INTO fleet (host,role,assigned) VALUES (?,?,1)
                           ON CONFLICT(host,role) DO UPDATE SET assigned=1,last_notice=0""", (host, role))
                return {"assigned": True}
            plan = self.plan(db, config, host, role, int(time.time()), release)
            if action == "approve":
                # Bind the controller's handoff to a single assigned package revision.
                return {"target": plan["target"]}
            if action == "report":
                current = body["active"]
                if (body["target"] != plan["target"] or current["sha256"] != plan["sha256"]
                        or current["version"] != plan["version"] or len(body["pending"]) > 256):
                    raise ValueError("Stale deployment receipt")
                for old, deadline in body["pending"].items():
                    check_job({"host": host, "role": role, "action": "retire", "old": old})
                    if type(deadline) is not int or old == current["id"]:
                        raise ValueError("Invalid retirement receipt")
                db.execute("UPDATE fleet SET report=? WHERE host=? AND role=?",
                           (json.dumps(body), host, role))
                return {"recorded": True}
            return plan

    def authorize_artifact(self, host, role, package, version, bearer, release=None):
        cfg = self.config()
        token = cfg["hosts"][name(host)]["package_token_file"]
        if not hmac.compare_digest(secret(token), bearer):
            raise PermissionError()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self.catalog:
                # The authenticated package service supplies its current release.
                # This avoids a recursive call into its listener for each download.
                spec = cfg["roles"][role]
                if not release or release["channel"] != spec["channel"] or release["window"] != spec.get("update_window", "1h"):
                    raise PermissionError()
                target = digest([host, role, package, spec["channel"], version, release["sha256"]])
                row = db.execute("SELECT assigned,target FROM fleet WHERE host=? AND role=?", (host, role)).fetchone()
                if (not row or row[1] != target or role not in cfg["hosts"][host]["allowed"] or
                        (not row[0] and role not in cfg["hosts"][host].get("initial", [])) or
                        package != spec["package"]):
                    raise PermissionError()
                return spec.get("DownloadType", "PackageServer")
            plan = self.plan(db, cfg, host, role, int(time.time()))
            if (plan["packageId"], plan["version"]) != (package, version):
                raise PermissionError()
        return plan["DownloadType"]

    def plan(self, db, config, host, role, now, release=None):
        node = config["hosts"][name(host)]
        spec = config["roles"][name(role)]
        pkg, channel = spec["package"], spec["channel"]
        grace = spec["feature_seconds"]
        if (role not in node["allowed"] or not SAFE_ID.fullmatch(pkg) or channel not in ALLOWED_CHANNELS
                or type(grace) is not int or not 300 < grace <= 31536000):
            raise ValueError("Invalid package policy")
        db.execute("INSERT OR IGNORE INTO fleet(host,role) VALUES(?,?)", (host, role))
        assigned, prior, released, _ = db.execute(
            "SELECT assigned,target,released,report FROM fleet WHERE host=? AND role=?", (host, role)).fetchone()
        if not assigned and role not in node.get("initial", []):
            raise PermissionError()
        if self.catalog:
            if not release:
                raise LookupError("No current release")
            row = release
            previous = db.execute("SELECT package,version,sha256 FROM fleet_latest WHERE host=? AND role=?",
                                  (host, role)).fetchone()
            if previous and (previous[0] != pkg or version_tuple(previous[1]) > version_tuple(row[0])
                             or (previous[1] == row[0] and previous[2] != row[1])):
                raise ValueError("Stale or inconsistent release catalog")
            db.execute("INSERT OR REPLACE INTO fleet_latest VALUES (?,?,?,?,?)", (host, role, pkg, *row))
        else:
            row = eligible(db, spec, now)[:2]
        target = digest([host, role, pkg, channel, *row])
        if target != prior:
            released = now
            db.execute("UPDATE fleet SET target=?,released=?,last_notice=0 WHERE host=? AND role=?",
                       (target, released, host, role))
        source = spec.get("DownloadType", "PackageServer")
        if source not in SOURCES:
            raise ValueError("Invalid resource origin")
        extra = {"assetId": spec["asset_ids"][row[0]]} if source == "GitHub" else {}
        return {"host": host, "role": role, "packageId": pkg, "channel": channel, "version": row[0],
                "DownloadType": source, **extra,
                "sha256": row[1], "featureSeconds": grace, "released": released, "target": target}

    def notices(self, now, *, retirement_only=False):
        """Read only host-assigned entries from a mixed release list. Reissue lost hints."""
        config = self.config()
        jobs = []
        # One catalog lookup per role, never per host. Unassigned roles with
        # no published release do not block other retirement notices.
        releases = {role: self.catalog(role, spec) for role, spec in config["roles"].items()} if self.catalog else {}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for host, node in config["hosts"].items():
                assigned = {r[0] for r in db.execute(
                    "SELECT role FROM fleet WHERE host=? AND assigned=1", (host,))}
                for role in sorted((set(node.get("initial", [])) | assigned) & set(node["allowed"])):
                    try:
                        plan = self.plan(db, config, host, role, now, releases.get(role))
                    except (LookupError, ValueError):
                        print(json.dumps({"event": "role-unavailable", "host": host, "role": role}), flush=True)
                        continue
                    data, last = db.execute("SELECT report,last_notice FROM fleet WHERE host=? AND role=?",
                                            (host, role)).fetchone()
                    report = json.loads(data or "{}")
                    changed = report.get("target") != plan["target"]
                    old = report.get("active", {}).get("version")
                    urgent = not old or patch(old, plan["version"])
                    overdue = changed and old and urgent and now >= plan["released"] + 300
                    if overdue:
                        print(json.dumps({"event": "patch-overdue", "host": host, "role": role}), flush=True)
                    if not retirement_only and (not last or now - last >= (30 if changed else 300)):
                        jobs.append({"action": "reconcile", "host": host, "role": role,
                                     "DownloadType": plan["DownloadType"],
                                     "priority": "immediate" if changed else "5m"})
                    if not changed:
                        for previous, deadline in report.get("pending", {}).items():
                            if now >= deadline:
                                jobs.append({"action": "retire", "host": host, "role": role,
                                             "old": previous, "priority": "immediate"})
        return jobs

    def confirmed(self, jobs, now):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("UPDATE fleet SET last_notice=? WHERE host=? AND role=?",
                           [(now, job["host"], job["role"]) for job in jobs if job["action"] == "reconcile"])
