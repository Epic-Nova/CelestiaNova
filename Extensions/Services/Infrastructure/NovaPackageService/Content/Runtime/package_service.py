"""Private release storage, signed publication and role-independent fanout."""
import base64
from contextlib import closing
import http.client
import json
import os
import stat
from pathlib import Path
import re
import sqlite3
import ssl
import sys
import time
from urllib.parse import urlsplit
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if not (HERE / "private_service.py").is_file() and len(HERE.parents) > 5:
    sys.path.append(str(HERE.parents[5] / "Tools/DeploymentKit"))

from celestia_release import GpgPinnedVerifier, SAFE_ID, SAFE_VERSION, validate_release
from fleet_common import WINDOWS, call, name, secret
from fleet_updates import eligible, pending, route_key, validate
from private_service import ControlHandler, PrivateServer, check_tokens, launch, origin, private_config, start_broker
from release_api import Handler, State, PACKAGE_ROUTE


class Releases:
    def __init__(self, cfg):
        self.cfg = cfg
        origin(cfg["fleet_registry"])
        policy = self.config()
        if set(policy) != {"roles", "subscribers"} or not policy["roles"]:
            raise ValueError("The package policy must contain only releases and subscribers")
        for role, spec in policy["roles"].items():
            if set(spec) - {"package", "channel", "update_window"} or spec.get("update_window", "1h") not in WINDOWS:
                raise ValueError("Invalid public role policy")
            route_key(dict(role=role, **spec))
        for subscriber in policy["subscribers"]:
            name(subscriber)

    def config(self):
        return private_config(self.cfg["policy"])

    def broadcasts(self, now):
        with closing(sqlite3.connect(self.cfg["database"])) as db, db:
            return list(pending(db, self.config()["roles"], now))

    def sent(self, batch, now):
        with closing(sqlite3.connect(self.cfg["database"])) as db, db:
            db.executemany("INSERT OR REPLACE INTO fleet_broadcast VALUES(?,?,?,?,?)",
                           [(*validate(item), item["version"], now) for item in batch["releases"]])

    def selected(self, role):
        spec = self.config()["roles"][name(role)]
        with closing(sqlite3.connect(self.cfg["database"])) as db, db:
            try:
                version, sha = eligible(db, spec, int(time.time()))[:2]
            except LookupError:
                return None
        return dict(role=role, package=spec["package"], channel=spec["channel"], version=version,
                    window=spec.get("update_window", "1h"), sha256=sha)

    def authorize_artifact(self, host, role, package, version, bearer):
        release = self.selected(role)
        if not release or (package, version) != (release["package"], release["version"]):
            raise PermissionError()
        # The remote Fleet service compares the exact assigned digest and the
        # downloading host's credential. A catalog hint grants no read access.
        result = call(self.cfg, self.cfg["fleet_registry"], "/v1/internal/artifact",
                      dict(release, host=name(host), credential=bearer),
                      token=self.cfg["artifact_token_file"], mutual=True, timeout=4)
        if result.get("allowed") is not True:
            raise PermissionError()
        return result["DownloadType"]


class PackageHandler(ControlHandler, Handler):
    def do_PUT(self):
        if self.state.verifier is None:
            self.close_connection = True
            return self.reply(503, {"error": "release_signer_not_enrolled"})
        return Handler.do_PUT(self)

    def control(self, token, body):
        if self.path == "/v1/promotions" and self.state.ladder is not None:
            return self.state.ladder.request(self.connection.getpeercert(binary_form=True), token, body)
        if self.path != "/v1/internal/catalog" or set(body) != {"role"}:
            raise PermissionError()
        self.require("catalog_token_file", token)
        return {"release": self.state.fleet.selected(body["role"])}

    def do_GET(self):
        # A provisioning identity can fetch only the current stable base image.
        # It never inherits a broad release-reader capability.
        if self.state.reader_token:
            base = "net.epicnova.celestia-base"
            if self.path == f"/v1/channels/stable/{base}/latest":
                return Handler.do_GET(self)
            package = PACKAGE_ROUTE.fullmatch(self.path)
            if package and package[1] == base:
                with closing(sqlite3.connect(self.state.database)) as db, db:
                    current = db.execute("""SELECT version FROM releases WHERE package_id=? AND channel='stable'
                                            ORDER BY accepted_at DESC, rowid DESC LIMIT 1""", (base,)).fetchone()
                if current == (package[2],):
                    return Handler.do_GET(self)
        if self.path.startswith("/v1/fleet/artifact/"):
            try:
                Handler.do_GET(self)
            except (RuntimeError, OSError, sqlite3.Error):
                self.reply(503, {"error": "authorization_unavailable"})
        else:
            ControlHandler.do_GET(self)


