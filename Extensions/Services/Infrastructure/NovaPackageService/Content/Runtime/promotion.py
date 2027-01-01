"""One immutable service release per transition. Identity comes from the mTLS listener."""

import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
import time
from contextlib import closing

from celestia_release import SAFE_ID, SAFE_VERSION
from fleet_common import secret
from private_service import check_tokens, private_config

STAGES = (
    "development/testing",
    "development/alpha",
    "development/beta",
    "development/release",
    "staging/testing",
    "staging/alpha",
    "staging/beta",
    "staging/release",
    "production/canary",
    "production/release",
)
# These are authenticated CI evidence requirements, not checkboxes submitted by the uploader.
ADDITIONS = (
    ("unit", "signed-artifact"),
    ("integration", "migrations"),
    ("api-contract", "dependency-scan"),
    ("reproducible-build",),
    ("clean-install", "regression"),
    ("cross-service", "permissions"),
    ("load", "restore"),
    ("rollback", "acceptance"),
    ("canary-health",),
    (),
)
HEX = re.compile("[0-9a-f]{64}")
FIELDS = {"action", "service", "version", "sha256", "stage"}


def require(ok):
    if not ok:
        raise PermissionError("Promotion policy denied")


def migrate(db):
    # The promotion DB is shared only by the co-located private stage registries.
    db.execute("""CREATE TABLE IF NOT EXISTS candidates(
        service TEXT NOT NULL, version TEXT NOT NULL, sha TEXT NOT NULL, uploader TEXT NOT NULL,
        stage INTEGER NOT NULL, entered INTEGER NOT NULL, published INTEGER, approver TEXT,
        PRIMARY KEY(service,version), UNIQUE(service,sha))""")
    db.execute("""CREATE TABLE IF NOT EXISTS promotion_events(
        seq INTEGER PRIMARY KEY, service TEXT NOT NULL, version TEXT NOT NULL, sha TEXT NOT NULL,
        step INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, stamp INTEGER NOT NULL,
        proof TEXT, passed INTEGER, detail TEXT)""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS promotion_log ON promotion_events(service,version,step,seq)"
    )


def write_event(
    db, scope, identity, step, actor, action, now, proof=None, passed=None, detail=None
):
    db.execute(
        "INSERT INTO "
        + scope
        + """promotion_events
        (service,version,sha,step,actor,action,stamp,proof,passed,detail)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (*identity, step, actor, action, now, proof, passed, detail),
    )


def required(step):
    return [key for group in ADDITIONS[: step + 1] for key in group]


def identity_of(data):
    service, version, sha = (data[k] for k in ("service", "version", "sha256"))
    require(
        SAFE_ID.fullmatch(service)
        and SAFE_VERSION.fullmatch(version)
        and HEX.fullmatch(sha)
    )
    return service, version, sha


