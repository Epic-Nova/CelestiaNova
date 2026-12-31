"""Single-host Plan adapter for the existing dns.catalog schema."""
import json
import os
import re
import subprocess

from dashboard_ops import Conflict
from server_registry import require


def query(statement):
    # No inherited libpq options, service files or other database credentials.
    env = {k: os.environ["DNS_" + k] for k in (
        "PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD", "PGSSLMODE", "PGSSLROOTCERT")}
    require(env["PGHOST"] == "172.30.240.1" and env["PGPORT"] == "5432" and
            env["PGDATABASE"] == "nova_dns" and env["PGUSER"] == "nova_dns_writer" and
            env["PGSSLMODE"] == "verify-full" and env["PGSSLROOTCERT"] == "/run/celestia/db-ca.crt")
    env.update(PGCONNECT_TIMEOUT="3", PGOPTIONS="-c statement_timeout=5000", PATH="/usr/bin:/bin")
    result = subprocess.run(["/usr/bin/psql", "-XwAtq", "-v", "ON_ERROR_STOP=1"], input=statement.encode(),
                            capture_output=True, timeout=10, env=env)
    require(result.returncode == 0 and len(result.stdout) <= 8 * 1024 * 1024)
    return result.stdout.strip()


def read():
    result = json.loads(query("SELECT json_build_object('revision',revision,'zones',zones) "
                              "FROM dns.catalog WHERE singleton;"))
    return dict(revision=result["revision"], specification=dict(schema_version=1, bindAddress="127.0.0.1",
                                                               listenPort=10553, zones=result["zones"]))


def jsonb(value):
    # Only hex characters can enter the statement, including for TXT records.
    raw = json.dumps(value, separators=(",", ":"), allow_nan=False).encode().hex()
    return f"convert_from(decode('{raw}','hex'),'UTF8')::jsonb"


def publish(spec, revision, files):
    require(type(revision) is int and 0 <= revision < 2147483646)
    generation = revision + 1
    rendered = {}
    require(len(files) == len(spec["zones"]))
    for zone in spec["zones"]:
        name = zone["name"].lower().rstrip(".")
        text = files[name + ".zone"]
        # The native --coredns-plan preview always uses serial 1. Change
        # only its SOA serial, keeping validated NS, TXT etc. byte-for-byte.
        header = r"\A(\$ORIGIN " + re.escape(name) + r"\.\n\$TTL [0-9]+\n@ IN SOA \S+ \S+ )1 "
        encoded, n = re.subn(header, lambda m: m[1] + str(generation) + " ", text, count=1)
        require(n == 1 and name not in rendered)
        rendered[name] = encoded
    result = query(f"UPDATE dns.catalog SET zones={jsonb(spec['zones'])},rendered={jsonb(rendered)},"
                   f"revision={generation} WHERE singleton AND revision={revision} RETURNING revision;")
    if result != str(generation).encode():
        raise Conflict
    return dict(revision=generation)
