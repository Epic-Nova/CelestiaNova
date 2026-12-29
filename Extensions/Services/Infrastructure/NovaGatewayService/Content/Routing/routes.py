"""Publish reviewed Gateway inventories and stage their exact bytes for startup."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit

import psycopg2


def check(condition):
    if not condition:
        raise ValueError()


def distinct(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        check(stat.S_ISREG(info.st_mode) and info.st_uid in (0, os.geteuid())
              and not info.st_mode & 0o022 and info.st_nlink == 1)
        data = stream.read(65537)
        check(0 < len(data) == info.st_size <= 65536)
        return data


def inventory(data, pin):
    # This transfer check never authorizes a target. The Gateway still parses
    # every route for its environment and deployment at startup.
    check(hashlib.sha256(data).hexdigest() == pin)
    doc = json.loads(data.decode("utf-8"), object_pairs_hook=distinct)
    check(type(doc["schema_version"]) is int and doc["schema_version"] == 1)
    check(set(doc) <= {"schema_version", "instances", "local_commands", "shared_routes"})
    json.dumps(doc, allow_nan=False)
    for field in ("instances", "local_commands", "shared_routes"):
        rows = doc[field] if field == "instances" else doc.get(field, [])
        check(isinstance(rows, list) and len(rows) <= 128)
        for row in rows:
            check(isinstance(row, dict) and isinstance(row["service"], str))
            if field == "shared_routes":
                check(all(isinstance(row[key], str) for key in ("hostname", "environment", "deployment")))
            else:
                check(all(isinstance(row[key], str) for key in ("id", "host_id")))
            if field == "local_commands":
                check(len(row) == 4 and row["command_host_id"] == "cmd-" + row["host_id"])
            if field == "instances" and "route" in row:
                route = row["route"]
                check(isinstance(row["probe"], str) and isinstance(route["environment"], str)
                      and isinstance(route["deployment"], str))
                for key in ("upstream", "public_origin"):
                    text = route[key]
                    url = urlsplit(text)
                    check(text.isascii() and text == "https://" + url.netloc and url.hostname
                          and "@" not in text and "\\" not in text and not re.search(r"\s", text)
                          and url.port != 0)


def replace(path, data):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def stage(path, database, revision, pin, data):
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        check(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
        fcntl.flock(directory, fcntl.LOCK_EX)
        guard = path.with_name(path.name + ".revision")
        if guard.exists():
            prior = json.loads(read(guard), object_pairs_hook=distinct)
            check(prior["database"] == database and type(prior["revision"]) is int)
            check(prior["revision"] < revision or
                  (prior["revision"] == revision and prior["sha256"] == pin))
        elif path.exists():
            check(read(path) == data)  # Adopt only an identical pre-existing inventory.
        # Save the high-water mark first. After a crash the exact export can
        # be retried, but an older database snapshot cannot replace the file.
        state = dict(database=database, revision=revision, sha256=pin)
        replace(guard, json.dumps(state).encode())
        os.fsync(directory)
        replace(path, data)
        os.fsync(directory)
    finally:
        os.close(directory)


def run(args):
    db = os.environ["PGDATABASE"]
    host = os.environ["PGHOST"]
    user = os.environ["PGUSER"]
    check(re.fullmatch(r"nova_routing_[a-z0-9]{1,24}", db))
    check(host and "," not in host and not os.getenv("PGSERVICE") and not os.getenv("PGHOSTADDR"))
    check(host.startswith("/") or os.getenv("PGSSLMODE") == "verify-full")
    check(args.path.is_absolute() and args.path.resolve() == args.path)
    check(0 <= args.expected < 2**63 and re.fullmatch("[a-f0-9]{64}", args.sha256))
    publish = args.command == "seed"
    if publish:
        data = read(args.path)
        inventory(data, args.sha256)
    with closing(psycopg2.connect(
            dbname=db, host=host, user=user, connect_timeout=5, target_session_attrs="read-write",
            options="-c search_path=pg_catalog -c statement_timeout=10s -c lock_timeout=5s",
            sslmode="disable" if host.startswith("/") else "verify-full", gssencmode="disable",
    )) as conn, conn, conn.cursor() as cur:
        cur.execute("""SELECT NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
                    AND rolname<>current_database()
                    AND pg_has_role(current_database() || '_publisher','USAGE')=%s
                    AND pg_has_role(current_database() || '_reader','USAGE')=%s
                    FROM pg_roles WHERE rolname=session_user""", (publish, not publish))
        check(cur.fetchone() == (True,))
        if publish:
            cur.execute("SELECT gateway_routing.publish(%s,%s,%s)", (args.expected, args.sha256, data))
            revision, = cur.fetchone()
        else:
            cur.execute("SELECT revision,digest,payload FROM gateway_routing.latest()")
            row = cur.fetchone()
            check(row and row[:2] == (args.expected, args.sha256))
            revision, _, raw = row
            data = bytes(raw)
            inventory(data, args.sha256)
    if not publish:
        stage(args.path, db, revision, args.sha256, data)
    print(json.dumps(dict(database=db, revision=revision, sha256=args.sha256)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["seed", "export"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--expected", type=int, required=True)
    parser.add_argument("--sha256", required=True)
    try:
        run(parser.parse_args())
    except psycopg2.Error as exc:
        sys.exit("Routing database rejected operation (SQLSTATE " + (exc.pgcode or "connection") + ")")
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, OSError):
        sys.exit("Check the trusted inventory, pin, revision, account, connection and private file paths")