class Ladder:
    def __init__(self, path, stage):
        self.path = path
        self.step = STAGES.index(stage)
        cfg = private_config(path)
        self.database = Path(cfg["database"])
        require(self.database.is_absolute() and not self.database.is_symlink())
        check_tokens([client["token_file"] for client in cfg["clients"].values()])
        with closing(sqlite3.connect(self.database)) as db, db:
            migrate(db)

    def principal(self, peer, token=None):
        client = private_config(self.path)["clients"][hashlib.sha256(peer).hexdigest()]
        require(re.fullmatch("[a-z0-9][a-z0-9.-]{0,95}", client["id"]))
        if token is not None:
            require(hmac.compare_digest(token, secret(client["token_file"])))
        return client

    def publication(self, db, peer, manifest):
        """Called inside the signed registry upload transaction, before moving the validated ZIP."""
        actor = self.principal(peer)
        identity = identity_of(
            dict(
                service=manifest["packageId"],
                version=manifest["version"],
                sha256=manifest["package"]["sha256"],
            )
        )
        step = self.step
        require(identity[0] in actor["services"] and STAGES[step] in actor["stages"])
        require(
            actor["role"]
            in (("developer", "trusted-developer") if step == 0 else ("publisher",))
        )
        now = int(time.time())
        db.execute("ATTACH DATABASE ? AS gate", (str(self.database),))
        if step == 0:
            db.execute(
                "INSERT INTO gate.candidates VALUES (?,?,?,?,0,?,NULL,NULL)",
                (*identity, actor["id"], now),
            )
        cursor = db.execute(
            """UPDATE gate.candidates SET published=? WHERE service=? AND version=? AND sha=?
                 AND stage=? AND published IS NULL AND (stage<9 OR (approver IS NOT NULL AND approver!=uploader))""",
            (now, *identity, step),
        )
        require(cursor.rowcount == 1)
        write_event(db, "gate.", identity, step, actor["id"], "published", now)

    def request(self, peer, token, data):
        actor = self.principal(peer, token)
        if data.get("action") == "intake":
            require(
                set(data) == {"action", "service"}
                and data["service"] in actor["services"]
            )
            require(
                self.step == 0
                and STAGES[0] in actor["stages"]
                and actor["role"] in ("developer", "trusted-developer")
            )
            return dict(stage=STAGES[0], service=data["service"])
        identity = identity_of(data)
        require(identity[0] in actor["services"])
        now = int(time.time())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT stage,uploader,published,approver FROM candidates
                    WHERE service=? AND version=? AND sha=?""",
                identity,
            ).fetchone()
            require(row)
            step, uploader, published, approver = row
            action = data["action"]
            require(STAGES[step] in actor["stages"])
            if action == "status":
                require(set(data) == FIELDS - {"stage"})
            else:
                require(
                    data["stage"] == STAGES[step] and step < 9 and published is not None
                )
            evidence = db.execute(
                """SELECT stamp,passed,proof FROM promotion_events
                  WHERE service=? AND version=? AND sha=? AND step=? AND action='attest'
                  ORDER BY seq DESC LIMIT 1""",
                (*identity, step),
            ).fetchone()
            fresh = bool(
                evidence
                and evidence[1]
                and 0 <= now - evidence[0] <= (300 if step == 8 else 86400)
            )
            if action == "status":
                return dict(
                    service=identity[0],
                    version=identity[1],
                    sha256=identity[2],
                    stage=STAGES[step],
                    published=published is not None,
                    verified=fresh,
                    required=required(step) if step < 9 else [],
                    next=STAGES[step + 1] if step < 9 else None,
                    approvalRequired=step == 8,
                    approved=approver is not None,
                )
            who = actor["id"]
            if action == "attest":
                require(
                    set(data) == FIELDS | {"proof", "checks"}
                    and HEX.fullmatch(data["proof"])
                )
                require(
                    actor["role"] == ("monitor" if step == 8 else "ci")
                    and who != uploader
                )
                checks = data["checks"]
                require(
                    isinstance(checks, dict)
                    and set(checks) == set(required(step))
                    and all(type(v) is bool for v in checks.values())
                )
                passed = all(checks.values())
                if step == 8 and passed:
                    # Do not accept a freshly started canary as healthy.
                    require(now - published >= 300)
                write_event(
                    db,
                    "",
                    identity,
                    step,
                    who,
                    action,
                    now,
                    data["proof"],
                    int(passed),
                    json.dumps(checks, sort_keys=True),
                )
                return dict(verified=passed, stage=STAGES[step])
            require(
                fresh
                and set(data) == FIELDS | {"proof"}
                and data["proof"] == evidence[2]
            )
            if step == 8:
                require(
                    action == "approve"
                    and actor["role"] == "release-manager"
                    and who != uploader
                )
                approver = who
            else:
                require(
                    action == "promote"
                    and (
                        actor["role"] == "release-manager"
                        or (
                            step < 3
                            and who == uploader
                            and actor["role"] in ("developer", "trusted-developer")
                        )
                    )
                )
            require(STAGES[step + 1] in actor["stages"])
            db.execute(
                """UPDATE candidates SET stage=stage+1,entered=?,published=NULL,approver=?
                WHERE service=? AND version=? AND sha=? AND stage=?""",
                (now, approver, *identity, step),
            )
            write_event(db, "", identity, step, who, action, now, evidence[2])
            return dict(service=identity[0], stage=STAGES[step + 1], published=False)
