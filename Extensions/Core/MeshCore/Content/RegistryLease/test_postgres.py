"""Integration with an isolated, socket-only test writer and non-admin callers."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent


@unittest.skipUnless(all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")) and os.geteuid(),
                     "Requires non-root PostgreSQL tools")
class PostgreSQLTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
        self.env.update(PGHOST=str(self.root), PGDATABASE="postgres", PGUSER="postgres")
        data = str(self.root / "data")
        subprocess.run(["initdb", "-U", "postgres", "-D", data, "--auth-local=trust",
                        "--auth-host=reject", "--no-locale", "--no-sync"], env=self.env,
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["pg_ctl", "-D", data, "-l", str(self.root / "log"), "-o",
                        "-h '' -k " + str(self.root) + " -F", "-w", "start"], env=self.env,
                       check=True, stdout=subprocess.DEVNULL)
        self.addCleanup(subprocess.run, ["pg_ctl", "-D", data, "-m", "fast", "-w", "stop"],
                        env=self.env, stdout=subprocess.DEVNULL, check=True)
        self.sql((SOURCE / "install.sql").read_text())
        for role in ("a", "b", "reader", "unknown"):
            self.sql("CREATE ROLE mesh_" + role + " LOGIN IN ROLE mesh_lease_client;")
            if role != "unknown":
                self.sql("INSERT INTO mesh_lease.member VALUES "
                         f"('mesh_{role}', 'mesh_{role}', '{role}', '{role}' != 'reader');")

    def sql(self, stmt, role="postgres", ok=True):
        result = subprocess.run(["psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", role],
                                env=self.env, input=stmt, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def tick(self, name, ok=True, override=None):
        output = self.root / (name + ".json")
        config = self.root / (name + ".cfg")
        settings = {"node": name, "database": "postgres", "user": "mesh_" + name,
                    "socket": str(self.root), "socket_owner": pwd.getpwuid(os.geteuid()).pw_name,
                    "lease_file": str(output), **(override or {})}
        config.write_text(json.dumps(settings))
        config.chmod(0o600)
        result = subprocess.run([sys.executable, "-B", str(SOURCE / "mesh_lease.py"), str(config), "--once"],
                                env=self.env, capture_output=True, text=True, timeout=6)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertEqual(output.exists(), ok)
        if ok:
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            data = json.loads(output.read_text())
            self.assertEqual(set(data), {"primary", "term", "expires_at"})
            return data

    def test_leadership(self):
        self.tick("reader", False)
        self.tick("unknown", False)
        with ThreadPoolExecutor(2) as pool:
            a, b = list(pool.map(self.tick, ["a", "b"]))
        self.assertEqual(a["primary"], b["primary"])
        self.assertEqual((a["term"], b["term"]), (1, 1))
        first = a["primary"]
        second = "a" if first == "b" else "b"
        self.assertEqual(self.tick("reader")["primary"], first)
        locks = self.sql("""BEGIN;
            SELECT mesh_lease.tick();
            SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid()
                AND relation='mesh_lease.authority'::regclass AND mode='RowShareLock';
            ROLLBACK;""", "mesh_reader")
        self.assertEqual(locks.splitlines()[-1], "0")
        self.assertEqual(self.tick(first)["term"], 1)
        self.tick("reader", False, {"node": first})
        self.tick("reader", False, {"socket_owner": "no_such_user"})
        self.sql("UPDATE mesh_lease.authority SET expires_at=0", "mesh_a", ok=False)
        self.sql("UPDATE mesh_lease.authority SET expires_at=0")
        self.assertEqual(self.tick(second)["term"], 2)
        self.assertEqual(self.tick(first)["primary"], second)
        self.sql("ALTER ROLE mesh_reader SET default_transaction_read_only TO on")
        self.tick("reader", False)
        self.sql("UPDATE mesh_lease.authority SET term=1")
        self.tick(first, False)
        self.sql("UPDATE mesh_lease.authority SET term=2, holder='" + first + "'")
        self.tick(second, False)


if __name__ == "__main__":
    unittest.main()
