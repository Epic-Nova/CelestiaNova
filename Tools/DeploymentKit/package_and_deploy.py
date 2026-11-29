#!/usr/bin/env python3
"""Interactive-source workflow invoked by CanvasCore's Package & Deploy action."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import sys

from celestia_release import (
    GpgPinnedVerifier,
    ReleaseError,
    YubiKeyOpenPgpSigner,
    canonical_json,
    pack,
    upload,
)


def write_status(path: pathlib.Path, phase: str, state: str, detail: str, **extra: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": "1.0",
        "phase": phase,
        "state": state,
        "detail": detail,
        "updatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        **extra,
    }
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_bytes(canonical_json(payload))
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Celestia Package & Deploy workflow")
    parser.add_argument("--config", required=True, type=pathlib.Path)
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        if config.get("enabled") is not True:
            raise ReleaseError("Package & Deploy is disabled until production trust and server settings are provisioned")
        status = pathlib.Path(config["statusFile"]).resolve()
        source_value = os.environ.get("CELESTIA_PACKAGE_SOURCE") if config.get("allowSourceOverride") else None
        source = pathlib.Path(source_value or config["source"]).resolve()
        deployment = pathlib.Path(config["deploymentManifest"]).resolve()
        artifact_directory = pathlib.Path(config["artifactDirectory"]).resolve()
        artifact_directory.mkdir(parents=True, exist_ok=True)
        version = json.loads(deployment.read_text(encoding="utf-8"))["version"]
        stem = f"{config['packageId']}-{version}"
        package = artifact_directory / f"{stem}.zip"
        release = artifact_directory / f"{stem}.release.json"
        signature = artifact_directory / f"{stem}.asc"
        write_status(status, "package", "running", "Building deterministic package")
        manifest = pack(source, deployment, package, release, config["channel"], config["targetPlatform"], config["minimumClientVersion"], int(config.get("expiresDays", 30)))
        write_status(status, "sign", "awaiting-hardware", "Insert/unlock the pinned YubiKey and confirm its touch request", packageHash=manifest["package"]["sha256"])
        signer = YubiKeyOpenPgpSigner(config["signingFingerprint"], config["cardSerial"])
        signer.sign(release, signature)
        verifier = GpgPinnedVerifier(pathlib.Path(config["publicKeyring"]), config["signingFingerprint"])
        verifier.verify(release, signature)
        write_status(status, "upload", "running", "Signature verified; uploading over TLS", packageHash=manifest["package"]["sha256"], signatureFingerprint=config["signingFingerprint"])
        response = upload(config["serverUrl"], config.get("tokenEnvironment", "CELESTIA_RELEASE_TOKEN"), release, signature, package, int(config.get("uploadTimeoutSeconds", 60)))
        write_status(status, "complete", "accepted", "Release server accepted the signed package", packageHash=manifest["package"]["sha256"], server=response)
        return 0
    except (OSError, KeyError, ValueError, json.JSONDecodeError, ReleaseError) as exc:
        try:
            config_value = locals().get("config", {})
            status_value = config_value.get("statusFile") if isinstance(config_value, dict) else None
            if status_value:
                write_status(pathlib.Path(status_value).resolve(), "failed", "rejected", str(exc))
        except Exception:
            pass
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
