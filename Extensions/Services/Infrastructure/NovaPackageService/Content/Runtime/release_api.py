#!/usr/bin/env python3
"""Minimal hardened Celestia release intake API.

This is an upload/verification foundation, not an Internet-facing identity
provider. Put it behind the organization's gateway and replace static bearer
tokens with the final OIDC/mTLS authorization adapter before production use.
"""

from __future__ import annotations

import argparse
import base64
from contextlib import closing
import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import re
import sqlite3
import ssl
import tempfile
import time
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from celestia_release import GpgPinnedVerifier, ReleaseError, canonical_json, read_json, safe_extract, sha256_file, validate_release


MAX_UPLOAD = 2 * 1024 * 1024 * 1024
ROUTE = re.compile(r"^/v1/releases/([a-z0-9][a-z0-9._-]{1,127})/([0-9A-Za-z.+-]{1,64})$")
LATEST_ROUTE = re.compile(r"^/v1/channels/(stable|beta|canary)/([a-z0-9][a-z0-9._-]{1,127})/latest$")
PACKAGE_ROUTE = re.compile(r"^/v1/releases/([a-z0-9][a-z0-9._-]{1,127})/([0-9A-Za-z.+-]{1,64})/package$")


class State:
    def __init__(self, root: pathlib.Path, database: pathlib.Path, token: str, reader_token: str, verifier: GpgPinnedVerifier, max_upload: int) -> None:
        self.root = root
        self.database = database
        self.token = token
        self.reader_token = reader_token
        self.fleet = None
        self.verifier = verifier
        self.max_upload = min(max_upload, MAX_UPLOAD)
        self.rate_lock = threading.Lock()
        self.rate_windows: dict[str, list[float]] = {}
        root.mkdir(parents=True, exist_ok=True)
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS nonces (nonce TEXT PRIMARY KEY, used_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS releases (package_id TEXT NOT NULL, version TEXT NOT NULL, channel TEXT NOT NULL, sha256 TEXT NOT NULL, accepted_at TEXT NOT NULL, PRIMARY KEY(package_id, version));
                CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, package_id TEXT, version TEXT, result TEXT NOT NULL, detail TEXT);
            """)

    def allow_request(self, identity: str, limit: int = 10, window_seconds: int = 60) -> bool:
        now = time.monotonic()
        with self.rate_lock:
            recent = [stamp for stamp in self.rate_windows.get(identity, []) if now - stamp < window_seconds]
            if len(recent) >= limit:
                self.rate_windows[identity] = recent
                return False
            recent.append(now)
            self.rate_windows[identity] = recent
            return True

    def record(self, actor: str, action: str, package_id: str | None, version: str | None, result: str, detail: str = "") -> None:
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("INSERT INTO audit(at,actor,action,package_id,version,result,detail) VALUES(?,?,?,?,?,?,?)", (dt.datetime.now(dt.timezone.utc).isoformat(), actor, action, package_id, version, result, detail[:1000]))


class Handler(BaseHTTPRequestHandler):
    server_version = "CelestiaReleaseIntake/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> State:
        return self.server.state  # type: ignore[attr-defined]

    def reply(self, status: HTTPStatus, payload: dict[str, object]) -> None:
        body = canonical_json(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        match = re.fullmatch(r"/v1/fleet/(plan|report|assign|approve)/([^/]+)/([^/]+)", self.path)
        if not match or self.state.fleet is None:
            self.reply(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            bearer = self.headers.get("Authorization", "")
            if not bearer.startswith("Bearer "):
                raise PermissionError()
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536:
                raise ValueError()
            result = self.state.fleet.request(*match.groups(), bearer[7:], json.loads(self.rfile.read(size)))
            self.reply(HTTPStatus.OK, result)
        except (KeyError, PermissionError):
            self.reply(HTTPStatus.FORBIDDEN, {"error": "not_authorized"})
        except (ValueError, TypeError, LookupError, AttributeError):
            self.reply(HTTPStatus.CONFLICT, {"error": "invalid_or_stale_assignment"})

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self.reply(HTTPStatus.OK, {"status": "ok"})
            return
        authorization = self.headers.get("Authorization", "")
        supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        path = urlparse(self.path).path
        scoped = re.fullmatch(r"/v1/fleet/artifact/([^/]+)/([^/]+)(/v1/releases/.+)", path)
        if scoped and self.state.fleet:
            host, role, path = scoped.groups()
            match = ROUTE.fullmatch(path) or PACKAGE_ROUTE.fullmatch(path)
            try:
                if not match or not supplied:
                    raise PermissionError()
                source = self.state.fleet.authorize_artifact(host, role, *match.groups(), supplied)
                if source != "PackageServer" and PACKAGE_ROUTE.fullmatch(path):
                    raise PermissionError()
            except (LookupError, ValueError, PermissionError, TypeError):
                self.reply(HTTPStatus.FORBIDDEN, {"error": "resource_not_authorized"})
                return
        elif not supplied or not hmac.compare_digest(supplied, self.state.reader_token):
            self.reply(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}); return
        latest = LATEST_ROUTE.fullmatch(path)
        exact = ROUTE.fullmatch(path)
        if exact:
            package_id, version = exact.groups()
            release_dir = self.state.root / package_id / version
            with closing(sqlite3.connect(self.state.database)) as connection, connection:
                if not connection.execute("SELECT 1 FROM releases WHERE package_id=? AND version=?",
                                          (package_id, version)).fetchone():
                    self.reply(HTTPStatus.NOT_FOUND, {"error": "release_not_found"})
                    return
            self.reply(HTTPStatus.OK, {
                "manifest": base64.b64encode((release_dir / "release.json").read_bytes()).decode("ascii"),
                "signature": base64.b64encode((release_dir / "release.asc").read_bytes()).decode("ascii"),
            })
            return
        package_match = PACKAGE_ROUTE.fullmatch(path)
        if latest:
            channel, package_id = latest.groups()
            with closing(sqlite3.connect(self.state.database)) as connection, connection:
                row = connection.execute("SELECT version FROM releases WHERE package_id=? AND channel=? ORDER BY accepted_at DESC LIMIT 1", (package_id, channel)).fetchone()
            if not row:
                self.reply(HTTPStatus.NOT_FOUND, {"error": "release_not_found"}); return
            release_dir = self.state.root / package_id / row[0]
            self.reply(HTTPStatus.OK, {
                "manifest": base64.b64encode((release_dir / "release.json").read_bytes()).decode("ascii"),
                "signature": base64.b64encode((release_dir / "release.asc").read_bytes()).decode("ascii"),
                "packageUrl": f"/v1/releases/{package_id}/{row[0]}/package",
            })
            return
        if package_match:
            package_id, version = package_match.groups()
            package = self.state.root / package_id / version / "package.zip"
            if not package.is_file():
                self.reply(HTTPStatus.NOT_FOUND, {"error": "release_not_found"}); return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/vnd.celestia.release+zip")
            self.send_header("Content-Length", str(package.stat().st_size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with package.open("rb") as handle:
                while chunk := handle.read(1024 * 1024): self.wfile.write(chunk)
            return
        self.reply(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_PUT(self) -> None:
        match = ROUTE.fullmatch(urlparse(self.path).path)
        if not match:
            self.reply(HTTPStatus.NOT_FOUND, {"error": "not_found"}); return
        package_id, version = match.groups()
        if not self.state.allow_request(self.client_address[0]):
            self.reply(HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate_limited"}); return
        authorization = self.headers.get("Authorization", "")
        supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        if not supplied or not hmac.compare_digest(supplied, self.state.token):
            self.state.record("unknown", "release.upload", package_id, version, "denied", "authentication")
            self.reply(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}); return
        nonce = self.headers.get("X-Celestia-Nonce", "")
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", nonce):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "invalid_nonce"}); return
        length_text = self.headers.get("Content-Length", "")
        if not length_text.isdigit() or not 0 < int(length_text) <= self.state.max_upload:
            self.reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "invalid_size"}); return
        try:
            manifest_bytes = base64.b64decode(self.headers["X-Celestia-Manifest"], validate=True)
            signature_bytes = base64.b64decode(self.headers["X-Celestia-Signature"], validate=True)
        except Exception:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "invalid_metadata"}); return
        if len(manifest_bytes) > 128 * 1024 or len(signature_bytes) > 128 * 1024:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": "metadata_too_large"}); return
        with closing(sqlite3.connect(self.state.database)) as connection, connection:
            try:
                connection.execute("INSERT INTO nonces(nonce,used_at) VALUES(?,?)", (nonce, dt.datetime.now(dt.timezone.utc).isoformat()))
            except sqlite3.IntegrityError:
                self.reply(HTTPStatus.CONFLICT, {"error": "replay_detected"}); return
        temporary = pathlib.Path(tempfile.mkdtemp(prefix="celestia-upload-", dir=self.state.root))
        try:
            manifest_path = temporary / "release.json"; manifest_path.write_bytes(manifest_bytes)
            signature_path = temporary / "release.asc"; signature_path.write_bytes(signature_bytes)
            package_path = temporary / "package.zip"
            remaining = int(length_text)
            with package_path.open("wb") as handle:
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk: raise ReleaseError("Upload ended before Content-Length")
                    handle.write(chunk); remaining -= len(chunk)
            manifest = read_json(manifest_path); validate_release(manifest); self.state.verifier.verify(manifest_path, signature_path)
            if manifest["packageId"] != package_id or manifest["version"] != version:
                raise ReleaseError("Request path and signed release identity differ")
            if package_path.stat().st_size != manifest["package"]["size"] or sha256_file(package_path) != manifest["package"]["sha256"]:
                raise ReleaseError("Uploaded package does not match the signed hash and size")
            validated = temporary / "validated"
            deployment = safe_extract(package_path, validated)
            if deployment["packageId"] != package_id or deployment["version"] != version:
                raise ReleaseError("Embedded deployment identity mismatch")
            if hashlib.sha256(canonical_json(deployment)).hexdigest() != manifest["deploymentManifestSha256"]:
                raise ReleaseError("Embedded deployment manifest does not match the signed release")
            import shutil
            shutil.rmtree(validated)
            destination = self.state.root / package_id / version
            with closing(sqlite3.connect(self.state.database)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                latest = connection.execute("SELECT version FROM releases WHERE package_id=? ORDER BY accepted_at DESC, rowid DESC LIMIT 1", (package_id,)).fetchone()
                from celestia_release import version_tuple
                if latest and version_tuple(version) <= version_tuple(latest[0]): raise ReleaseError("Non-monotonic release rejected")
                if destination.exists(): raise ReleaseError("Release already exists")
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(temporary, destination)
                connection.execute("INSERT INTO releases(package_id,version,channel,sha256,accepted_at) VALUES(?,?,?,?,?)", (package_id, version, manifest["channel"], manifest["package"]["sha256"], dt.datetime.now(dt.timezone.utc).isoformat()))
            self.state.record("release-uploader", "release.upload", package_id, version, "accepted")
            self.reply(HTTPStatus.CREATED, {"status": "accepted", "packageId": package_id, "version": version, "sha256": manifest["package"]["sha256"]})
        except ReleaseError as exc:
            self.state.record("release-uploader", "release.upload", package_id, version, "rejected", str(exc))
            self.reply(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": "release_rejected", "detail": str(exc)})

        finally:
            import shutil
            shutil.rmtree(temporary, ignore_errors=True)

    def log_message(self, fmt: str, *args: object) -> None:
        print(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "remote": self.client_address[0], "message": fmt % args}))


def main() -> int:
    parser = argparse.ArgumentParser(description="Celestia TLS release intake")
    parser.add_argument("--fleet", type=pathlib.Path, help="Fleet assignment policy file")
    parser.add_argument("--bind", default="127.0.0.1"); parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--storage", required=True, type=pathlib.Path); parser.add_argument("--database", required=True, type=pathlib.Path)
    parser.add_argument("--keyring", required=True, type=pathlib.Path); parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--token-env", default="CELESTIA_RELEASE_TOKEN"); parser.add_argument("--reader-token-env", default="CELESTIA_RELEASE_READER_TOKEN"); parser.add_argument("--tls-cert", type=pathlib.Path); parser.add_argument("--tls-key", type=pathlib.Path)
    parser.add_argument("--max-upload", type=int, default=512 * 1024 * 1024); parser.add_argument("--insecure-loopback", action="store_true")
    args = parser.parse_args()
    token = os.environ.get(args.token_env, "")
    reader_token = os.environ.get(args.reader_token_env, "")
    if len(token) < 32: raise SystemExit("release token must be at least 32 characters and supplied via the configured environment variable")
    if len(reader_token) < 32: raise SystemExit("reader token must be at least 32 characters and supplied via the configured environment variable")
    if not (args.tls_cert and args.tls_key) and not (args.insecure_loopback and args.bind in {"127.0.0.1", "::1", "localhost"}):
        raise SystemExit("TLS certificate/key are required outside explicit loopback development mode")
    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    server.state = State(args.storage, args.database, token, reader_token, GpgPinnedVerifier(args.keyring, args.fingerprint), args.max_upload)  # type: ignore[attr-defined]
    if args.fleet:
        from fleet_registry import Registry
        if not (args.tls_cert and args.tls_key):
            raise SystemExit("Fleet requires TLS")
        server.state.fleet = Registry(args.fleet, args.database)
    if args.tls_cert and args.tls_key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.tls_cert, args.tls_key); server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
