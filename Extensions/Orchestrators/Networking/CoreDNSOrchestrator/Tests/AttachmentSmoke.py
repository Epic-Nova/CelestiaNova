"""Check the packaged DNS CLI with a loopback Auth contract fixture and MariaDB.

Run python3 AttachmentSmoke.py <package> after docker pull mariadb:11.4.
The adapter models the three AttachableDataController calls used here
(Auth-API feature/server-login, 1744453). It substitutes one authorized
operator and one registered server for the real Laravel access checks.
The database has no network interface or published port.
"""
import contextlib
import http.server
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit


SERVER = "0195076f-504f-74c1-80a8-6351f7c640ea"
TYPE = "dns.zones.test"
PREFIX = "/api/v1/attachable-data/"
IDENTITY = {"AttachedOnIdentifier": SERVER, "AttachedOn": "Server", "AttachedDataType": TYPE}


def docker(*args, stdin=None, check=True):
    return subprocess.run(["docker", *args], input=stdin, text=True, capture_output=True,
                          timeout=90, check=check).stdout.strip()


@contextlib.contextmanager
def database(root):
    vault = root / "mysql"
    vault.mkdir(mode=0o700)
    password = secrets.token_hex(32)
    (vault / "password").write_text(password)
    (vault / "client.cnf").write_text("[client]\nuser=root\npassword=" + password + "\n")
    for path in vault.iterdir():
        path.chmod(0o600)
    container = docker("run", "-d", "--pull", "never", "--network", "none",
                       "-v", f"{vault}:/run/fixture:ro", "-e", "MARIADB_DATABASE=auth_fixture",
                       "-e", "MARIADB_ROOT_PASSWORD_FILE=/run/fixture/password", "mariadb:11.4")

    def query(statement, *values):
        # Bind values as parameters to MariaDB's prepared statements. Only
        # hex digits from input values reach the SQL passed through stdin.
        if values:
            parameters = ", ".join("X'" + value.encode().hex() + "'" for value in values)
            statement = "EXECUTE IMMEDIATE '" + statement.replace("'", "''") + "' USING " + parameters
        return docker("exec", "-i", container, "mariadb", "--defaults-extra-file=/run/fixture/client.cnf",
                      "--protocol=socket", "--batch", "--skip-column-names", "--raw", "auth_fixture",
                      stdin=statement + ";\n")

    try:
        # The temporary server used to initialize the image skips networking.
        for _ in range(90):
            try:
                if query("SELECT @@global.skip_networking") == "0":
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(.5)
        else:
            raise RuntimeError("The isolated MariaDB instance did not start.")
        query("""CREATE TABLE AttachableData (
            AttachableDataName VARCHAR(64) PRIMARY KEY, Definition JSON NOT NULL
        );
        CREATE TABLE AttachedData (
            AttachedOnIdentifier VARCHAR(36), AttachedOn VARCHAR(32), AttachedDataType VARCHAR(64),
            AttachedData LONGTEXT NOT NULL,
            PRIMARY KEY (AttachedOnIdentifier, AttachedOn, AttachedDataType),
            FOREIGN KEY (AttachedDataType) REFERENCES AttachableData(AttachableDataName)
        )""")
        yield query
    finally:
        docker("rm", "-fv", container, check=False)


def adapter(query, token):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, code, **payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            if self.headers.get("Authorization") == "Bearer " + token:
                return True
            self.respond(403)
            return False

        def do_GET(self):
            if not self.authorized():
                return
            url = urlsplit(self.path)
            if url.path != PREFIX + "lookup" or parse_qs(url.query) != {"AttachableDataName": [TYPE]}:
                return self.respond(400)
            definition = query("SELECT Definition FROM AttachableData WHERE AttachableDataName=?", TYPE)
            if not definition:
                return self.respond(404)
            value = query("SELECT AttachedData FROM AttachedData WHERE AttachedDataType=?", TYPE)
            self.respond(200, attachable_data=json.loads(definition),
                         permissions={"can_manage": True, "can_attach": True, "can_update_value": True},
                         attached_data=[dict(IDENTITY, AttachedData=value)] if value else [],
                         temporary_attached_data=[])

        def do_POST(self):
            if not self.authorized():
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 262144 or self.headers.get_content_type() != "application/json":
                return self.respond(400)
            data = json.loads(self.rfile.read(length))
            if self.path == PREFIX + "create-type":
                fields = {"AttachableDataName": TYPE, "AttachableForType": ["Server"],
                          "AuthenticationType": "NoAuthenticationNeeded",
                          "MultiFactorAuthenticationType": "NoMultiFactorAuthenticationNeeded",
                          "ValueMatchType": "NoMatchType", "AccessType": "TrustedApplicationsOnly"}
                if (any(data.get(k) != v for k, v in fields.items()) or
                        "InSettings" not in data.get("AttachmentPossibility", []) or
                        not 1 <= data.get("MaxAllowedCharacters", 128) <= 65535):
                    return self.respond(422)
                data.setdefault("MaxAllowedCharacters", 128)
                for key in ("AttachableForType", "AuthenticationAndOrApprovalOn", "AttachmentPossibility"):
                    if key in data:
                        data[key] = ",".join(data[key])
                query("INSERT INTO AttachableData VALUES (?,?)", TYPE, json.dumps(data))
                return self.respond(201, status="created", attachable_data=data)
            if self.path != PREFIX + "attach":
                return self.respond(404)
            value = data.get("AttachedData")
            definition = query("SELECT Definition FROM AttachableData WHERE AttachableDataName=?", TYPE)
            if (any(data.get(k) != v for k, v in IDENTITY.items()) or not definition or
                    not isinstance(value, str) or not 1 <= len(value) <= json.loads(definition)["MaxAllowedCharacters"]):
                return self.respond(422)
            query("INSERT INTO AttachedData VALUES (?,?,?,?) ON DUPLICATE KEY UPDATE AttachedData=VALUES(AttachedData)",
                  SERVER, "Server", TYPE, value)
            self.respond(201, status="attached", attached_data=data)

    return Handler


