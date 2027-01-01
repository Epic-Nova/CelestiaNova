#!/usr/bin/env python3
"""Celestia Nova release packaging, signing, verification and installation.

Production signing is deliberately limited to an OpenPGP smart-card key.  The
software signer in this module is private to the test suite and is never
exposed by the CLI.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse
import uuid
import zipfile
from typing import Any, Iterable, Protocol


FORMAT_VERSION = "1.0"
PACKAGE_MANIFEST = "celestia/deployment.json"
PACKAGE_CHECKSUMS = "celestia/SHA256SUMS"
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,127}$")
SAFE_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")
ALLOWED_CHANNELS = {"stable", "beta", "canary"}
ALLOWED_OPERATIONS = {"compose-config", "compose-build", "compose-up", "laravel-migrate"}
EXCLUDED_PARTS = {".git", ".idea", ".vscode", "node_modules", "vendor", "__pycache__"}
EXCLUDED_NAMES = {".env", ".DS_Store", "Thumbs.db", "public/hot", ".phpunit.result.cache", "maill_list.txt"}


class ReleaseError(RuntimeError):
    pass


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def read_json(path: pathlib.Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ReleaseError(f"Expected a JSON object in {path}")
    return value


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_time(value: str) -> dt.datetime:
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReleaseError(f"Invalid RFC3339 timestamp: {value}") from exc
    if parsed.tzinfo is None:
        raise ReleaseError(f"Timestamp must contain a timezone: {value}")
    return parsed.astimezone(dt.timezone.utc)


def validate_deployment(manifest: dict[str, Any]) -> None:
    required = {"schemaVersion", "packageId", "version", "runtime", "artifacts", "operations", "healthChecks", "secrets"}
    missing = sorted(required - manifest.keys())
    if missing:
        raise ReleaseError(f"Deployment manifest is missing: {', '.join(missing)}")
    if manifest["schemaVersion"] != FORMAT_VERSION:
        raise ReleaseError("Unsupported deployment manifest version")
    if not SAFE_ID.fullmatch(str(manifest["packageId"])):
        raise ReleaseError("Invalid packageId")
    if not SAFE_VERSION.fullmatch(str(manifest["version"])):
        raise ReleaseError("Version must be SemVer")
    runtime = manifest["runtime"]
    if isinstance(runtime, dict) and runtime.get("kind") == "dashboard-extension":
        if (set(runtime) != {"kind", "surface", "sha256"} or
                runtime["surface"] not in ("auth", "dns", "vpn", "sites", "services") or
                not re.fullmatch("[a-f0-9]{64}", str(runtime["sha256"])) or
                manifest["operations"] != [] or manifest["healthChecks"] != [{"kind": "extension-digest"}] or
                manifest["secrets"] != {"mode": "external-env-file", "requiredKeys": []}):
            raise ReleaseError("Invalid dashboard package")
        return
    if isinstance(runtime, dict) and runtime.get("kind") == "celestia-image":
        if (set(runtime) != {"kind", "imageId"} or manifest["packageId"] != "net.epicnova.celestia-base"
                or not re.fullmatch("sha256:[0-9a-f]{64}", str(runtime["imageId"]))
                or manifest["operations"] != [] or manifest["healthChecks"] != [{"kind": "image-id"}]
                or manifest["secrets"] != {"mode": "external-env-file", "requiredKeys": []}):
            raise ReleaseError("Invalid Celestia base image")
        return
    if isinstance(runtime, dict) and runtime.get("kind") == "celestia-role":
        ids = runtime.get("extensions")
        if (set(runtime) != {"kind", "abi", "extensions"} or runtime["abi"] != "nova-linux-1"
                or not isinstance(ids, list) or not ids or len(ids) > 512
                or not all(isinstance(item, str) and SAFE_ID.fullmatch(item) for item in ids)
                or len(set(ids)) != len(ids) or manifest["operations"] != []
                or manifest["healthChecks"] != [{"kind": "nova-status"}]
                or manifest["secrets"] != {"mode": "external-env-file", "requiredKeys": []}):
            raise ReleaseError("Invalid Celestia role contract")
        return
    if not isinstance(runtime, dict) or runtime.get("kind") != "docker-compose":
        raise ReleaseError("Only the allowlisted docker-compose runtime is supported")
    compose_files = runtime.get("composeFiles")
    if not isinstance(compose_files, list) or not compose_files:
        raise ReleaseError("runtime.composeFiles must be a non-empty list")
    for name in compose_files:
        safe_relative_path(str(name))
    if not isinstance(manifest["operations"], list):
        raise ReleaseError("operations must be a list")
    for operation in manifest["operations"]:
        if not isinstance(operation, dict) or operation.get("kind") not in ALLOWED_OPERATIONS:
            raise ReleaseError(f"Operation is not allowlisted: {operation!r}")
        args = operation.get("args", [])
        if not isinstance(args, list) or any(not isinstance(arg, str) or len(arg) > 128 for arg in args):
            raise ReleaseError("Operation args must be bounded strings")
    secrets = manifest["secrets"]
    if not isinstance(secrets, dict) or secrets.get("mode") != "external-env-file":
        raise ReleaseError("Secrets must use external-env-file mode")
    if any(key.lower() in {"value", "secret", "password", "token", "privatekey"} for key in secrets):
        raise ReleaseError("Secret values must never be embedded in a deployment manifest")
    for check in manifest["healthChecks"]:
        if check.get("kind") not in {"compose-service", "http"}:
            raise ReleaseError("Healthcheck kind is not allowlisted")
        if check.get("kind") == "http" and not str(check.get("url", "")).startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise ReleaseError("HTTP healthchecks must use HTTPS (except loopback)")


def validate_release(manifest: dict[str, Any], now: dt.datetime | None = None) -> None:
    required = {"schemaVersion", "packageId", "version", "channel", "targetPlatform", "package", "minimumClientVersion", "createdAt", "expiresAt", "deploymentManifestSha256", "rollback", "migration"}
    missing = sorted(required - manifest.keys())
    if missing:
        raise ReleaseError(f"Release manifest is missing: {', '.join(missing)}")
    if manifest["schemaVersion"] != FORMAT_VERSION or not SAFE_ID.fullmatch(str(manifest["packageId"])):
        raise ReleaseError("Invalid release identity")
    if not SAFE_VERSION.fullmatch(str(manifest["version"])) or manifest["channel"] not in ALLOWED_CHANNELS:
        raise ReleaseError("Invalid version or channel")
    package = manifest["package"]
    if not isinstance(package, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(package.get("sha256", ""))):
        raise ReleaseError("Invalid package hash")
    if not isinstance(package.get("size"), int) or not 0 < package["size"] <= 2 * 1024 * 1024 * 1024:
        raise ReleaseError("Invalid package size")
    created = parse_time(str(manifest["createdAt"]))
    expires = parse_time(str(manifest["expiresAt"]))
    current = now or dt.datetime.now(dt.timezone.utc)
    if expires <= created or expires <= current:
        raise ReleaseError("Release manifest has expired or has an invalid validity window")
    if created > current + dt.timedelta(minutes=10):
        raise ReleaseError("Release timestamp is too far in the future")
    if manifest["migration"].get("policy") not in {"none", "forward-only"}:
        raise ReleaseError("Unsupported migration policy")


def safe_relative_path(value: str) -> pathlib.PurePosixPath:
    path = pathlib.PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ReleaseError(f"Unsafe relative path: {value}")
    return path


def included_files(source: pathlib.Path) -> Iterable[pathlib.Path]:
    for path in sorted(source.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(source)
        posix = relative.as_posix()
        if any(part in EXCLUDED_PARTS for part in relative.parts) or posix in EXCLUDED_NAMES:
            continue
        if posix.startswith("storage/logs/") or posix.startswith("storage/framework/cache/") or posix.startswith("storage/framework/sessions/"):
            continue
        yield path


def zip_bytes(path: pathlib.Path) -> bytes:
    return path.read_bytes()


def pack(source: pathlib.Path, deployment_path: pathlib.Path, output: pathlib.Path, release_output: pathlib.Path, channel: str, platform: str, min_client: str, expires_days: int) -> dict[str, Any]:
    deployment = read_json(deployment_path)
    validate_deployment(deployment)
    if channel not in ALLOWED_CHANNELS:
        raise ReleaseError("Unsupported channel")
    output.parent.mkdir(parents=True, exist_ok=True)
    checksums: list[str] = []
    epoch = (1980, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in included_files(source):
            relative = path.relative_to(source).as_posix()
            data = zip_bytes(path)
            checksums.append(f"{hashlib.sha256(data).hexdigest()}  payload/{relative}")
            info = zipfile.ZipInfo(f"payload/{relative}", epoch)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        deployment_bytes = canonical_json(deployment)
        info = zipfile.ZipInfo(PACKAGE_MANIFEST, epoch)
        info.external_attr = 0o100644 << 16
        archive.writestr(info, deployment_bytes, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        checksums.append(f"{hashlib.sha256(deployment_bytes).hexdigest()}  {PACKAGE_MANIFEST}")
        checksum_bytes = ("\n".join(checksums) + "\n").encode("utf-8")
        info = zipfile.ZipInfo(PACKAGE_CHECKSUMS, epoch)
        info.external_attr = 0o100644 << 16
        archive.writestr(info, checksum_bytes, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    release = {
        "schemaVersion": FORMAT_VERSION,
        "packageId": deployment["packageId"],
        "version": deployment["version"],
        "channel": channel,
        "targetPlatform": platform,
        "minimumClientVersion": min_client,
        "createdAt": now.isoformat().replace("+00:00", "Z"),
        "expiresAt": (now + dt.timedelta(days=expires_days)).isoformat().replace("+00:00", "Z"),
        "deploymentManifestSha256": hashlib.sha256(deployment_bytes).hexdigest(),
        "package": {"file": output.name, "sha256": sha256_file(output), "size": output.stat().st_size},
        "rollback": deployment.get("rollback", {"supported": True, "retainReleases": 5}),
        "migration": deployment.get("migration", {"policy": "none"}),
    }
    validate_release(release, now)
    release_output.write_bytes(canonical_json(release))
    return release


class ReleaseSigner(Protocol):
    def sign(self, manifest: pathlib.Path, signature: pathlib.Path) -> None: ...


class ReleaseVerifier(Protocol):
    def verify(self, manifest: pathlib.Path, signature: pathlib.Path) -> None: ...


@dataclasses.dataclass
class YubiKeyOpenPgpSigner:
    fingerprint: str
    card_serial: str
    gpg: str = "gpg"

    def sign(self, manifest: pathlib.Path, signature: pathlib.Path) -> None:
        card = subprocess.run([self.gpg, "--batch", "--with-colons", "--card-status"], capture_output=True, text=True, check=False)
        if card.returncode != 0:
            raise ReleaseError("Required YubiKey is not inserted or OpenPGP is unavailable")
        normalized = card.stdout.replace(" ", "").upper()
        if self.card_serial.replace(" ", "").upper() not in normalized or self.fingerprint.replace(" ", "").upper() not in normalized:
            raise ReleaseError("Inserted YubiKey does not match the pinned card serial and release fingerprint")
        command = [self.gpg, "--batch", "--yes", "--armor", "--local-user", self.fingerprint, "--output", str(signature), "--detach-sign", str(manifest)]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise ReleaseError("YubiKey signing failed; PIN entry and physical touch are required: " + result.stderr.strip())


@dataclasses.dataclass
class GpgPinnedVerifier:
    keyring: pathlib.Path
    fingerprint: str
    gpgv: str = "gpgv"

    def verify(self, manifest: pathlib.Path, signature: pathlib.Path) -> None:
        result = subprocess.run([self.gpgv, "--status-fd", "1", "--keyring", str(self.keyring), str(signature), str(manifest)], capture_output=True, text=True, check=False)
        expected = self.fingerprint.replace(" ", "").upper()
        valid = any(line.startswith("[GNUPG:] VALIDSIG ") and line.split()[2].upper() == expected for line in result.stdout.splitlines())
        if result.returncode != 0 or not valid:
            raise ReleaseError("Signature is invalid or was not made by the pinned release key")


@dataclasses.dataclass
class TestHmacSigner:
    """Software-only test double. Not reachable from the production CLI."""
    key: bytes

    def sign(self, manifest: pathlib.Path, signature: pathlib.Path) -> None:
        signature.write_text(hmac.new(self.key, manifest.read_bytes(), hashlib.sha256).hexdigest(), encoding="ascii")

    def verify(self, manifest: pathlib.Path, signature: pathlib.Path) -> None:
        expected = hmac.new(self.key, manifest.read_bytes(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature.read_text(encoding="ascii")):
            raise ReleaseError("Test signature is invalid")


class RuntimeExecutor:
    def run(self, command: list[str], cwd: pathlib.Path, env: dict[str, str]) -> None:
        result = subprocess.run(command, cwd=cwd, env=env, text=True, check=False)
        if result.returncode != 0:
            raise ReleaseError(f"Runtime command failed ({result.returncode}): {' '.join(command)}")


def compose_command(deployment: dict[str, Any], operation: dict[str, Any], env_file: pathlib.Path) -> list[str]:
    runtime = deployment["runtime"]
    command = ["docker", "compose", "--project-name", runtime["projectName"], "--env-file", str(env_file)]
    for compose_file in runtime["composeFiles"]:
        command.extend(["--file", compose_file])
    profiles = runtime.get("profiles", [])
    for profile in profiles:
        command.extend(["--profile", profile])
    kind = operation["kind"]
    args = operation.get("args", [])
    if kind == "compose-config": command.extend(["config", "--quiet"])
    elif kind == "compose-build": command.extend(["build", "--pull"] + args)
    elif kind == "compose-up": command.extend(["up", "--detach", "--remove-orphans"] + args)
    elif kind == "laravel-migrate": command.extend(["exec", "-T", operation.get("service", "app"), "php", "artisan", "migrate", "--force", "--no-interaction"] + args)
    else: raise ReleaseError(f"Operation is not allowlisted: {kind}")
    return command


def safe_extract(package: pathlib.Path, destination: pathlib.Path) -> dict[str, Any]:
    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        if len(names) > 100_000:
            raise ReleaseError("Package contains too many entries")
        total = 0
        for info in archive.infolist():
            safe_relative_path(info.filename)
            if info.is_dir():
                continue
            total += info.file_size
            if total > 4 * 1024 * 1024 * 1024:
                raise ReleaseError("Uncompressed package is too large")
            mode = info.external_attr >> 16
            if mode & 0o170000 == 0o120000:
                raise ReleaseError("Symbolic links are not allowed in packages")
        if PACKAGE_MANIFEST not in names or PACKAGE_CHECKSUMS not in names:
            raise ReleaseError("Package metadata is incomplete")
        archive.extractall(destination)
    deployment_path = destination / PACKAGE_MANIFEST
    deployment = read_json(deployment_path)
    validate_deployment(deployment)
    expected: dict[str, str] = {}
    for line in (destination / PACKAGE_CHECKSUMS).read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        safe_relative_path(name)
        expected[name] = digest
    actual_files = {path.relative_to(destination).as_posix() for path in destination.rglob("*") if path.is_file() and path.relative_to(destination).as_posix() != PACKAGE_CHECKSUMS}
    if actual_files != set(expected):
        raise ReleaseError("Package file set does not match checksums")
    for name, digest in expected.items():
        if sha256_file(destination / pathlib.PurePosixPath(name)) != digest:
            raise ReleaseError(f"Checksum mismatch: {name}")
    runtime = deployment["runtime"]
    if runtime["kind"] == "dashboard-extension":
        spec = read_json(destination / "payload/extension.json")
        digest = runtime["sha256"]
        if (spec.get("id") != deployment["packageId"] or spec.get("version") != deployment["version"] or
                spec.get("surface") != runtime["surface"] or spec.get("sha256") != digest or
                sha256_file(destination / "payload" / (digest + ".js")) != digest):
            raise ReleaseError("Dashboard identity or digest mismatch")
    return deployment


def version_tuple(value: str) -> tuple[int, int, int]:
    base = value.split("-", 1)[0].split("+", 1)[0]
    return tuple(int(part) for part in base.split("."))  # type: ignore[return-value]


def install(release_path: pathlib.Path, signature: pathlib.Path, package: pathlib.Path, root: pathlib.Path, env_file: pathlib.Path, verifier: ReleaseVerifier, executor: RuntimeExecutor | None = None, health_runner: Any | None = None) -> dict[str, Any]:
    release = read_json(release_path)
    validate_release(release)
    verifier.verify(release_path, signature)
    if package.stat().st_size != release["package"]["size"] or sha256_file(package) != release["package"]["sha256"]:
        raise ReleaseError("Package size or hash does not match the signed manifest")
    if not env_file.is_file():
        raise ReleaseError("External environment file is missing")
    state_path = root / "state.json"
    state = read_json(state_path) if state_path.exists() else {"packages": {}}
    previous_version = state.get("packages", {}).get(release["packageId"], {}).get("version")
    if previous_version and version_tuple(release["version"]) <= version_tuple(previous_version):
        raise ReleaseError("Anti-replay policy rejected a non-monotonic version")
    releases = root / "releases" / release["packageId"]
    target = releases / release["version"]
    staging = releases / f".{release['version']}.staging-{uuid.uuid4().hex}"
    releases.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise ReleaseError("Release directory already exists")
    previous_target = None
    current = root / "current" / release["packageId"]
    pointer = root / "current" / f"{release['packageId']}.json"
    if current.is_symlink():
        previous_target = current.resolve()
    elif pointer.exists():
        previous_pointer = read_json(pointer)
        candidate = pathlib.Path(previous_pointer.get("path", ""))
        if candidate.exists():
            previous_target = candidate
    executor = executor or RuntimeExecutor()
    audit = root / "audit.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    try:
        deployment = safe_extract(package, staging)
        if deployment["runtime"]["kind"] != "docker-compose":
            raise ReleaseError("Use the elected fleet controller for role installation")
        if hashlib.sha256(canonical_json(deployment)).hexdigest() != release["deploymentManifestSha256"]:
            raise ReleaseError("Deployment manifest hash does not match signed release")
        configured_keys = {
            line.split("=", 1)[0].strip()
            for line in env_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#") and "=" in line
        }
        missing_secrets = sorted(set(deployment["secrets"].get("requiredKeys", [])) - configured_keys)
        if missing_secrets:
            raise ReleaseError("External environment file is missing required keys: " + ", ".join(missing_secrets))
        payload = staging / "payload"
        env_link = payload / ".env"
        try:
            env_link.symlink_to(env_file.resolve())
        except OSError:
            shutil.copyfile(env_file, env_link)
            os.chmod(env_link, 0o600)
        runtime_env = os.environ.copy()
        runtime_env["CELESTIA_RELEASE_ID"] = release["version"]
        for operation in deployment["operations"]:
            executor.run(compose_command(deployment, operation, env_file), payload, runtime_env)
        for check in deployment["healthChecks"]:
            if health_runner:
                health_runner(check, payload)
            elif check["kind"] == "compose-service":
                command = ["docker", "compose", "--project-name", deployment["runtime"]["projectName"], "--env-file", str(env_file)]
                for name in deployment["runtime"]["composeFiles"]: command.extend(["--file", name])
                command.extend(["exec", "-T", check.get("service", "app"), "php", "artisan", "about"])
                executor.run(command, payload, runtime_env)
            else:
                request = urllib.request.Request(check["url"], method="GET")
                with urllib.request.urlopen(request, timeout=int(check.get("timeoutSeconds", 10))) as response:
                    if response.status != int(check.get("expectedStatus", 200)): raise ReleaseError("HTTP healthcheck returned an unexpected status")
        staging.rename(target)
        current.parent.mkdir(parents=True, exist_ok=True)
        pointer_replacement = pointer.with_suffix(".json.new")
        pointer_replacement.write_bytes(canonical_json({"packageId": release["packageId"], "version": release["version"], "path": str(target)}))
        os.replace(pointer_replacement, pointer)
        replacement = current.with_name(current.name + ".new")
        if replacement.exists() or replacement.is_symlink(): replacement.unlink()
        replacement.symlink_to(target, target_is_directory=True)
        if current.exists() or current.is_symlink():
            current.unlink()
        os.replace(replacement, current)
        state.setdefault("packages", {})[release["packageId"]] = {"version": release["version"], "channel": release["channel"], "installedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "previous": previous_version}
        state_path.write_bytes(canonical_json(state))
        event = {"event": "install", "packageId": release["packageId"], "version": release["version"], "result": "healthy", "at": dt.datetime.now(dt.timezone.utc).isoformat()}
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        if previous_target and previous_target.exists():
            previous_deployment = read_json(previous_target / PACKAGE_MANIFEST)
            previous_payload = previous_target / "payload"
            runtime_env = os.environ.copy()
            for operation in previous_deployment["operations"]:
                if operation["kind"] in {"compose-config", "compose-up"}:
                    executor.run(compose_command(previous_deployment, operation, env_file), previous_payload, runtime_env)
        event = {"event": "install", "packageId": release.get("packageId"), "version": release.get("version"), "result": "rolled-back", "error": str(exc), "at": dt.datetime.now(dt.timezone.utc).isoformat()}
        with audit.open("a", encoding="utf-8") as handle: handle.write(canonical_json(event).decode("utf-8"))
        raise
    with audit.open("a", encoding="utf-8") as handle: handle.write(canonical_json(event).decode("utf-8"))
    return event


class NoReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ReleaseError("Release endpoints must not redirect bearer credentials")


def release_request(request, timeout):
    handlers = [NoReleaseRedirect()]
    cert, key = os.getenv("CELESTIA_RELEASE_CERT"), os.getenv("CELESTIA_RELEASE_KEY")
    if cert or key:
        if not cert or not key:
            raise ReleaseError("Both certificate and key are required for mTLS")
        context = ssl.create_default_context(cafile=os.getenv("CELESTIA_RELEASE_CA"))
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(cert, key)
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def upload(server: str, token_env: str, release: pathlib.Path, signature: pathlib.Path, package: pathlib.Path, timeout: int) -> dict[str, Any]:
    if not server.startswith("https://"):
        raise ReleaseError("Uploads require HTTPS")
    token = os.environ.get(token_env)
    if not token:
        raise ReleaseError(f"Bearer token is missing from environment variable {token_env}")
    manifest = read_json(release)
    url = f"{server.rstrip('/')}/v1/releases/{manifest['packageId']}/{manifest['version']}"
    request = urllib.request.Request(url, data=package.read_bytes(), method="PUT", headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/vnd.celestia.release+zip",
        "Content-Length": str(package.stat().st_size),
        "X-Celestia-Nonce": str(uuid.uuid4()),
        "X-Celestia-Manifest": base64.b64encode(release.read_bytes()).decode("ascii"),
        "X-Celestia-Signature": base64.b64encode(signature.read_bytes()).decode("ascii"),
    })
    try:
        with release_request(request, timeout) as response:
            return json.loads(response.read())
    except urllib.error.URLError as exc:
        raise ReleaseError(f"Upload failed: {exc}") from exc


def fetch_update(server: str, package_id: str, channel: str, token_env: str, output: pathlib.Path, verifier: ReleaseVerifier, timeout: int = 60) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    if not server.startswith("https://") or not SAFE_ID.fullmatch(package_id) or channel not in ALLOWED_CHANNELS:
        raise ReleaseError("Update checks require HTTPS and a valid package/channel")
    token = os.environ.get(token_env)
    if not token:
        raise ReleaseError(f"Reader token is missing from environment variable {token_env}")
    headers = {"Authorization": f"Bearer {token}"}
    metadata_url = f"{server.rstrip('/')}/v1/channels/{channel}/{package_id}/latest"
    try:
        with release_request(urllib.request.Request(metadata_url, headers=headers), timeout) as response:
            metadata = json.loads(response.read())
        manifest_bytes = base64.b64decode(metadata["manifest"], validate=True)
        signature_bytes = base64.b64decode(metadata["signature"], validate=True)
        package_url = urllib.parse.urljoin(server.rstrip("/") + "/", metadata["packageUrl"])
        if (urllib.parse.urlparse(package_url).scheme != "https"
                or urllib.parse.urlparse(package_url).netloc != urllib.parse.urlparse(server).netloc):
            raise ReleaseError("Release server attempted a cross-origin package redirect")
        output.mkdir(parents=True, exist_ok=True)
        release_path = output / "release.json"; signature_path = output / "release.asc"; package_path = output / "package.zip"
        release_path.write_bytes(manifest_bytes); signature_path.write_bytes(signature_bytes)
        release = read_json(release_path); validate_release(release); verifier.verify(release_path, signature_path)
        if release["packageId"] != package_id or release["channel"] != channel:
            raise ReleaseError("Release channel or package mismatch")
        with release_request(urllib.request.Request(package_url, headers=headers), timeout) as response, package_path.open("wb") as handle:
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > release["package"]["size"]: raise ReleaseError("Downloaded package exceeded the signed size")
                handle.write(chunk)
        if package_path.stat().st_size != release["package"]["size"] or sha256_file(package_path) != release["package"]["sha256"]:
            raise ReleaseError("Downloaded package does not match the signed manifest")
        return release_path, signature_path, package_path
    except (urllib.error.URLError, KeyError, ValueError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"Update check failed: {exc}") from exc


def rollback(package_id: str, root: pathlib.Path, env_file: pathlib.Path, executor: RuntimeExecutor | None = None) -> dict[str, Any]:
    if not SAFE_ID.fullmatch(package_id):
        raise ReleaseError("Invalid packageId")
    state_path = root / "state.json"
    state = read_json(state_path)
    installed = state.get("packages", {}).get(package_id)
    if not installed or not installed.get("previous"):
        raise ReleaseError("No verified previous release is recorded")
    previous_version = installed["previous"]
    target = root / "releases" / package_id / previous_version
    deployment_path = target / PACKAGE_MANIFEST
    payload = target / "payload"
    if not deployment_path.is_file() or not payload.is_dir():
        raise ReleaseError("Previous verified release is incomplete")
    deployment = read_json(deployment_path)
    validate_deployment(deployment)
    executor = executor or RuntimeExecutor()
    runtime_env = os.environ.copy()
    for operation in deployment["operations"]:
        if operation["kind"] in {"compose-config", "compose-up"}:
            executor.run(compose_command(deployment, operation, env_file), payload, runtime_env)
    pointer = root / "current" / f"{package_id}.json"
    replacement = pointer.with_suffix(".json.new")
    replacement.write_bytes(canonical_json({"packageId": package_id, "version": previous_version, "path": str(target)}))
    os.replace(replacement, pointer)
    installed["version"], installed["previous"] = previous_version, installed["version"]
    installed["rolledBackAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
    state_path.write_bytes(canonical_json(state))
    event = {"event": "rollback", "packageId": package_id, "version": previous_version, "result": "activated", "at": installed["rolledBackAt"]}
    with (root / "audit.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(canonical_json(event).decode("utf-8"))
    return event


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Celestia Nova secure release tool")
    sub = parser.add_subparsers(dest="command", required=True)
    validate_p = sub.add_parser("validate")
    validate_p.add_argument("manifest", type=pathlib.Path)
    pack_p = sub.add_parser("pack")
    pack_p.add_argument("--source", required=True, type=pathlib.Path); pack_p.add_argument("--deployment", required=True, type=pathlib.Path)
    pack_p.add_argument("--output", required=True, type=pathlib.Path); pack_p.add_argument("--release-output", required=True, type=pathlib.Path)
    pack_p.add_argument("--channel", default="stable", choices=sorted(ALLOWED_CHANNELS)); pack_p.add_argument("--platform", default="linux-amd64")
    pack_p.add_argument("--minimum-client-version", default="1.0.0"); pack_p.add_argument("--expires-days", type=int, default=30)
    sign_p = sub.add_parser("sign-yubikey")
    sign_p.add_argument("manifest", type=pathlib.Path); sign_p.add_argument("--signature", required=True, type=pathlib.Path)
    sign_p.add_argument("--fingerprint", required=True); sign_p.add_argument("--card-serial", required=True)
    verify_p = sub.add_parser("verify")
    verify_p.add_argument("manifest", type=pathlib.Path); verify_p.add_argument("signature", type=pathlib.Path)
    verify_p.add_argument("--keyring", required=True, type=pathlib.Path); verify_p.add_argument("--fingerprint", required=True)
    upload_p = sub.add_parser("upload")
    upload_p.add_argument("--server", required=True); upload_p.add_argument("--token-env", default="CELESTIA_RELEASE_TOKEN")
    upload_p.add_argument("--manifest", required=True, type=pathlib.Path); upload_p.add_argument("--signature", required=True, type=pathlib.Path); upload_p.add_argument("--package", required=True, type=pathlib.Path); upload_p.add_argument("--timeout", type=int, default=60)
    install_p = sub.add_parser("install")
    install_p.add_argument("--manifest", required=True, type=pathlib.Path); install_p.add_argument("--signature", required=True, type=pathlib.Path); install_p.add_argument("--package", required=True, type=pathlib.Path)
    install_p.add_argument("--root", required=True, type=pathlib.Path); install_p.add_argument("--env-file", required=True, type=pathlib.Path)
    install_p.add_argument("--keyring", required=True, type=pathlib.Path); install_p.add_argument("--fingerprint", required=True)
    rollback_p = sub.add_parser("rollback")
    rollback_p.add_argument("--package-id", required=True); rollback_p.add_argument("--root", required=True, type=pathlib.Path); rollback_p.add_argument("--env-file", required=True, type=pathlib.Path)
    status_p = sub.add_parser("status"); status_p.add_argument("--root", required=True, type=pathlib.Path)
    update_p = sub.add_parser("update")
    update_p.add_argument("--server", required=True); update_p.add_argument("--package-id", required=True); update_p.add_argument("--channel", default="stable", choices=sorted(ALLOWED_CHANNELS))
    update_p.add_argument("--reader-token-env", default="CELESTIA_RELEASE_READER_TOKEN"); update_p.add_argument("--download-dir", required=True, type=pathlib.Path)
    update_p.add_argument("--root", required=True, type=pathlib.Path); update_p.add_argument("--env-file", required=True, type=pathlib.Path)
    update_p.add_argument("--keyring", required=True, type=pathlib.Path); update_p.add_argument("--fingerprint", required=True); update_p.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            value = read_json(args.manifest)
            (validate_release if "package" in value and "createdAt" in value else validate_deployment)(value)
        elif args.command == "pack":
            pack(args.source, args.deployment, args.output, args.release_output, args.channel, args.platform, args.minimum_client_version, args.expires_days)
        elif args.command == "sign-yubikey":
            validate_release(read_json(args.manifest)); YubiKeyOpenPgpSigner(args.fingerprint, args.card_serial).sign(args.manifest, args.signature)
        elif args.command == "verify":
            validate_release(read_json(args.manifest)); GpgPinnedVerifier(args.keyring, args.fingerprint).verify(args.manifest, args.signature)
        elif args.command == "upload":
            print(json.dumps(upload(args.server, args.token_env, args.manifest, args.signature, args.package, args.timeout), indent=2))
        elif args.command == "install":
            event = install(args.manifest, args.signature, args.package, args.root, args.env_file, GpgPinnedVerifier(args.keyring, args.fingerprint))
            print(json.dumps(event, indent=2))
        elif args.command == "rollback":
            print(json.dumps(rollback(args.package_id, args.root, args.env_file), indent=2))
        elif args.command == "status":
            state = read_json(args.root / "state.json") if (args.root / "state.json").exists() else {"packages": {}}
            print(json.dumps(state, indent=2))
        elif args.command == "update":
            verifier = GpgPinnedVerifier(args.keyring, args.fingerprint)
            release, signature, package = fetch_update(args.server, args.package_id, args.channel, args.reader_token_env, args.download_dir, verifier, args.timeout)
            print(json.dumps(install(release, signature, package, args.root, args.env_file, verifier), indent=2))
        return 0
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
