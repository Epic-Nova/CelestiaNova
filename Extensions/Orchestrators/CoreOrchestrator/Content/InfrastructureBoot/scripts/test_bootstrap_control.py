"""Fresh install, replay, isolation and actual runtime calls on socket-only PostgreSQL."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest

import psycopg2

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "bootstrap_control.py"
EXAMPLE = HERE.parent / "deploy/control-databases.example.json"


@unittest.skipUnless(os.geteuid() and shutil.which("initdb") and shutil.which("pg_ctl"),
                     "Requires non-root PostgreSQL 15+ tools")
class BootstrapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH", "PYTHONPATH") if k in os.environ}
        cls.env.update(PGHOST=str(cls.root), PGUSER="postgres", PGDATA=str(cls.root / "data"))
        subprocess.run(["initdb", "-U", "postgres", "--auth-local=trust", "--auth-host=reject",
                        "--no-locale", "--no-sync", "--wal-segsize=1"],
                       env=cls.env, check=True, stdout=subprocess.DEVNULL)
        with (cls.root / "data/postgresql.conf").open("a") as settings:
            directory = str(cls.root).replace("'", "''")
            settings.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{directory}'\n")
        # Only the test DBA may connect without a password inside the private directory.
        (cls.root / "data/pg_hba.conf").write_text(
            "local all postgres trust\nlocal all all scram-sha-256\n")
        subprocess.run(["pg_ctl", "-l", str(cls.root / "log"), "-w", "start"],
                       env=cls.env, check=True, stdout=subprocess.DEVNULL)
        cls.addClassCleanup(subprocess.run, ["pg_ctl", "-m", "fast", "-w", "stop"],
                            env=cls.env, stdout=subprocess.DEVNULL, check=True)
        cls.credentials = cls.root / "creds"
        cls.credentials.mkdir(mode=0o700)

    def plan(self, scope):
        plan = json.loads(EXAMPLE.read_text().replace("lab", scope))
        for key in ("mesh", "coordination", "workload"):
            for m in plan[key]["members"]:
                file = self.credentials / ("keyforge_postgresql-control-" + m["login"])
                file.write_text(secrets.token_urlsafe(40))
                file.chmod(0o600)
        return plan

    def execute(self, plan, ok=True, apply=True):
        manifest = self.root / "plan.json"
        manifest.write_text(json.dumps(plan))
        args = [sys.executable, "-B", SCRIPT, manifest]
        if apply:
            args += ["--apply", "--credentials", self.credentials]
        result = subprocess.run(args, env=self.env, text=True, capture_output=True, timeout=30)
        for file in self.credentials.glob("keyforge_*"):
            self.assertTrue(file.read_text() not in result.stdout + result.stderr)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout + result.stderr

    def query(self, db, sql, login="postgres"):
        password = None if login == "postgres" else (self.credentials / ("keyforge_postgresql-control-" + login)).read_text()
        conn = psycopg2.connect(dbname=db, host=str(self.root), user=login, password=password)
        try:
            with conn, conn.cursor() as cur:
                cur.execute(sql)
                if cur.description:
                    return cur.fetchone()[0]
        finally:
            conn.close()

    def test_election_replay_and_isolation(self):
        plan = self.plan("blue")
        plan["workload"]["records"] = [dict(shard="api", cpu_millicores=100, memory_bytes=1024)]
        self.execute(plan, apply=False)
        request = json.loads(subprocess.check_output([sys.executable, "-B", SCRIPT,
            self.root / "plan.json", "--keyforge-request", "blue"], env=self.env))
        self.assertEqual(request["service"], "control")
        self.assertEqual(request["logins"], sorted(m["login"] for name in ("mesh","coordination","workload")
                                                  for m in plan[name]["members"]))
        self.assertFalse(self.query("postgres", "SELECT EXISTS(SELECT FROM pg_database WHERE datname='nova_blue_mesh')"))
        self.assertEqual(self.execute(plan).count("v1 installed"), 3)
        mesh, coord, work = [plan[c]["database"] for c in ("mesh", "coordination", "workload")]
        self.assertEqual(self.query(mesh, "SELECT mesh_lease.tick()", "blue_mesh_a")["term"], 1)
        self.assertEqual(self.query(mesh, "SELECT mesh_lease.tick()", "blue_mesh_host")["primary"], "celestia-a")
        for letter in "abcb":
            state = self.query(coord, f"SELECT gateway_coord.poll('blue','edge-{letter}',4000,8192)",
                               "blue_vote_" + letter)
        self.assertEqual(state["coordinator"], "edge-b")
        self.assertIsNone(state["policy"])
        self.assertEqual(state["requested"], 1)
        live = self.query(coord, "SELECT gateway_coord.publish('blue','edge-b',1,1)", "blue_vote_b")
        self.assertEqual(live["policy"]["target_ms"], 120)
        self.query(coord, "SELECT gateway_coord.propose('blue','ops',1,5,12,100)", "blue_ops")
        self.query(coord, "SELECT gateway_coord.publish('blue','edge-b',1,2)", "blue_vote_b")
        read = "SELECT gateway_workload.apply('blue','api',NULL,NULL,NULL)"
        self.assertEqual(self.query(work, read, "blue_work_a")["revision"], 1)
        self.query(work, "SELECT gateway_workload.apply('blue','api',1,200,2048)", "blue_work_a")
        self.assertEqual(self.execute(plan).count("already installed"), 3)
        self.assertEqual(self.query(work, read, "blue_work_b")["revision"], 2)
        self.assertEqual(self.query(mesh, "SELECT mesh_lease.tick()", "blue_mesh_a")["term"], 1)
        state = self.query(coord, "SELECT gateway_coord.status('blue','edge-a')", "blue_vote_a")
        self.assertEqual(state["policy"]["revision"], 2)
        self.assertEqual(state["policy"]["max_inflight"], 12)
        with self.assertRaises(psycopg2.OperationalError):
            self.query(work, "SELECT 1", "blue_ops")
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            self.query(work, "SELECT * FROM gateway_workload.record", "blue_work_b")
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            self.query(coord, "SELECT gateway_coord.propose('blue','edge-a',2,5,8,90)", "blue_vote_a")
        # Isolated deployment on the same writer. Groups are shared, CONNECT is not.
        green = self.plan("green")
        self.execute(green)
        other = green["workload"]["database"]
        with self.assertRaises(psycopg2.OperationalError):
            self.query(other, "SELECT 1", "blue_work_a")
        empty = self.query(other, "SELECT gateway_workload.apply('green','api',NULL,NULL,NULL)", "green_work_a")
        self.assertEqual(empty, {"revision": 0, "configuration": None})

    @unittest.skipUnless(os.getenv("CELESTIA_TEST_RUNTIME"), "Set CELESTIA_TEST_RUNTIME for the KeyForge binary")
    def test_installed_keyforge(self):
        package = Path(os.environ["CELESTIA_TEST_RUNTIME"]).resolve()
        seeds = self.root / "seeds"
        runtime = self.root / "runtime"
        for directory in (seeds, runtime):
            directory.mkdir(mode=0o700)
        request = self.root / "keyforge.json"
        request.write_bytes(subprocess.check_output([sys.executable, "-B", SCRIPT,
            EXAMPLE, "--keyforge-request", "lab"], env=self.env))
        request.chmod(0o600)
        env = dict(self.env, KEYFORGE_SEED_ROOT=str(seeds), CELESTIA_RUNTIME_ROOT=str(runtime),
                   CELESTIA_LOG_DIRECTORY=str(self.root / "logs"),
                   LD_LIBRARY_PATH=f"{package}/Binaries:{package}/lib")
        self.credentials = seeds / "control-lab"
        for attempt in ("installed", "already installed"):
            result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
                                     "--status-file", self.root / "status", "--keyforge-seed", request],
                                    env=env, cwd=package, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0)
            for item in self.credentials.glob("keyforge_*"):
                self.assertTrue(item.read_bytes() not in result.stdout + result.stderr)
            self.assertIn("v1 " + attempt, self.execute(json.loads(EXAMPLE.read_text())))
            self.assertTrue(self.query("nova_lab_workload", "SELECT gateway_workload.ready('lab')", "lab_work_a"))

    def test_bad_inputs_before_writes(self):
        plan = self.plan("bad")
        plan["coordination"]["policy"]["min_inflight"] = 100
        self.execute(plan, ok=False)
        plan["coordination"]["policy"]["min_inflight"] = 8
        (self.credentials / "keyforge_postgresql-control-bad_ops").chmod(0o644)
        self.assertIn("Unsafe credential", self.execute(plan, ok=False))
        self.assertFalse(self.query("postgres", "SELECT EXISTS (SELECT FROM pg_database WHERE datname='nova_bad_mesh')"))

    def test_rollback_and_unmanaged_database(self):
        plan = self.plan("conflict")
        plan = dict(version=1, mesh=plan["mesh"])
        db = plan["mesh"]["database"]
        self.query("postgres", "CREATE ROLE conflict_mesh_b NOLOGIN")
        self.execute(plan, ok=False)
        self.assertIsNone(self.query(db, "SELECT to_regnamespace('mesh_lease')"))
        self.assertFalse(self.query("postgres", "SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='conflict_mesh_a')"))
        self.query("postgres", "ALTER ROLE conflict_mesh_b RENAME TO preexisting_account")
        self.execute(plan)
        self.query(db, "UPDATE celestia_boot.migration SET checksum='changed'")
        self.assertIn("Changed migration", self.execute(plan, ok=False))
        plan["mesh"]["database"] = "nova_unmanaged"
        conn = psycopg2.connect(dbname="postgres", host=str(self.root), user="postgres")
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("CREATE DATABASE nova_unmanaged CONNECTION LIMIT 0")
                cur.execute("GRANT CONNECT ON DATABASE nova_unmanaged TO preexisting_account")
        finally:
            conn.close()
        self.assertIn("Unmanaged database", self.execute(plan, ok=False))

    def test_removed_member_is_never_reseeded(self):
        plan = self.plan("drift")
        plan = dict(version=1, mesh=plan["mesh"])
        self.execute(plan)
        db = plan["mesh"]["database"]
        self.query(db, "DELETE FROM mesh_lease.member WHERE login='drift_mesh_b'")
        self.execute(plan)
        self.assertEqual(self.query(db, "SELECT count(*) FROM mesh_lease.member"), 2)
        plan["mesh"]["members"][2]["candidate"] = True
        self.assertIn("Changed migration", self.execute(plan, ok=False))


if __name__ == "__main__":
    unittest.main()