def exercise(package, root, query):
    token = secrets.token_urlsafe(32)
    dns = root / "dns"
    dns.mkdir(mode=0o700)
    credentials = root / "credentials"
    credentials.mkdir(mode=0o700)
    binding = root / "binding.json"
    binding.write_text(json.dumps({"serverId": SERVER, "scope": "test", "domains": ["example.test"]}))
    binding.chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CELESTIA_", "KEYFORGE_"))}
    env.update(CELESTIA_LOCAL_TEST_MODE="1", CELESTIA_DNS_BINDING=str(binding),
               CELESTIA_COREDNS_RUNTIME_ROOT=str(dns), CELESTIA_LOG_DIRECTORY=str(root / "logs"),
               CREDENTIALS_DIRECTORY=str(credentials))

    def cli(*args, fail=False):
        result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension",
                                 "corednsorchestrator", "--status-file", root / "status/output.json", *map(str, args)],
                                cwd=package, env=env, capture_output=True, timeout=60, text=True)
        assert token not in result.stdout + result.stderr, "Credential leaked"
        responses = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        assert len(responses) == 1, (args, result.returncode, result.stderr[-250:])
        assert result.returncode == int(fail), (args, responses[0])
        if fail:
            assert responses[0]["status"] == "failed"
        return responses[0]

    def snapshot():
        return json.loads(query("SELECT AttachedData FROM AttachedData WHERE AttachedDataType=?", TYPE))

    seed = {"schema_version": 1, "bindAddress": "127.0.0.1", "listenPort": 10553, "zones": []}
    zones = [{"name": "example.test", "records": [
        {"name": "mail", "type": "A", "value": "192.0.2.42"},
        {"name": "@", "type": "TXT", "value": "operator's zone"}]}]
    plan = root / "plan.json"
    plan.write_text(json.dumps(seed))
    cli("--coredns-apply", plan, "--coredns-expect", 0)

    with http.server.HTTPServer(("127.0.0.1", 0), adapter(query, token)) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        env["CELESTIA_AUTH_API_BASE_URL"] = origin
        session = credentials / "keyforge_dns-attachment-session"
        session.write_text(json.dumps({"origin": origin, "token": token}))
        session.chmod(0o600)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert cli("--coredns-sync", "init")["status"] == "initialized"
            assert cli("--coredns-sync", "show")["generation"] == 0
            plan.write_text(json.dumps(dict(seed, zones=zones)))
            published = cli("--coredns-publish", plan, "--coredns-expect", 0)
            assert published["status"] == "active" and published["generation"] == 1
            expected = {"schema_version": 1, "generation": 1, "zones": zones}
            assert snapshot() == expected
            assert cli("--coredns-sync", "show") == expected
            assert cli("--coredns-sync", "refresh")["status"] == "unchanged"
            active = cli("--coredns-show", "active")
            assert active["revision"] == 2 and active["specification"] == dict(seed, zones=zones)
            assert cli("--coredns-sync", "refresh")["status"] == "unchanged"
            assert cli("--coredns-show", "active") == active

            cli("--coredns-sync", "publish", fail=True)
            cli("--coredns-sync", "init", fail=True)
            cli("--coredns-apply", plan, "--coredns-expect", 2, fail=True)
            cli("--coredns-publish", plan, "--coredns-expect", 0, fail=True)
            unbound = [{"name": "outside.test", "records": []}]
            plan.write_text(json.dumps(dict(seed, zones=unbound)))
            cli("--coredns-publish", plan, "--coredns-expect", 1, fail=True)
            assert snapshot() == expected

            # A new generation changes DNS data without replacing the node's
            # local listener configuration.
            updated = [dict(zones[0], records=zones[0]["records"][:1])]
            incoming = dict(expected, generation=2, zones=updated)
            query("UPDATE AttachedData SET AttachedData=? WHERE AttachedDataType=?", json.dumps(incoming), TYPE)
            refreshed = cli("--coredns-sync", "refresh")
            assert refreshed["status"] == "active" and refreshed["generation"] == 2
            active = cli("--coredns-show", "active")
            assert active["revision"] == 3 and active["specification"] == dict(seed, zones=updated)

            # A different publisher can write an unauthorized zone or malformed
            # value via the generic attachment API. Keep the last good revision.
            for bad in (json.dumps(dict(incoming, generation=3, zones=unbound)),
                        json.dumps(dict(incoming, zones=[])), json.dumps(expected), "{"):
                query("UPDATE AttachedData SET AttachedData=? WHERE AttachedDataType=?", bad, TYPE)
                cli("--coredns-sync", "refresh", fail=True)
                assert cli("--coredns-show", "active") == active
        finally:
            server.shutdown()
            thread.join()

    cli("--coredns-sync", "refresh", fail=True)
    assert cli("--coredns-show", "active") == active
    print("MariaDB attachment round trip, generation checks, domain isolation and outage recovery passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="celestia-attachments-") as directory:
        root = Path(directory).resolve()
        with database(root) as query:
            exercise(Path(sys.argv[1]).resolve(), root, query)
