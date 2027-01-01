"""Loopback mTLS integration, optionally with both installed Celestia extensions."""
from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

KIT = Path(__file__).resolve().parents[1]
INFRA = KIT.parents[1] / "Extensions/Services/Infrastructure"
sys.path.insert(0, str(KIT))
for service in ("NovaFleetRegistryService", "NovaPackageService"):
    sys.path.insert(0, str(INFRA / service / "Content/Runtime"))

import fleet_service
import package_service
from fleet_common import call
from fleet_registry import Registry
from release_server import State
from split_registry import split
from celestia_release import pack
import test_release


def write(path, data):
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    path.chmod(0o600)
    return str(path)


class SplitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tokens = {key + "_token_file": write(self.root / key, secrets.token_hex(32))
                       for key in ("controller", "host", "package", "catalog", "artifact", "upload", "view", "base")}
        self.roles = {"dns": {"package": "net.epicnova.test", "channel": "stable", "update_window": "1h"}}
        self.policy = write(self.root / "policy.json", {
            "controller_token_file": self.tokens["controller_token_file"], "subscribers": ["mirai"],
            "hosts": {"mirai": {"allowed": ["dns"], "initial": [], "token_file": self.tokens["host_token_file"],
                                "package_token_file": self.tokens["package_token_file"]}},
            "roles": {"dns": dict(self.roles["dns"], feature_seconds=7200)}})

    def test_empty_services_follow_policy_without_inventing_assignments_or_releases(self):
        fleet_db = self.root / "fleet/fleet.sqlite"
        package_db = self.root / "packages/packages.sqlite"
        policy = json.loads(Path(self.policy).read_bytes())
        policy["hosts"]["mirai"]["initial"] = ["dns"]
        write(Path(self.policy), policy)
        catalog = write(self.root / "catalog.json", {"roles": self.roles, "subscribers": ["mirai"]})
        for _ in range(2):
            fleet = fleet_service.Fleet(dict(registry="https://127.0.0.1", database=str(fleet_db),
                                             policy=self.policy, **self.tokens))
            self.assertTrue(fleet.view({})["items"][0]["assigned"])
            State(self.root / "storage", package_db, "", "", None, 0)
            releases = package_service.Releases(dict(fleet_registry="https://127.0.0.1",
                                                      database=str(package_db), policy=catalog))
            self.assertIsNone(releases.selected("dns"))
            self.assertEqual(releases.broadcasts(0), [])
        for path, service, tables in (
            (fleet_db, "fleet", {"fleet", "fleet_latest"}),
            (package_db, "packages", {"releases", "nonces", "audit", "fleet_broadcast"}),
        ):
            with closing(sqlite3.connect(path)) as db:
                names = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
                self.assertEqual(names, tables | {"registry_migrations"})
                self.assertEqual(db.execute("SELECT * FROM registry_migrations").fetchall(), [(service, 1)])
                for table in tables:
                    self.assertIsNone(db.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_publisher_first_upgrades_legacy_tables_and_preserves_operator_data(self):
        path = self.root / "legacy.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE fleet(host TEXT, role TEXT, assigned INTEGER, target TEXT, released INTEGER,
                                   report TEXT, PRIMARY KEY(host,role));
                INSERT INTO fleet VALUES('mirai','dns',1,NULL,NULL,'{}');
                CREATE TABLE audit(id INTEGER PRIMARY KEY, at TEXT, actor TEXT, action TEXT, result TEXT);
                INSERT INTO audit VALUES(9,'2025-01-02','operator','release.upload','accepted');
            """)
        registry = Registry(self.policy, path)
        self.assertEqual(registry.broadcasts(0), [])
        with closing(sqlite3.connect(path)) as db, db:
            self.assertEqual(db.execute("SELECT assigned,report,last_notice FROM fleet").fetchone(), (1, "{}", 0))
            self.assertEqual(db.execute("SELECT id,actor,detail FROM audit").fetchone(), (9, "operator", None))
            db.execute("INSERT INTO releases VALUES('net.epicnova.test','1.0.0','stable',?,'2025-01-02')", ("a"*64,))
            db.execute("INSERT INTO nonces VALUES('used','2025-01-02')")
            db.execute("INSERT INTO fleet_broadcast VALUES('dns','net.epicnova.test','stable','1.0.0',12)")
            db.execute("INSERT INTO fleet_latest VALUES('mirai','dns','net.epicnova.test','1.0.0',?)", ("a"*64,))
            db.execute("UPDATE fleet SET last_notice=42")
            original = list(db.iterdump())
        State(self.root, path, "", "", None, 0)
        Registry(self.policy, path)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(list(db.iterdump()), original)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO nonces VALUES('used','2025-01-03')")

    def test_migration_rolls_back_on_invalid_replay_guard_and_rejects_future_version(self):
        path = self.root / "bad.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE nonces(nonce TEXT, used_at TEXT)")
            db.execute("INSERT INTO nonces VALUES('used','2025-01-02')")
            before = list(db.iterdump())
        with self.assertRaisesRegex(ValueError, "nonces"):
            Registry(self.policy, path)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(list(db.iterdump()), before)
        future = self.root / "future.sqlite"
        State(self.root, future, "", "", None, 0)
        with closing(sqlite3.connect(future)) as db, db:
            db.execute("INSERT INTO registry_migrations VALUES('packages',2)")
        with self.assertRaisesRegex(ValueError, "migration history"):
            State(self.root, future, "", "", None, 0)
        with self.assertRaisesRegex(ValueError, "migration history"):
            split(future, Path(self.policy), self.root / "split")
        self.assertFalse((self.root / "split/COMPLETE.json").exists())

    def test_existing_targets_and_private_data_survive_split(self):
        source = self.root / "legacy.sqlite"
        State(self.root, source, "", "", None, 0)
        registry = Registry(self.policy, source)
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("INSERT INTO releases VALUES(?,?,?,?,?)", ("net.epicnova.test", "1.1.0", "stable",
                       "a" * 64, datetime.datetime.now(datetime.timezone.utc).isoformat()))
            db.execute("DROP TABLE registry_migrations")  # old layout
            db.execute("DROP TABLE fleet_latest")
        registry.request("assign", "mirai", "dns", Path(self.tokens["controller_token_file"]).read_text(), {})
        plan = registry.request("plan", "mirai", "dns", Path(self.tokens["host_token_file"]).read_text(), {})
        copy = self.root / "services"
        original = source.read_bytes()
        split(source, Path(self.policy), copy)
        self.assertEqual(source.read_bytes(), original)
        self.assertTrue((copy / "COMPLETE.json").exists())
        self.assertEqual(json.loads((copy / "packages.json").read_bytes()),
                         {"roles": self.roles, "subscribers": ["mirai"]})
        with closing(sqlite3.connect(copy / "fleet.sqlite")) as db, db:
            self.assertEqual(db.execute("SELECT target FROM fleet").fetchone(), (plan["target"],))
            self.assertEqual(db.execute("SELECT version FROM fleet_latest").fetchone(), ("1.1.0",))
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name='releases'").fetchone())
        with closing(sqlite3.connect(copy / "packages.sqlite")) as db, db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name='fleet'").fetchone())
            self.assertEqual(db.execute("SELECT version FROM releases").fetchone(), ("1.1.0",))
        with self.assertRaises(FileExistsError):
            split(source, Path(self.policy), copy)

        # Restarting an old co-hosted publisher used to create an empty
        # fleet_latest table. Its existing targets still need a rollback guard.
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("""CREATE TABLE fleet_latest (
                host TEXT, role TEXT, package TEXT, version TEXT, sha256 TEXT, PRIMARY KEY(host,role))""")
        upgraded = self.root / "upgraded"
        self.assertEqual(split(source, Path(self.policy), upgraded)["fleet_latest"], 1)
        with closing(sqlite3.connect(upgraded / "fleet.sqlite")) as db:
            self.assertEqual(db.execute("SELECT version FROM fleet_latest").fetchone(), ("1.1.0",))

    def test_private_policy_and_bind_required(self):
        cfg = {"registry": "https://127.0.0.1", "database": str(self.root / "fleet.db"), "policy": self.policy,
               "bind": "0.0.0.0", "port": 0, **self.tokens}
        with self.assertRaisesRegex(ValueError, "private network"):
            fleet_service.build(cfg)
        cfg["view_token_file"] = self.tokens["host_token_file"]
        with self.assertRaisesRegex(ValueError, "own credential"):
            fleet_service.build(cfg)
        Path(self.policy).chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private absolute"):
            fleet_service.build(cfg)

    def signed(self):
        keys = self.root / "keys"
        keys.mkdir(mode=0o700)
        gpg = ["gpg", "--no-options", "--homedir", str(keys), "--batch", "--pinentry-mode", "loopback",
               "--passphrase", ""]
        def run(*args):
            return subprocess.check_output(gpg + list(args), stderr=subprocess.DEVNULL, timeout=15)
        run("--quick-generate-key", "Lab <service@example.test>", "ed25519", "sign", "1d")
        self.addCleanup(subprocess.run, ["gpgconf", "--homedir", str(keys), "--kill", "gpg-agent"],
                        stderr=subprocess.DEVNULL)
        fingerprint = next(r.split(":")[9] for r in run("--with-colons", "--list-keys").decode().splitlines()
                           if r.startswith("fpr:"))
        ring = self.root / "keys.gpg"
        ring.write_bytes(run("--export", fingerprint))
        source = self.root / "input"
        (source / "docker").mkdir(parents=True)
        (source / "docker/compose.yml").write_text("services: {}\n")
        deployment = self.root / "deployment.json"
        write(deployment, test_release.ReleaseTests().manifest("1.0.0"))
        bundle = self.root / "sample"
        bundle.mkdir()
        pack(source, deployment, bundle / "package.zip", bundle / "release.json", "stable", "linux-amd64", "1.0.0", 30)
        run("--armor", "--output", str(bundle / "release.asc"), "--detach-sign", str(bundle / "release.json"))
        return {"keyring": str(ring), "fingerprint": fingerprint, "gpgv": shutil.which("gpgv")}

    def start(self, cfg, service, prefix):
        runtime = os.environ.get("NOVA_SPLIT_RUNTIME")
        if not runtime or not os.environ.get("NOVA_SPLIT_DAEMONS"):
            server = service.build(cfg)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
            return
        stop = self.root / (prefix + ".stop")
        args, env = self.command(runtime, cfg, prefix, "serve")
        proc = subprocess.Popen([*args, "--stop-file", str(stop)], cwd=runtime, env=env, stdout=subprocess.DEVNULL)
        def finish():
            stop.touch()
            try:
                self.assertEqual(proc.wait(6), 0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                self.fail("service failed to stop")
        self.addCleanup(finish)
        for _ in range(80):
            if proc.poll() is not None:
                self.fail(f"{prefix} exited without readiness")
            try:
                if call(cfg, f"https://127.0.0.1:{cfg['port']}", "/healthz", mutual=True)["status"] == "ok":
                    return
            except OSError:
                time.sleep(.1)
        self.fail(f"{prefix} failed to bind")

    def command(self, runtime, cfg, prefix, mode):
        name, key = (("novafleetregistryservice", "CELESTIA_FLEET_REGISTRY_CONFIG") if prefix == "fleet"
                     else ("novapackageservice", "CELESTIA_PACKAGE_CONFIG"))
        directory = self.root / (prefix + "-" + mode)
        directory.mkdir(exist_ok=True)
        path = write(directory / "config.json", cfg)
        return ([str(Path(runtime) / "bin/CelestiaNova"), "--service-mode" if mode == "serve" else "--run-once",
                 "--load-extension", name, "--status-file", str(directory / "status.json"), "--" + prefix + "-" + mode],
                {**os.environ, "CELESTIA_LOG_DIRECTORY": str(directory), key: path})

    def admin(self, cfg, prefix, **item):
        runtime = os.environ.get("NOVA_SPLIT_RUNTIME")
        if not runtime:
            return (fleet_service if prefix == "fleet" else package_service).manage(cfg, item)
        args, env = self.command(runtime, cfg, prefix, "admin")
        req = write(self.root / "action.json", {"actions": [item]})
        reply = subprocess.check_output([*args, req], cwd=runtime, env=env, timeout=15)
        return next(json.loads(line) for line in reply.splitlines() if line.startswith(b"{"))

    @unittest.skipUnless(all(shutil.which(x) for x in ("gpg", "gpgv", "openssl")), "requires gpg, gpgv, openssl")
    def test_signed_publish_assignment_scoped_download_and_view(self):
        key = str(self.root / "key.pem")
        cert = str(self.root / "cert.pem")
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1", "-days", "1",
                        "-keyout", key, "-out", cert], check=True, stderr=subprocess.DEVNULL)
        with socket.socket() as a, socket.socket() as b:
            a.bind(("127.0.0.1", 0))
            b.bind(("127.0.0.1", 0))
            fp, pp = a.getsockname()[1], b.getsockname()[1]
        tls = dict(ca_file=cert, cert=cert, key=key)
        packages, fleet = f"https://127.0.0.1:{pp}", f"https://127.0.0.1:{fp}"
        mutual = {**tls, "bind": "127.0.0.1", **{k: self.tokens[k] for k in ("catalog_token_file", "artifact_token_file")}}
        f = dict(mutual, port=fp, database=str(self.root / "fleet.db"), policy=self.policy, registry=packages,
                 view_token_file=self.tokens["view_token_file"])
        p = dict(mutual, port=pp, database=str(self.root / "packages.db"), storage=str(self.root / "archives"),
                 policy=write(self.root / "catalog.json", {"roles": self.roles, "subscribers": ["mirai"]}),
                 fleet_registry=fleet, upload_token_file=self.tokens["upload_token_file"],
                 base_token_file=self.tokens["base_token_file"], **self.signed())
        import hashlib
        identity = hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(cert).read_text())).hexdigest()
        operator = write(self.root / "dev-token", secrets.token_hex(32))
        p.update(promotion_stage="development/testing", promotion_policy=write(self.root/"ladder.json", dict(
            database=str(self.root/"promotions.db"),clients={identity:dict(id="alice",role="developer",
            services=["net.epicnova.test"],stages=["development/testing","development/alpha"],token_file=operator)})))
        self.start(f, fleet_service, "fleet")
        self.start(p, package_service, "package")
        client = {**tls, **self.tokens, "fleet_registry": fleet, "origin": packages, "outbox": str(self.root)}
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            call(tls, fleet, "/healthz")
        result = self.admin(client, "package", operation="publish", bundle="sample")
        self.assertEqual(result["status"], "accepted")
        from nova_promote import submit
        state = submit(dict(client, promotion_token_file=operator),"status","net.epicnova.test","1.0.0",result["sha256"])
        self.assertTrue(state["published"])
        self.assertEqual(state["stage"], "development/testing")
        with self.assertRaises(RuntimeError):
            submit(dict(client, promotion_token_file=operator),"promote","net.epicnova.test","1.0.0",result["sha256"],
                   "development/testing", "b"*64)
        self.assertEqual(self.admin(client, "package", operation="latest", role="dns")["release"]["version"], "1.0.0")
        def request(path, privilege, body=None, destination=fleet, **kwargs):
            return call(tls, destination, path, body, token=self.tokens[privilege + "_token_file"], mutual=True, **kwargs)
        meta = "/v1/fleet/artifact/mirai/dns/v1/releases/net.epicnova.test/1.0.0"
        assign = "/v1/fleet/assign/mirai/dns"
        with self.assertRaisesRegex(RuntimeError, "403"):
            request(assign, "host", {})
        with self.assertRaisesRegex(RuntimeError, "404"):
            request("/v1/releases/net.epicnova.test/1.0.0", "package", destination=packages)
        with self.assertRaisesRegex(RuntimeError, "404"):
            request("/v1/channels/stable/net.epicnova.test/latest", "base", destination=packages)
        with self.assertRaises(RuntimeError):
            request(meta, "package", destination=packages)
        with self.assertRaises(RuntimeError):
            request(assign, "controller", {"expectedTarget": "0"*64})
        self.assertFalse(self.admin(client, "fleet", operation="list")["items"][0]["assigned"])
        self.assertTrue(request(assign, "controller", {})["assigned"])
        plan = request("/v1/fleet/approve/mirai/dns", "controller", {})
        host = request("/v1/fleet/plan/mirai/dns", "host", {})
        self.assertEqual(plan["target"], host["target"])
        self.assertEqual(request(assign, "controller", {"expectedTarget": plan["target"]})["target"], plan["target"])
        with self.assertRaises(RuntimeError):
            request(meta, "host", destination=packages)
        with self.assertRaises(RuntimeError):
            request(meta, "upload", destination=packages)
        self.assertIn("signature", request(meta, "package", destination=packages))
        target = self.root / "result.zip"
        request(meta + "/package", "package", destination=packages, target=target)
        self.assertEqual(target.read_bytes(), (self.root / "sample/package.zip").read_bytes())
        receipt = dict(target=host["target"], active=dict(id="a"*32, version="1.0.0", sha256=host["sha256"]), pending={})
        self.assertTrue(request("/v1/fleet/report/mirai/dns", "host", receipt)["recorded"])
        result = self.admin(client, "fleet", operation="list")
        self.assertTrue(result["items"][0]["confirmed"])
        self.assertEqual(result["items"][0]["activeSha256"], host["sha256"])
        self.assertEqual(result["items"][0]["activeVersion"], "1.0.0")
        self.assertNotIn("token", json.dumps(result))
        with self.assertRaises(RuntimeError):
            request("/v1/fleet/view", "controller", {})
