#!/usr/bin/env python3
"""Test a packaged NovaStorageService using temporary SQLite state and a trusted loopback verifier."""

import contextlib
import http.client
import http.server
import json
from pathlib import Path
import secrets
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time


APP = "aaaaaaaa-1111-4111-8111-000000000001"
ACCOUNT = "bbbbbbbb-1111-4111-8111-000000000002"
OTHER_ACCOUNT = "bbbbbbbb-1111-4111-8111-000000000003"
SHARD = "storage-fixture"
BEARER = "test.fixture.identifier"
SCOPES = {"storage.objects.read", "storage.objects.write", "storage.spds.grant"}
READ = "/storage/v1/objects/read"
WRITE = "/storage/v1/objects"
GRANT = "/storage/v1/spds/grants"
ITEM_LOOKUP = "/storage/v1/catalog/item-definition"
DEFINITION = {
    "reference": "cdn:Public:Application/" + APP + "/definitions/gear.json",
    "version": "1.0.0", "sha256": "a" * 64,
}


def require(value, message):
    if not value:
        raise RuntimeError(message)


class Verifier(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        require(0 < length <= 2048, "Unexpected verifier request length.")
        call = json.loads(self.rfile.read(length))
        if self.path == "/v1/cdn/resolve":
            require(self.headers.get("Authorization") is None and self.headers.get("X-Infra-Authority") is None,
                    "Storage forwarded a credential to the CDN.")
            environment, deployment = self.server.expected_layer
            require(call == {"reference": DEFINITION["reference"], "version": DEFINITION["version"],
                            "environment": environment, "deployment": deployment},
                    "Storage did not send the configured immutable selection.")
            environment, deployment = self.server.reported_layer or self.server.expected_layer
            self.reply({"schema_version": 1, "reference": call["reference"], "version": call["version"],
                        "visibility": "public", "environment": environment,
                        "deployment": deployment, "sha256": self.server.definition_digest,
                        "size": 78, "content_type": "application/json", "asset_path": "/v1/cdn/assets/" + "a" * 64})
            return
        require(self.path == "/api/v1/internal/workload/verify", "Wrong verifier route.")
        require(self.headers.get("X-Infra-Authority") == self.server.credential, "Wrong verifier credential.")
        require(set(call) == {"shard_id", "capability", "application_id", "account_id"}, "Unexpected verifier fields.")
        token = self.headers.get("Authorization") == "Bearer " + BEARER and call["capability"] in SCOPES
        profile = call["shard_id"] == SHARD and call["application_id"] == APP and call["account_id"] == ACCOUNT
        self.server.scopes.add(call["capability"])
        allowed = token and profile
        # A server can answer 200 and still deny. The listener must check
        # both independently asserted booleans on that response, too.
        self.reply({"allowed": allowed, "token_allowed": token, "profile_allowed": profile})

    def reply(self, value):
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def request(port, method, path, payload=None, bearer=BEARER, catalog_key=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {"Content-Type": "application/json"}
        if bearer is not None:
            headers["Authorization"] = "Bearer " + bearer
        if catalog_key is not None:
            headers["X-Storage-Catalog-Read"] = catalog_key
        client.request(method, path, json.dumps(payload) if payload is not None else None, headers)
        response = client.getresponse()
        body = response.read(75000)
        require(response.getheader("Cache-Control") == "no-store", "Storage response can be cached.")
        return response.status, json.loads(body)
    finally:
        client.close()


@contextlib.contextmanager
def process(binary, work, env, label):
    logs = work / f"{label}.log"
    with logs.open("wb") as log:
        child = subprocess.Popen([str(binary), "--service-mode", "--load-extension", "novastorageservice",
            "--status-file", str(work / "status.json")], cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def wait_for_storage(port, child):
    for _ in range(100):
        require(child.poll() is None, "The isolated Storage process exited.")
        try:
            code, body = request(port, "GET", "/health", bearer=None)
            if code == 200 and body == {"schema_version": 1, "data": {"status": "ready", "service": "nova-storage"}}:
                return
        except (OSError, ValueError, http.client.HTTPException):
            pass
        time.sleep(0.1)
    raise RuntimeError("The isolated Storage module did not become ready.")


def run(package):
    binary = (package / "bin" / "CelestiaNova").resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="nova-storage-smoke-") as directory:
        work = Path(directory)
        state = work / "state"
        state.mkdir(mode=0o700)
        credential = secrets.token_urlsafe(32)
        token_file = work / "verifier"
        token_file.write_text(credential + "\n", encoding="utf-8")
        token_file.chmod(0o600)
        catalog_key = secrets.token_urlsafe(32)
        catalog_file = work / "catalog-token"
        catalog_file.write_text(catalog_key, encoding="utf-8")
        catalog_file.chmod(0o600)
        definitions = work / "item-definitions.json"
        definitions.write_text(json.dumps({
            "schema_version": 1,
            "definitions": [{"application_id": APP, "item_id": "gear.fixture", **DEFINITION}],
        }), encoding="utf-8")
        definitions.chmod(0o600)
        cert, key = work / "cert.pem", work / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-days", "1", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert), "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1"], check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Verifier) as verifier:
            verifier.credential = credential
            verifier.scopes = set()
            verifier.definition_digest = "0" * 64
            verifier.expected_layer = ("production", "release")
            verifier.reported_layer = None
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            verifier.socket = tls.wrap_socket(verifier.socket, server_side=True)
            thread = threading.Thread(target=verifier.serve_forever, daemon=True)
            thread.start()
            try:
                env = {
                    "PATH": "/usr/bin:/bin", "HOME": directory, "SSL_CERT_FILE": str(cert),
                    "CELESTIA_RUNTIME_ROOT": str(work / "runtime"), "CELESTIA_LOG_DIRECTORY": str(work / "logs"),
                    "CELESTIA_STORAGE_API_ENABLED": "1", "STORAGE_STATE_DIRECTORY": str(state),
                    "STORAGE_AUTHORITY_TOKEN_FILE": str(token_file), "STORAGE_PORT": str(port),
                    "STORAGE_CATALOG_TOKEN_FILE": str(catalog_file),
                    "STORAGE_AUTHORITY_ORIGIN": f"https://127.0.0.1:{verifier.server_port}",
                    "STORAGE_CDN_ORIGIN": f"https://127.0.0.1:{verifier.server_port}",
                    "STORAGE_ITEM_DEFINITIONS_FILE": str(definitions),
                }
                scope = {"schema_version": 1, "shard_id": SHARD, "application_id": APP, "account_id": ACCOUNT}
                lookup = scope | {"object_key": "save.profile"}
                value = lookup | {"expected_revision": 0, "value": {"level": 4}}
                grant = scope | {"grant_id": "match:42", "item_id": "gear.fixture", "quantity": 3}
                with process(binary, work, env, "first") as child:
                    wait_for_storage(port, child)
                    item = {"application_id": APP, "item_id": "gear.fixture"}
                    require(request(port, "POST", ITEM_LOOKUP, item, bearer=None)[0] == 401, "Uncredentialed catalog lookup succeeded.")
                    require(request(port, "POST", ITEM_LOOKUP, item, bearer=None, catalog_key=credential)[0] == 401,
                            "The workload verifier credential authorized a catalog lookup.")
                    require(request(port, "POST", ITEM_LOOKUP, item | {"item_id": "missing"}, bearer=None, catalog_key=catalog_key)[0] == 404,
                            "An unpinned item appeared in the catalog.")
                    require(request(port, "POST", ITEM_LOOKUP, item, bearer=None, catalog_key=catalog_key)[0] == 503,
                            "A mismatched CDN digest was published by the item lookup.")
                    require(request(port, "PUT", WRITE, value, bearer=None)[0] == 401, "A bearerless write was accepted.")
                    require(request(port, "PUT", WRITE, value | {"account_id": OTHER_ACCOUNT})[0] == 403,
                            "A write to an unapproved account was accepted.")
                    require(request(port, "PUT", WRITE, value, bearer="other.fixture.token")[0] == 403,
                            "A write without an allowed token was accepted.")
                    require(request(port, "POST", READ, lookup)[0] == 404, "A rejected write created a record.")
                    written = request(port, "PUT", WRITE, value)
                    require(written[0] == 200 and written[1]["data"]["revision"] == 1, "Object creation failed.")
                    require(request(port, "PUT", WRITE, value)[0] == 409, "A stale write was accepted.")
                    require(request(port, "POST", READ, lookup) == written, "Object read differs from its write.")
                    require(request(port, "POST", GRANT, grant | {"item_id": "unknown"})[0] == 403,
                            "An unconfigured item definition was granted.")
                    require(request(port, "POST", GRANT, grant)[0] == 503, "A mismatched CDN digest was accepted.")
                    verifier.definition_digest = DEFINITION["sha256"]
                    require(request(port, "POST", ITEM_LOOKUP, item, bearer=None, catalog_key=catalog_key) ==
                            (200, {"schema_version": 1, "data": item | DEFINITION}), "Published lookup does not match its exact public pin.")
                    receipt = request(port, "POST", GRANT, grant)
                    require(receipt[0] == 200 and receipt[1]["data"]["balance"] == 3 and
                            receipt[1]["data"]["definition"] == DEFINITION, "The grant lacks its committed CDN pin.")
                    verifier.definition_digest = "0" * 64
                    require(request(port, "POST", GRANT, grant) == receipt, "A replay changed its receipt.")
                    require(request(port, "POST", GRANT, grant | {"quantity": 4})[0] == 409,
                            "An idempotency conflict was accepted.")
                with process(binary, work, env, "second") as child:
                    wait_for_storage(port, child)
                    require(request(port, "POST", READ, lookup) == written, "The object was lost after restart.")
                    require(request(port, "POST", GRANT, grant) == receipt, "The grant receipt was lost after restart.")
                    verifier.definition_digest = DEFINITION["sha256"]
                    later = request(port, "POST", GRANT, grant | {"grant_id": "match:43"})
                    require(later[0] == 200 and later[1]["data"]["balance"] == 6, "The replay credited more than once.")
                verifier.expected_layer = ("development", "testing")
                dev = env | {"STORAGE_CDN_ENVIRONMENT": "development", "STORAGE_CDN_DEPLOYMENT": "testing"}
                with process(binary, work, dev, "development") as child:
                    wait_for_storage(port, child)
                    for other_layer in [("production", "testing"), ("development", "release")]:
                        verifier.reported_layer = other_layer
                        require(request(port, "POST", ITEM_LOOKUP, item, bearer=None, catalog_key=catalog_key)[0] == 503,
                                "Storage accepted the exact pin under the wrong CDN layer.")
                    verifier.reported_layer = None
                    require(request(port, "POST", ITEM_LOOKUP, item, bearer=None, catalog_key=catalog_key) ==
                            (200, {"schema_version": 1, "data": item | DEFINITION}), "The Dev CDN pin did not resolve.")
                require(verifier.scopes == SCOPES, "A Storage operation did not consult its Auth capability.")
                require(stat.S_IMODE((state / "storage.sqlite3").stat().st_mode) == 0o600, "SQLite state is not private.")
            finally:
                verifier.shutdown()
                thread.join(timeout=5)
    print("Packaged Storage HTTP, verifier conjunction, revision checks, exact CDN layers and restart-safe SPDS replay passed.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 smoke-linux.py /path/to/packaged/CelestiaNova")
    run(Path(sys.argv[1]))
