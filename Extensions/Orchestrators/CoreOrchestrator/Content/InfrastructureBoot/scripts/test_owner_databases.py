"""Offline tests. Never call systemd, nftables, containers or a live database."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import owner_databases as owner


class OwnerDatabases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.etc = Path(temp.name) / "etc"
        self.base = self.etc / "celestia-owner"
        self.db = self.base / "db"
        self.keyforge = self.base / "keyforge"
        self.pg_dir = self.etc / "postgresql/15/main"
        for path in (self.pg_dir / "conf.d", self.etc / "mysql/mariadb.conf.d",
                     self.etc / "systemd/system", self.db, self.keyforge):
            path.mkdir(mode=0o700, parents=True)
        self.base.chmod(0o700)
        (self.pg_dir / "postgresql.conf").touch()
        self.calls = []
        self.markers = {}
        self.sql = owner._migrations()

    def fake(self, *args, data="", optional=False):
        self.calls.append((args, data))
        if args[0] == "ip":
            return f"1: br-cn-data inet {owner.HOST}/24 scope global"
        if args[0] == "mariadb":
            return "1"
        if args[0] == "runuser":
            if "SELECT CASE WHEN datdba" in data:
                db = re.search("datname='(nova_\\w+)'", data)[1]
                return self.markers.get(db, "")
            if marker := re.search("COMMENT ON DATABASE (nova_\\w+) IS '([^']+)';", data):
                self.markers[marker[1]] = marker[2]
            return "t"
        if args[0] in ("nft", "systemctl"):
            return ""
        self.fail("Unexpected subprocess")

    def apply(self):
        # Exercise the complete call graph with fake daemons and an isolated /etc.
        with mock.patch.object(owner, "_run", self.fake), \
                mock.patch.object(owner, "_tls", return_value=("test certificate", "test key")), \
                mock.patch.object(owner.grp, "getgrnam", return_value=mock.Mock(gr_gid=os.getegid())), \
                mock.patch.object(owner.os, "fchown"):
            owner._apply(self.base, self.sql)

    def env(self, name):
        return dict(line.split("=", 1) for line in (self.db / (name + ".env")).read_text().splitlines())

    def seed(self, name, contents):
        path = self.keyforge / name
        path.write_text(contents)
        path.chmod(0o600)
        return path

    def test_fresh_replay_and_privileges(self):
        secret = secrets.token_hex(32)
        self.seed("keyforge_postgresql-dns-owner-reader", secret)
        self.apply()
        self.assertEqual(self.env("coredns")["PGPASSWORD"], secret)
        self.assertEqual(self.env("coredns")["PGSSLMODE"], "verify-full")
        self.assertEqual(self.env("gateway")["COORD_PGDATABASE"], "nova_coordination")
        self.assertEqual(self.env("auth-api")["DB_CONNECTION"], "AuthConnection")
        self.assertEqual(self.env("auth-api")["AUTH_MYSQL_ATTR_SSL_CA"], owner.CLIENT_CA)
        self.assertEqual(self.env("auth-api")["RESTRICTIONS_DB_DATABASE"], "Restrictions")
        self.assertEqual(self.env("novaverse")["STATUS_DB_SSL_CA"], owner.CLIENT_CA)
        self.assertEqual(self.env("novaverse")["DB_CONNECTION"], "mysql")
        self.assertEqual(self.env("celestia")["DNS_PGUSER"], "nova_dns_writer")
        self.assertEqual(self.env("celestia")["PGDATABASE"], "nova_mesh")
        self.assertEqual(self.env("stalwart")["PGDATABASE"], "nova_stalwart")
        snapshot = {p: p.read_bytes() for p in self.db.glob("*.env")}
        self.assertEqual(len(snapshot), 12)
        self.assertTrue(all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in snapshot))
        passwords = [v for path in snapshot for k, v in self.env(path.stem).items() if k.endswith("PASSWORD")]
        self.assertEqual(len(set(passwords)), 18)
        for args, _ in self.calls:
            self.assertFalse(any(value in str(args) for value in passwords))
        commands = "\n".join(sql for _, sql in self.calls)
        self.assertIn("GRANT SELECT, INSERT, UPDATE, DELETE ON Auth.* TO 'cn_auth'@'172.30.240.10'", commands)
        self.assertNotRegex(commands, r"GRANT .*CREATE.* TO 'cn_auth'@")
        self.assertIn("REFERENCES, CREATE TEMPORARY TABLES ON Auth.* TO 'cn_auth_ddl'@", commands)
        self.assertIn("GRANT UPDATE (revision, zones, rendered) ON dns.catalog TO", commands)
        self.assertIn("INSERT INTO dns.catalog", commands)
        self.assertIn("IN ROLE gateway_coord_node;", commands)
        self.assertNotIn("IN ROLE gateway_coord_admin;", commands)
        self.assertEqual(set(self.markers), set(owner.CONTROL))
        self.calls.clear()
        self.apply()
        self.assertEqual(snapshot, {p: p.read_bytes() for p in snapshot})
        self.assertFalse(any("restart" in args for args, _ in self.calls))
        self.assertFalse(any("INSERT INTO gateway_coord.pool" in sql for _, sql in self.calls))
        self.assertFalse(any("CREATE DATABASE nova_mesh" in sql for _, sql in self.calls))

    def test_bridge_guard_is_scoped_and_persistent(self):
        self.apply()
        rules = (self.base / "db-guard.nft").read_text()
        self.assertNotIn("flush ruleset", rules)
        self.assertIn('iifname "br-cn-data"', rules)
        self.assertIn("tcp dport { 3306, 5432 } drop", rules)
        self.assertIn("172.30.240.10, 172.30.240.11, 172.30.240.12, 172.30.240.13", rules)
        self.assertIn("172.30.240.14, 172.30.240.15, 172.30.240.16, 172.30.240.17", rules)
        hba = (self.pg_dir / "celestia-owner.hba").read_text()
        self.assertIn("hostssl nova_dns nova_dns_reader 172.30.240.15/32 scram-sha-256", hba)
        self.assertIn("hostssl nova_dns nova_dns_writer 172.30.240.16/32 scram-sha-256", hba)
        self.assertNotIn("nova_dns_writer 172.30.240.15", hba)
        self.assertIn("host all all 0.0.0.0/0 reject", hba)
        self.assertNotIn("trust", hba)
        units = self.etc / "systemd/system"
        for service in ("mariadb.service", "postgresql@15-main.service"):
            config = (units / (service + ".d") / "90-celestia-owner.conf").read_text()
            self.assertIn("Requires=celestia-owner-db-guard.service", config)
            self.assertIn("After=celestia-owner-db-guard.service", config)
        self.assertIn("After=docker.service", (units / "celestia-owner-db-guard.service").read_text())
        config = (self.etc / "mysql/mariadb.conf.d/99-celestia-owner.cnf").read_text()
        self.assertIn("require-secure-transport=ON", config)
        self.assertIn("explicit-defaults-for-timestamp=ON", config.splitlines())
        self.assertIn("bind-address=172.30.240.1\n", config)

    def test_missing_bridge_or_ambiguous_cluster_fails_before_start(self):
        with mock.patch.object(owner, "_run", return_value="172.30.240.2/24") as run:
            with self.assertRaisesRegex(RuntimeError, "bridge"):
                owner._services(self.etc, ("cert", "key"))
            self.assertEqual(run.call_count, 1)
        second = self.etc / "postgresql/14/main"
        second.mkdir(parents=True)
        (second / "postgresql.conf").touch()
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            self.apply()
        self.assertEqual(self.calls, [])

    def test_unmanaged_database_cannot_be_adopted(self):
        self.markers["nova_mesh"] = "unmanaged"
        with self.assertRaisesRegex(RuntimeError, "Foreign"):
            self.apply()
        self.assertEqual(list(self.db.glob("*.env")), [])

    def test_mariadb_rejects_legacy_timestamp_defaults(self):
        with mock.patch.object(owner, "_maria", side_effect=["1", "0"]) as sql:
            with self.assertRaisesRegex(RuntimeError, "explicit timestamp"):
                owner._mariadb(self.base, {}, "fixture")
            self.assertIn("@@explicit_defaults_for_timestamp", sql.call_args.args[0])

    def test_mariadb_prevents_unrelated_schema_adoption(self):
        with mock.patch.object(owner, "_maria", side_effect=["1", "1", "0"]):
            with self.assertRaisesRegex(RuntimeError, "existing MariaDB"):
                self.apply()
        self.assertFalse((self.db / ".mariadb-scope").exists())
        self.assertEqual(list(self.db.glob("*.env")), [])

    def test_jammy_unit_name_and_resume_interrupted_control_install(self):
        self.pg_dir.parent.rename(self.etc / "postgresql/14")
        _, digest = owner._credentials(self.base)
        db = "nova_mesh"
        token = owner.hashlib.sha256((self.sql[db] + owner.CONTROL[db][2] + digest).encode()).hexdigest()
        self.markers[db] = "celestia-owner/v1/" + token + "/pending"
        self.apply()
        self.assertTrue((self.etc / "systemd/system/postgresql@14-main.service.d").is_dir())
        self.assertFalse(any("CREATE DATABASE nova_mesh" in sql for _, sql in self.calls))
        self.assertTrue(any("INSERT INTO mesh_lease.member" in sql for _, sql in self.calls))
        self.assertEqual(self.markers[db], "celestia-owner/v1/" + token)

    def test_missing_credential_and_preseed_change_are_rejected(self):
        self.apply()
        path = self.seed("cn_registry", secrets.token_hex(32))
        with self.assertRaisesRegex(RuntimeError, "Conflicting"):
            self.apply()
        path.unlink()
        (self.db / ".secret-cn_registry").unlink()
        with self.assertRaisesRegex(RuntimeError, "Missing credentials"):
            self.apply()

    def test_permission_and_injection_checks(self):
        path = self.seed("cn_auth", "x" * 40 + "';bad")
        with self.assertRaisesRegex(RuntimeError, "Invalid database"):
            self.apply()
        path.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "private"):
            self.apply()
        path.unlink()
        path.symlink_to(self.seed("other", secrets.token_hex(32)))
        with self.assertRaises(OSError):
            self.apply()
        self.assertEqual(self.calls, [])

    def test_reused_keyforge_secret_is_refused(self):
        shared = secrets.token_hex(32)
        for role in ("cn_auth", "cn_restrictions"):
            self.seed(role, shared)
        with self.assertRaisesRegex(RuntimeError, "own password"):
            self.apply()
        self.assertFalse(self.calls)

    def test_payload_contains_offline_sql_and_no_operator_values(self):
        value = secrets.token_hex(32)
        self.seed("cn_auth", value)
        payload = owner.install_payload()
        compile(payload, "<stdin>", "exec")
        self.assertNotIn(value, payload)
        self.assertIn("CREATE TABLE gateway_coord.member", payload)
        self.assertIn("CREATE TABLE mesh_lease.member", payload)
        self.assertIn("CREATE TABLE gateway_workload.record", payload)

    def test_subprocess_never_inherits_secrets_or_leaks_diagnostics(self):
        secret = secrets.token_hex(32)
        terminal = StringIO()
        failure = subprocess.CompletedProcess(["mariadb"], 1, secret, secret)
        with mock.patch.dict(os.environ, {"PASSWORD": secret}), \
                mock.patch.object(subprocess, "run", return_value=failure) as call, \
                redirect_stdout(terminal), redirect_stderr(terminal):
            with self.assertRaises(RuntimeError) as error:
                owner._maria(secret)
        self.assertNotIn(secret, str(error.exception) + terminal.getvalue())
        self.assertNotIn(secret, repr(call.call_args.args) + repr(call.call_args.kwargs["env"]))
        self.assertIn(secret, call.call_args.kwargs["input"])

    @unittest.skipUnless(shutil.which("openssl"), "Needs local OpenSSL")
    def test_local_tls_and_preseed_validation(self):
        leaf, key = owner._tls(self.base)
        self.assertEqual((leaf, key), owner._tls(self.base))
        ca = (self.db / "db-ca.crt").read_text()
        self.assertNotIn("PRIVATE KEY", ca)
        self.seed("db-ca.crt", ca)
        with self.assertRaisesRegex(RuntimeError, "Incomplete KeyForge"):
            owner._tls(self.base)
        self.seed("db-server.crt", leaf)
        self.seed("db-server.key", key)
        self.assertEqual((leaf, key), owner._tls(self.base))
        self.seed("db-server.key", (self.db / ".tls/db-ca.key").read_text())
        with self.assertRaisesRegex(RuntimeError, "mismatch"):
            owner._tls(self.base)


if __name__ == "__main__":
    unittest.main()
