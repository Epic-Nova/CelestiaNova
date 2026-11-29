from contextlib import closing, contextmanager
import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlencode

ACCOUNT = "a4277144-b396-40aa-a644-34d6f27f477c"
PROFILE = "01H4KX7Q75SFA4T8VQG8W8FVQ2"
APPLICATION = "162aabf1-fcad-497d-8b27-f0e5e723c151"
PUBLIC = "cdn:Public/packages/artifact.tar"
PUBLIC_SECOND = "cdn:Public/packages/manifest.json"
PRIVATE = f"cdn:Account/{ACCOUNT}/:Private:Profile/{PROFILE}/:Application/{APPLICATION}/definition.json"
PROTECTED = f"cdn:Protected:Application/{APPLICATION}/definition.json"
TOKEN = "fixture.valid.jwt"
CREDENTIAL = "q" * 43
PAYLOAD = b"native-CDN-pinned-fixture"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


def selector(reference):
    return {"reference": reference, "version": "1.0.0", "environment": "production", "deployment": "release"}

def asset(selection):
    return {**selection, "sha256": DIGEST, "size": len(PAYLOAD), "content_type": "application/octet-stream"}


class Authority(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        assert self.headers["X-Infra-Authority"] == CREDENTIAL
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        token_allowed = self.headers["Authorization"] == f"Bearer {TOKEN}" and not self.server.revoked
        if self.path == "/api/v1/internal/cdn/verify-batch":
            assert set(body) == {"capability", "assets"} and body["capability"] == "cdn.content.read"
            assert 1 <= len(body["assets"]) <= 32
            for item in body["assets"]:
                assert item["reference"] in (PRIVATE, PROTECTED)
                assert item == {**selector(item["reference"]), "sha256": DIGEST}
            self.server.batches.append(body)
            allowed = [token_allowed and item["reference"] == PRIVATE for item in body["assets"]]
            self.send_document(200 if not self.server.invalid_token else 401,
                               {"allowed": [] if self.server.incomplete else allowed})
            return
        assert self.path == "/api/v1/internal/cdn/verify"
        assert body == {"capability": "cdn.content.read", **selector(body["reference"]), "sha256": DIGEST}
        assert body["reference"] in (PRIVATE, PROTECTED)
        self.server.lookups.append(body)
        resource_allowed = body["reference"] == PRIVATE
        allowed = token_allowed and resource_allowed
        document = {"allowed": allowed, "token_allowed": token_allowed, "resource_allowed": resource_allowed}
        if self.server.incomplete:
            document = {"allowed": True, "token_allowed": True}
        self.send_document(200, document)

    def send_document(self, code, document):
        data = json.dumps(document).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def exchange(port, path, data=None, token=None, method=None, **extra):
    headers = {"Accept": "application/json", **extra}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=4)) as connection:
        connection.request(method or ("GET" if data is None else "POST"), path, body=data, headers=headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()


def browse(port, prefix="cdn:", token=None, **query):
    return exchange(port, "/v1/cdn/browse?" + urlencode({"prefix": prefix, **query}), token=token)


def install_version_one_database(directory):
    database = directory / "cdn-metadata.sqlite3"
    database.touch(mode=0o600)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
            PRAGMA application_id=1313031246;
            PRAGMA user_version=1;
            CREATE TABLE publications (pin TEXT PRIMARY KEY, sequence INTEGER NOT NULL UNIQUE) WITHOUT ROWID;
            CREATE TABLE assets (
                pin TEXT NOT NULL REFERENCES publications(pin) ON DELETE CASCADE, id TEXT NOT NULL,
                reference TEXT NOT NULL, version TEXT NOT NULL, environment TEXT NOT NULL, deployment TEXT NOT NULL,
                visibility INTEGER NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, content_type TEXT NOT NULL,
                PRIMARY KEY(pin, id)
            ) WITHOUT ROWID;
            INSERT INTO publications VALUES ('historical-pin', 1);
        """)
    return database


@contextmanager
def running(environment):
    with closing(socket.socket()) as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    config = {**environment, "CELESTIA_CDN_PORT": str(port)}
    process = subprocess.Popen([sys.argv[1]], env=config, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "ready"
        yield port
    finally:
        process.stdin.close()
        try:
            assert process.wait(timeout=8) == 0
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()


with tempfile.TemporaryDirectory(prefix="cdn-http-test-") as directory:
    root = Path(directory)
    objects = root / "objects"
    objects.mkdir()
    blob = objects / DIGEST
    blob.write_bytes(PAYLOAD)
    index = {
        "schema_version": 1,
        "assets": [asset(selector(reference)) for reference in (PUBLIC_SECOND, PRIVATE, PROTECTED, PUBLIC)] +
                  [asset({**selector(PUBLIC), "environment": "development", "deployment": "testing"})],
    }
    index_bytes = json.dumps(index).encode()
    (root / "index.json").write_bytes(index_bytes)
    env = {**os.environ, "CELESTIA_CDN_ARTIFACT_ROOT": str(root), "CELESTIA_CDN_BIND_ADDRESS": "127.0.0.1",
           "CELESTIA_CDN_INDEX_SHA256": hashlib.sha256(index_bytes).hexdigest()}
    env.pop("CELESTIA_CDN_AUTHORITY_URL", None)
    env.pop("CELESTIA_CDN_AUTHORITY_TOKEN_FILE", None)
    env.pop("CELESTIA_CDN_STATE_DIRECTORY", None)
    if sys.platform.startswith("linux"):
        state = root / "state"
        state.mkdir(mode=0o700)
        database = install_version_one_database(state)
        env["CELESTIA_CDN_STATE_DIRECTORY"] = str(state)
    rejected = subprocess.run([sys.argv[1]], env={**env, "CELESTIA_CDN_INDEX_SHA256": "0" * 64},
                              input="", capture_output=True, text=True, timeout=5)
    assert rejected.returncode == 1 and "ready" not in rejected.stdout

    with running(env) as port:
        assert exchange(port, "/v1/cdn/status")[0] == 200
        code, headers, body = browse(port)
        assert code == 200 and headers["Cache-Control"] == "no-store" and headers["Vary"] == "Authorization"
        assert json.loads(body)["data"] == [{"kind": "folder", "name": "Public", "path": "cdn:Public/"}]
        code, _, body = browse(port, "cdn:Public/packages/", per_page=1)
        page = json.loads(body)
        assert code == 200 and page["pagination"]["has_more"]
        assert page["data"][0]["kind"] == "file" and page["data"][0]["reference"] == PUBLIC
        assert page["data"][0]["asset_path"].startswith("/v1/cdn/assets/")
        code, _, body = browse(port, "cdn:Public/packages/", page=2, per_page=1)
        assert code == 200 and json.loads(body)["data"][0]["reference"] == PUBLIC_SECOND
        assert not json.loads(body)["pagination"]["has_more"]
        assert json.loads(browse(port, "cdn:Protected:Application/")[2])["data"] == []
        assert browse(port, "cdn:Public/../")[0] == 400
        assert browse(port, per_page=33)[0] == 400
        code, headers, body = exchange(port, "/v1/cdn/assets")
        assert code == 200 and headers["Cache-Control"] == "no-store"
        assert json.loads(body) == {"data": [asset(selector(PUBLIC)), asset(selector(PUBLIC_SECOND))],
                                    "pagination": {"page": 1, "per_page": 20, "total": 2}}
        assert PRIVATE not in body.decode() and PROTECTED not in body.decode() and "asset_path" not in body.decode()
        code, _, body = exchange(port, "/v1/cdn/assets?page=2&per_page=1")
        assert code == 200 and json.loads(body) == {"data": [asset(selector(PUBLIC_SECOND))],
                                                    "pagination": {"page": 2, "per_page": 1, "total": 2}}
        branch = "/v1/cdn/assets?environment=development&deployment=testing&query=cdn%3APublic%2Fpackages%2F"
        code, _, body = exchange(port, branch)
        assert code == 200 and json.loads(body)["data"] == [
            asset({**selector(PUBLIC), "environment": "development", "deployment": "testing"})]
        code, _, body = exchange(port, "/v1/cdn/assets?query=definition.json")
        assert code == 200 and json.loads(body)["pagination"]["total"] == 0
        assert json.loads(body)["data"] == []
        for invalid in ("page=0", "page=1&page=1", "page=2&page=1", "per_page=51",
                        "environment=prod", "deployment=dev", "unknown=x", "query=%00", "query=" + "x" * 161):
            assert exchange(port, "/v1/cdn/assets?" + invalid)[0] == 400, invalid
        assert exchange(port, "/v1/cdn/assets", method="HEAD")[2] == b""
        assert exchange(port, "/v1/cdn/assets", method="POST")[0] == 405
        assert exchange(port, "/v1/cdn/%61ssets?per_page=1")[0] == 404
        assert exchange(port, "/v1/cdn/status?page=1")[0] == 404
        code, headers, body = exchange(port, "/v1/cdn/resolve", selector(PUBLIC))
        assert code == 200 and headers["Cache-Control"] == "no-store"
        declaration = json.loads(body)
        assert declaration["sha256"] == DIGEST and declaration["size"] == len(PAYLOAD)
        assert declaration["visibility"] == "public" and declaration["reference"] == PUBLIC
        assert str(root) not in body.decode()
        path = declaration["asset_path"]
        code, headers, body = exchange(port, path)
        assert code == 200 and body == PAYLOAD
        assert exchange(port, path + "?environment=production&deployment=release")[0] == 200
        assert exchange(port, path + "?environment=development&deployment=testing")[0] == 404
        assert exchange(port, path + "?deployment=testing")[0] == 400
        assert headers["ETag"] == f'"{DIGEST}"' and "immutable" in headers["Cache-Control"]
        assert headers["Content-Disposition"] == "attachment"
        code, headers, body = exchange(port, path, method="HEAD")
        assert code == 200 and body == b"" and int(headers["Content-Length"]) == len(PAYLOAD)
        code, _, body = exchange(port, path, Range="bytes=0-5")
        assert code == 206 and body == PAYLOAD[:6]
        assert exchange(port, path, Range="bytes=0-5,8-9")[0] == 416
        assert exchange(port, "/v1/cdn/resolve", selector(PRIVATE))[0] == 401
        assert exchange(port, "/v1/cdn/resolve", selector(PRIVATE), TOKEN)[0] == 503
        assert exchange(port, "/v1/cdn/resolve", {**selector(PUBLIC), "version": "latest"})[0] == 400
        assert exchange(port, "/v1/cdn/resolve", {**selector(PUBLIC), "environment": "staging"})[0] == 404
        blob.write_bytes(b"x" * len(PAYLOAD))
        code, headers, body = exchange(port, path)
        assert code == 503 and headers["Cache-Control"] == "no-store"
        assert b"native-CDN-pinned-fixture" not in body
        alternate = root / "same-bytes"
        alternate.write_bytes(PAYLOAD)
        blob.unlink()
        blob.symlink_to(alternate)
        assert exchange(port, path)[0] == 503
        blob.unlink()
        blob.write_bytes(PAYLOAD)

    certificate, key = root / "test.crt", root / "test.key"
    subprocess.run([sys.argv[2], "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", certificate], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    credential = root / "auth.token"
    credential.write_text(CREDENTIAL)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Authority) as authority:
        authority.lookups = []
        authority.batches = []
        authority.revoked = False
        authority.incomplete = False
        authority.invalid_token = False
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        authority.socket = context.wrap_socket(authority.socket, server_side=True)
        worker = threading.Thread(target=authority.serve_forever, daemon=True)
        worker.start()
        authorized = {**env, "SSL_CERT_FILE": str(certificate),
                      "CELESTIA_CDN_AUTHORITY_URL": f"https://127.0.0.1:{authority.server_port}/api/v1/internal/cdn/verify",
                      "CELESTIA_CDN_AUTHORITY_TOKEN_FILE": str(credential)}
        try:
            with running(authorized) as port:
                # Both Profile/Application spellings in the concept select the same canonical record.
                alias = PRIVATE.replace("/:Application", ":Application")
                code, _, body = exchange(port, "/v1/cdn/resolve", selector(alias), TOKEN)
                assert code == 200, body
                private = json.loads(body)
                assert private["reference"] == PRIVATE and private["asset_path"] != path
                assert exchange(port, "/v1/cdn/resolve", selector(PROTECTED), TOKEN)[0] == 403
                code, _, body = browse(port, token=TOKEN)
                assert code == 200 and {entry["path"] for entry in json.loads(body)["data"]} == {"cdn:Public/", "cdn:Account/"}
                assert len(authority.batches) == 1 and len(authority.batches[0]["assets"]) == 2
                code, _, body = browse(port, PRIVATE.rsplit("/", 1)[0] + "/", token=TOKEN)
                assert code == 200 and json.loads(body)["data"][0]["asset_path"] == private["asset_path"]
                code, _, public_body = exchange(port, "/v1/cdn/assets", token=TOKEN)
                assert code == 200 and json.loads(public_body)["pagination"]["total"] == 2
                assert PRIVATE not in public_body.decode() and PROTECTED not in public_body.decode()
                code, headers, body = exchange(port, private["asset_path"], token=TOKEN)
                assert code == 200 and body == PAYLOAD and headers["Cache-Control"] == "no-store"
                assert len(authority.lookups) == 3
                authority.revoked = True
                assert exchange(port, private["asset_path"], token=TOKEN)[0] == 403
                assert {entry["path"] for entry in json.loads(browse(port, token=TOKEN)[2])["data"]} == {"cdn:Public/"}
                authority.invalid_token = True
                assert browse(port, token=TOKEN)[0] == 401
                authority.invalid_token = False
                authority.incomplete = True
                assert exchange(port, private["asset_path"], token=TOKEN)[0] == 503
                assert browse(port, token=TOKEN)[0] == 503
        finally:
            authority.shutdown()
            worker.join()

    if sys.platform.startswith("linux"):
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (2,)
            assert connection.execute("SELECT pin,asset_count FROM publications ORDER BY sequence").fetchall() == [
                ("historical-pin", 0), (env["CELESTIA_CDN_INDEX_SHA256"], 5)]
        index["assets"] = [row for row in index["assets"] if row["reference"] != PUBLIC_SECOND]
        updated = json.dumps(index).encode()
        (root / "index.json").write_bytes(updated)
        updated_env = {**env, "CELESTIA_CDN_INDEX_SHA256": hashlib.sha256(updated).hexdigest()}
        with running(updated_env) as port:
            assert [entry["reference"] for entry in json.loads(browse(port, "cdn:Public/packages/")[2])["data"]] == [PUBLIC]
            assert exchange(port, "/v1/cdn/resolve", selector(PUBLIC_SECOND))[0] == 404
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT asset_count FROM publications ORDER BY sequence").fetchall() == [(0,), (5,), (4,)]
