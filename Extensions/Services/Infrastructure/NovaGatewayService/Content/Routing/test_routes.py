"""Private, socket-only integration with the existing KeyForge database initializer."""
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
EXT = HERE.parents[4]
KEYFORGE = EXT / "Core/KeyForge/Content/PostgreSQL/001-service-database.sql"
EXAMPLE = EXT / "Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/network/gateway-inventory.example.json"
DB = "nova_routing_lab"


@unittest.skipUnless(os.geteuid() and all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")),
                     "Requires non-root PostgreSQL 15+ tools")
class RoutingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH", "PYTHONPATH") if k in os.environ}
        self.env.update(PGHOST=temp.name, PGUSER="postgres", PGDATA=str(self.root / "data"), PGDATABASE=DB)
        subprocess.run(["initdb", "-U", "postgres", "--auth-local=trust", "--auth-host=reject",
                        "--no-locale", "--no-sync", "--wal-segsize=1"], env=self.env, check=True,
                       stdout=subprocess.DEVNULL)
        with (self.root / "data/postgresql.conf").open("a") as settings:
            directory = temp.name.replace("'", "''")
            settings.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{directory}'\n")
        subprocess.run(["pg_ctl", "-l", str(self.root / "log"), "-w", "start"], env=self.env,
                       check=True, stdout=subprocess.DEVNULL)
        self.addCleanup(subprocess.run, ["pg_ctl", "-m", "fast", "-w", "stop"], env=self.env,
                        stdout=subprocess.DEVNULL, check=True)
        self.sql(f"\\set database {DB}\n\\set bundle {secrets.token_hex(32)}\n\\set dns false\n"
                 f"\\set application_password {secrets.token_hex(32)}\n" + KEYFORGE.read_text() + "\nCOMMIT;",
                 database="postgres")
        self.install = (HERE / "001-routing.sql").read_text()
        self.sql(self.install)
        self.sql(f"CREATE ROLE writer LOGIN IN ROLE {DB}_publisher; CREATE ROLE reader LOGIN IN ROLE {DB}_reader;")

    def sql(self, sql, login="postgres", database=DB, ok=True):
        result = subprocess.run(["psql", "-XwqAt", "-v", "ON_ERROR_STOP=1", "-U", login, "-d", database],
                                env=self.env, input=sql, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def routes(self, action, path, revision, digest, login=None, ok=True):
        login = login or ("writer" if action == "seed" else "reader")
        result = subprocess.run([sys.executable, "-B", HERE / "routes.py", action, path,
                                 "--expected", str(revision), "--sha256", digest],
                                env=dict(self.env, PGUSER=login), text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        if ok:
            return json.loads(result.stdout)["revision"]

    def test_seed_export_replay_isolation_and_rollback(self):
        path = self.root / "approved.json"
        output = self.root / "instances.json"
        data = EXAMPLE.read_bytes()
        path.write_bytes(data)
        pin = sha256(data).hexdigest()
        self.assertEqual(self.sql("SELECT count(*) FROM gateway_routing.manifest"), "0")
        self.routes("seed", path, 0, "0"*64, ok=False)
        self.routes("seed", path, 0, pin, login="reader", ok=False)
        self.assertEqual(self.routes("seed", path, 0, pin), 1)
        self.sql(self.install)
        self.assertEqual(self.routes("seed", path, 0, pin), 1)
        self.sql("SELECT * FROM gateway_routing.manifest", "reader", ok=False)
        self.sql("DELETE FROM gateway_routing.manifest", "writer", ok=False)
        self.assertEqual(self.sql("SELECT has_function_privilege('gateway_routing.publish(bigint,text,bytea)',"
                                  "'EXECUTE')", "reader"), "f")
        self.sql("SELECT * FROM gateway_routing.latest()", "writer", ok=False)
        self.routes("export", output, 1, "0"*64, ok=False)
        self.assertFalse(output.exists())
        self.routes("export", output, 1, pin)
        self.assertEqual(output.read_bytes(), data)
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
        for invalid in (b'{"instances":[],"schema_version":1,"instances":[]}',
                        data.replace(b"https://auth-replica", b"http://auth-replica")):
            path.write_bytes(invalid)
            self.routes("seed", path, 1, sha256(invalid).hexdigest(), ok=False)
        updated = data.replace(b"Auth API 2", b"Secondary API")
        path.write_bytes(updated)
        pin2 = sha256(updated).hexdigest()
        self.routes("seed", path, 0, pin2, ok=False)
        self.assertEqual(self.routes("seed", path, 1, pin2), 2)
        path.write_bytes(data)
        self.routes("seed", path, 2, pin, ok=False)
        self.routes("export", output, 1, pin, ok=False)
        self.assertEqual(output.read_bytes(), data)
        self.routes("export", output, 2, pin2)
        self.routes("export", output, 2, pin2)
        # Simulate a database restore to revision 1 by the DBA.
        self.sql("DELETE FROM gateway_routing.manifest WHERE revision=2")
        self.routes("export", output, 1, pin, ok=False)
        self.assertEqual(output.read_bytes(), updated)


if __name__ == "__main__":
    unittest.main()