def build(cfg):
    paths = [cfg[k] for k in ("catalog_token_file", "artifact_token_file", "upload_token_file")]
    if "base_token_file" in cfg:
        paths.append(cfg["base_token_file"])
    check_tokens(paths)
    if cfg.get("catalog_only") is True:
        if "keyring" in cfg or "fingerprint" in cfg:
            raise ValueError("Choose catalog-only or signed publication")
        verifier = None
    else:
        if not re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", cfg["fingerprint"]):
            raise ValueError("Supply the pinned release signer fingerprint")
        ring = Path(cfg["keyring"])
        if not ring.is_absolute() or not ring.is_file():
            raise ValueError("Missing release verification keyring")
        binary = Path(cfg.get("gpgv", "/usr/bin/gpgv"))
        mode = binary.lstat()
        if (not binary.is_absolute() or binary.name != "gpgv" or not stat.S_ISREG(mode.st_mode)
                or not os.access(binary, os.X_OK) or mode.st_uid not in (0, os.geteuid()) or mode.st_mode & 0o022):
            raise ValueError("Install a trusted gpgv executable")
        verifier = GpgPinnedVerifier(ring, cfg["fingerprint"], str(binary))
    state = State(Path(cfg["storage"]), Path(cfg["database"]), secret(cfg["upload_token_file"]),
                  secret(cfg["base_token_file"]) if "base_token_file" in cfg else "",
                  verifier, cfg.get("max_upload", 512 * 1024 * 1024))
    if "promotion_policy" in cfg or "promotion_stage" in cfg:
        from promotion import Ladder
        state.ladder = Ladder(cfg["promotion_policy"], cfg["promotion_stage"])
    state.fleet = Releases(cfg)
    service = PrivateServer(cfg, PackageHandler)
    service.state = state
    try:
        start_broker(cfg, "releases", state.fleet)
    except Exception:
        service.server_close()
        raise
    return service


def manage(cfg, item):
    endpoint = origin(cfg["origin"])
    if item["operation"] == "latest" and set(item) == {"operation", "role"}:
        return call(cfg, endpoint, "/v1/internal/catalog", {"role": name(item["role"])},
                    token=cfg["catalog_token_file"], mutual=True, timeout=6)
    if item["operation"] != "publish" or set(item) != {"operation", "bundle"}:
        raise ValueError()
    bundle = name(item["bundle"])
    root = Path(cfg["outbox"]).resolve(strict=True)
    release = root / bundle
    if release.resolve(strict=True).parent != root or release.is_symlink():
        raise ValueError()
    for path in ("release.json", "release.asc", "package.zip"):
        if (release / path).is_symlink() or not (release / path).is_file():
            raise ValueError()
    raw = (release / "release.json").read_bytes()
    signature = (release / "release.asc").read_bytes()
    manifest = json.loads(raw)
    validate_release(manifest)
    package, version = manifest["packageId"], manifest["version"]
    if not SAFE_ID.fullmatch(package) or not SAFE_VERSION.fullmatch(version):
        raise ValueError()
    url = urlsplit(endpoint)
    ctx = ssl.create_default_context(cafile=cfg["ca_file"])
    ctx.load_cert_chain(cfg["cert"], cfg["key"])
    conn = http.client.HTTPSConnection(url.hostname, url.port, context=ctx, timeout=90)
    try:
        with (release / "package.zip").open("rb") as stream:
            if (release / "package.zip").stat().st_size != manifest["package"]["size"]:
                raise ValueError()
            headers = {"Authorization": "Bearer " + secret(cfg["upload_token_file"]),
                       "Content-Type": "application/vnd.celestia.release+zip",
                       "Content-Length": str(manifest["package"]["size"]), "X-Celestia-Nonce": str(uuid.uuid4()),
                       "X-Celestia-Manifest": base64.b64encode(raw).decode(),
                       "X-Celestia-Signature": base64.b64encode(signature).decode()}
            conn.request("PUT", f"/v1/releases/{package}/{version}", stream, headers)
            reply = conn.getresponse()
            if reply.status != 201:
                raise RuntimeError("Publication rejected")
            return json.loads(reply.read(8192))
    finally:
        conn.close()


if __name__ == "__main__":
    launch(build, manage)
