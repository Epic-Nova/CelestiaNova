"""Transactional store and offline cutover tests on a socket-only PostgreSQL cluster."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
LIMIT = 9007199254740991


@unittest.skipUnless(os.geteuid() and all(shutil.which(x) for x in ("initdb", "pg_ctl", "psql")),
                     "Requires non-root PostgreSQL 15+ tools")
class WorkloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
        cls.env.update(PGHOST=str(cls.root), PGDATABASE="postgres", PGUSER="postgres",
                       PGDATA=str(cls.root / "data"))
        subprocess.run(["initdb", "-U", "postgres", "--auth-local=trust", "--auth-host=reject",
                        "--no-locale", "--no-sync", "--wal-segsize=1"],
                       env=cls.env, check=True, stdout=subprocess.DEVNULL)
        with (cls.root / "data/postgresql.conf").open("a") as settings:
            directory = str(cls.root).replace("\\", "\\\\").replace("'", "''")
            settings.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{directory}'\n")
        subprocess.run(["pg_ctl", "-l", str(cls.root / "log"), "-w", "start"],
                       env=cls.env, check=True, stdout=subprocess.DEVNULL)
        cls.addClassCleanup(subprocess.run, ["pg_ctl", "-m", "fast", "-w", "stop"],
                            env=cls.env, stdout=subprocess.DEVNULL, check=True)
        setup = (HERE / "install.sql").read_text() + """
        CREATE ROLE gw_a LOGIN IN ROLE gateway_workload_node;
        CREATE ROLE gw_b LOGIN IN ROLE gateway_workload_node;
        CREATE ROLE gw_dev LOGIN IN ROLE gateway_workload_node;
        CREATE ROLE unregistered LOGIN IN ROLE gateway_workload_node;
        CREATE ROLE outsider LOGIN;
        INSERT INTO gateway_workload.member VALUES ('gw_a','gw_a','live'),
            ('gw_b','gw_b','live'),('gw_dev','gw_dev','dev');
        """
        subprocess.run(["psql", "-Xwq", "-v", "ON_ERROR_STOP=1"], input=setup,
                       env=cls.env, check=True, text=True)

    def sql(self, stmt, role="postgres", ok=True):
        result = subprocess.run(["psql", "-XwqAt", "-v", "ON_ERROR_STOP=1", "-U", role],
                                env=self.env, input=stmt, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def apply(self, shard, values="NULL,NULL,NULL", role="gw_a"):
        return json.loads(self.sql(f"SELECT gateway_workload.apply('live','{shard}',{values})", role))

    def test_isolation(self):
        ready = "SELECT gateway_workload.ready('live')"
        self.assertEqual(self.sql(ready, "gw_a"), "t")
        for role in ("gw_dev", "unregistered", "outsider"):
            self.sql(ready, role, False)
            self.sql("SELECT gateway_workload.apply('live','s',0,1,1)", role, False)
        for stmt in ("SELECT * FROM gateway_workload.member", "DELETE FROM gateway_workload.record",
                     "INSERT INTO gateway_workload.record VALUES ('live','s',1,1,1)",
                     "BEGIN READ ONLY; " + ready, "BEGIN ISOLATION LEVEL REPEATABLE READ; " + ready):
            self.sql(stmt, "gw_b", False)
        self.sql("CREATE ROLE stale LOGIN IN ROLE gateway_workload_node; "
                 "INSERT INTO gateway_workload.member VALUES ('stale','stale','live'); "
                 "DROP ROLE stale; CREATE ROLE stale LOGIN IN ROLE gateway_workload_node")
        self.sql(ready, "stale", False)

    def test_values(self):
        self.assertEqual(self.apply("a"), {"revision": 0, "configuration": None})
        self.assertEqual(self.apply("a", "1,5,8"), {"error": "revision_conflict", "current_revision": 0})
        first = {"revision": 1, "configuration": {"cpu_millicores": 5, "memory_bytes": 8}}
        self.assertEqual(self.apply("a", "0,5,8"), first)
        self.assertEqual(self.apply("a", "1,5,8", "gw_b"), first)
        self.assertEqual(self.apply("a", "0,5,8"), {"error": "revision_conflict", "current_revision": 1})
        self.assertEqual(self.apply("a", "1,6,8")["revision"], 2)
        self.assertEqual(self.apply("a", role="gw_b")["configuration"]["cpu_millicores"], 6)
        for shard in ("", "a" * 256, "a/b", "_a", "bad\n"):
            self.sql(f"SELECT gateway_workload.apply('live','{shard}',NULL,NULL,NULL)", "gw_a", False)
        for args in ("0,NULL,NULL", "NULL,1,1", "0,1,NULL", "0,0,1", "-1,1,1",
                     f"0,{LIMIT+1},1", f"0,1,{LIMIT+1}", f"{LIMIT+1},1,1"):
            self.sql(f"SELECT gateway_workload.apply('live','bad',{args})", "gw_b", False)
        self.sql(f"INSERT INTO gateway_workload.record VALUES ('live','max',{LIMIT},1,1)")
        self.assertEqual(self.apply("max", f"{LIMIT},2,1"), {"error": "revision_exhausted"})
        self.assertEqual(self.apply("max", f"{LIMIT},1,1")["revision"], LIMIT)

    def test_concurrent_commands(self):
        for revision in range(3):
            def write(i):
                return self.apply("race", f"{revision},{i+1},{revision+1}", ["gw_a", "gw_b"][i % 2])
            with ThreadPoolExecutor(8) as clients:
                results = list(clients.map(write, range(8)))
            winner = self.apply("race", role="gw_b")
            self.assertEqual(winner["revision"], revision + 1)
            self.assertEqual(results.count(winner), 1)
            self.assertEqual(results.count({"error": "revision_conflict", "current_revision": revision+1}), 7)

    def test_offline_import(self):
        source = self.root / "frozen"
        source.mkdir(mode=0o700)
        names = ["abc:1", "test.2"]
        manifest = self.root / "shards.json"
        manifest.write_text(json.dumps(names))
        a, b = [source / (sha256(n.encode()).hexdigest()+".json") for n in names]
        valid = '{"revision":42,"configuration":{"cpu_millicores":500.0,"memory_bytes":1024}}'

        def run(*options, ok=True, cluster="dev"):
            result = subprocess.run([sys.executable, "-B", str(HERE / "import_state.py"),
                                     cluster, str(source), str(manifest), *options],
                                    env=self.env, text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)

        a.write_text(valid)
        run("--apply", ok=False)  # missing file
        b.symlink_to(a)
        run("--apply", ok=False)
        b.unlink()
        for bad in (valid.replace("42", "1.5"), valid.replace("42", "true"),
                    valid.replace("42", '42,"revision":43')):
            b.write_text(bad)
            run("--apply", ok=False)
        b.write_text(valid)
        run()
        run("--verify", ok=False)
        run("--apply", cluster="unknown", ok=False)
        run("--apply")
        run("--verify")
        run("--apply", ok=False)
        self.assertEqual(self.sql("SELECT count(*) FROM gateway_workload.record WHERE cluster='dev'"), "2")
        changed = json.loads(self.sql("SELECT gateway_workload.apply('dev','abc:1',42,1,1)", "gw_dev"))
        self.assertEqual(changed["revision"], 43)
        run("--verify", ok=False)
        run("--apply", ok=False)
        self.assertEqual(self.sql("SELECT revision FROM gateway_workload.record "
                                  "WHERE cluster='dev' AND shard='abc:1'"), "43")


if __name__ == "__main__":
    unittest.main()
