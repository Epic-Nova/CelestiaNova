"""Integration with an isolated, socket-only test writer and non-admin callers."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import time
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
        self.sql("INSERT INTO gateway_coord.pool(cluster) VALUES ('eu1'),('eu2')")
        for node in ("a", "b", "c", "read", "ops", "unknown"):
            kind = {"ops": "admin", "read": "observer"}.get(node, "voter")
            group = "admin" if kind == "admin" else "node"
            self.sql(f"CREATE ROLE edge_{node} LOGIN IN ROLE gateway_coord_{group}")
            if node != "unknown":
                cap = {"a": 1000, "b": 4000, "c": 2000}.get(node, 0)
                self.sql("INSERT INTO gateway_coord.member VALUES "
                         f"('edge_{node}', 'edge_{node}', 'eu1', '{node}', '{kind}', {cap}, 8192)")

    def sql(self, stmt, role="postgres", ok=True):
        result = subprocess.run(["psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", role],
                                env=self.env, input=stmt, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def poll(self, node):
        return json.loads(self.sql(f"SELECT gateway_coord.poll('eu1','{node}',8000,32768)", "edge_" + node))

    def test_vote_and_fencing(self):
        self.assertIsNone(self.poll("a")["coordinator"])
        self.assertIsNone(self.poll("b")["coordinator"])
        self.assertIsNone(self.poll("read")["coordinator"])
        self.poll("c")
        res = self.poll("b")
        self.assertEqual((res["coordinator"],res["term"],res["needed"]), ("b",1,2))
        self.assertEqual(self.sql("SELECT cpu_milli,ram_mib FROM gateway_coord.ballot "
                                  "WHERE role_id='edge_b'::regrole"), "4000|8192")
        self.assertIsNone(self.poll("read")["policy"])
        self.sql("SELECT gateway_coord.propose('eu1','ops',0,8,64,120)", "edge_ops")
        self.sql("SELECT gateway_coord.propose('eu1','ops',0,8,64,120)", "edge_ops", False)
        self.sql("SELECT gateway_coord.propose('eu1','ops',1,8,7,120)", "edge_ops", False)
        self.sql("SELECT gateway_coord.propose('eu1','ops',1,8,4097,120)", "edge_ops", False)
        self.sql("SELECT gateway_coord.propose('eu1','ops',1,8,64,4)", "edge_ops", False)
        self.sql("SELECT gateway_coord.publish('eu1','a',1,1)", "edge_a", False)
        self.sql("SELECT gateway_coord.publish('eu1','b',2,1)", "edge_b", False)
        self.sql("SELECT gateway_coord.publish('eu1','b',1,1)", "edge_b")
        self.assertEqual(self.poll("read")["policy"], {"schema_version": 1, "cluster": "eu1", "term": 1,
                         "revision": 1, "min_inflight": 8, "max_inflight": 64, "target_ms": 120})
        self.assertEqual(self.sql("SELECT submitted_by FROM gateway_coord.policy"), "edge_ops")
        self.assertEqual(self.sql("SELECT coordinator FROM gateway_coord.publication"), "edge_b")
        self.sql("UPDATE gateway_coord.ballot SET seen='-infinity'")
        self.assertIsNone(self.poll("read")["policy"])
        self.sql("SELECT gateway_coord.publish('eu1','b',1,1)", "edge_b", False)
        self.sql("UPDATE gateway_coord.pool SET deadline='-infinity'")
        self.poll("c")
        self.poll("a")
        replacement = self.poll("c")
        self.assertEqual((replacement["coordinator"], replacement["term"], replacement["policy"]), ("c", 2, None))
        self.sql("SELECT gateway_coord.publish('eu1','b',1,1)", "edge_b", False)
        self.sql("SELECT gateway_coord.publish('eu1','c',2,1)", "edge_c")
        self.assertEqual(self.poll("read")["policy"]["term"], 2)
        self.sql("DELETE FROM gateway_coord.member WHERE node='a'")
        self.assertIsNone(self.poll("read")["policy"])

    def test_access_and_concurrent_votes(self):
        for stmt, login in [
            ("UPDATE gateway_coord.pool SET holder='a'", "edge_a"),
            ("SELECT gateway_coord.poll('eu2','a',1,1)", "edge_a"),
            ("SELECT gateway_coord.poll('eu1','b',1,1)", "edge_a"),
            ("SELECT gateway_coord.poll('eu1','a',1,1)", "edge_unknown"),
            ("SELECT gateway_coord.publish('eu1','read',1,1)", "edge_read"),
            ("SELECT gateway_coord.propose('eu1','a',0,8,64,120)", "edge_a"),
            ("SELECT gateway_coord.poll('eu1','ops',1,1)", "edge_ops"),
            ("SELECT * FROM gateway_coord.ballot", "edge_a"),
        ]:
            self.sql(stmt, login, False)
        self.poll("b")
        with ThreadPoolExecutor(4) as pool:
            votes = list(pool.map(self.poll, ["a", "b", "c", "b", "a", "c"]))
        self.assertEqual({v["coordinator"] for v in votes if v["coordinator"]}, {"b"})
        self.assertEqual(self.poll("b")["term"], 1)
        self.sql("ALTER ROLE edge_a SET default_transaction_read_only TO on")
        self.sql("SELECT gateway_coord.poll('eu1','a',1,1)", "edge_a", False)

    def test_cli_and_atomic_cache(self):
        def command(node, *args, expected=0):
            cfg = self.root / (node + ".json")
            folder = self.root / node
            folder.mkdir(mode=0o700, exist_ok=True)
            cfg.write_text(json.dumps({"cluster": "eu1", "node": node, "user": "edge_" + node,
                            "database": "postgres", "socket": str(self.root),
                            "socket_owner": pwd.getpwuid(os.geteuid()).pw_name,
                            "policy_file": str(folder / "policy.json")}))
            cfg.chmod(0o600)
            result = subprocess.run([sys.executable, "-B", str(SOURCE / "coordinator.py"), str(cfg), *args],
                                    env=self.env, capture_output=True, text=True, timeout=7)
            self.assertEqual(result.returncode, expected, result.stderr)
            return result.stdout
        command("ops", "propose", "--expected", "0", "--min-inflight", "8",
                "--max-inflight", "64", "--target-ms", "120")
        self.poll("a")
        self.poll("b")
        self.poll("c")
        # Use a fixed test capacity ordering independent of the test container's quota.
        self.sql("UPDATE gateway_coord.member SET cpu_cap=1 WHERE node IN ('a','c')")
        command("b", "agent", "--once", expected=2)
        command("a", "agent", "--once", expected=2)
        command("b", "agent", "--once")
        command("read", "agent", "--once")
        cache = self.root / "read" / "policy.json"
        doc = json.loads(cache.read_text())
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
        self.assertEqual(doc["max_inflight"], 64)
        self.assertEqual(json.loads(command("ops", "status"))["policy"], doc)
        self.sql("UPDATE gateway_coord.pool SET deadline='-infinity'")
        command("read", "agent", "--once", expected=2)
        self.assertEqual(json.loads(cache.read_text()), doc)
        from coordinator import accept
        for changes in ({"cluster": "eu2"}, {"revision": 0}, {"term": 0},
                        {"max_inflight": 123}, {"new_key": 1}):
            with self.assertRaises(ValueError):
                accept(cache, "eu1", {**doc, **changes})
        accept(cache, "eu1", {**doc, "term": doc["term"] + 1})
        with self.assertRaises(ValueError):
            accept(cache, "eu1", doc)


if __name__ == "__main__":
    unittest.main()
