"""Package or verify and import the empty Ubuntu image using the release channel."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile

from celestia_release import (GpgPinnedVerifier, ReleaseError, canonical_json, fetch_update, pack, read_json,
                              safe_extract, sha256_file, validate_release, version_tuple)

PACKAGE = "net.epicnova.celestia-base"


def build(image, version, out):
    image_id = subprocess.check_output(["docker", "image", "inspect", "-f", "{{.Id}}", image], text=True).strip()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        payload = root / "payload"
        payload.mkdir()
        subprocess.run(["docker", "image", "save", "-o", str(payload / "ubuntu.tar"), image_id], check=True)
        manifest = root / "deployment.json"
        manifest.write_bytes(canonical_json({
            "schemaVersion": "1.0", "packageId": PACKAGE, "version": version,
            "runtime": {"kind": "celestia-image", "imageId": image_id},
            "artifacts": [], "operations": [], "healthChecks": [{"kind": "image-id"}],
            "secrets": {"mode": "external-env-file", "requiredKeys": []},
        }))
        pack(payload, manifest, out / "package.zip", out / "release.json", "stable", "linux-amd64", "1.0.0", 30)
    return image_id


def load(directory, verifier, expected_version):
    meta = directory / "release.json"
    verifier.verify(meta, directory / "release.asc")
    release = read_json(meta)
    validate_release(release)
    archive = directory / "package.zip"
    if (release["packageId"] != PACKAGE or release["version"] != expected_version
            or release["channel"] != "stable" or release["targetPlatform"] != "linux-amd64"
            or version_tuple(release["minimumClientVersion"]) > (1, 0, 0)
            or release["package"]["size"] != archive.stat().st_size
            or release["package"]["sha256"] != sha256_file(archive)):
        raise ReleaseError("Unexpected base image release")
    with tempfile.TemporaryDirectory() as tmp:
        deployment = safe_extract(archive, Path(tmp))
        if (deployment["runtime"]["kind"] != "celestia-image" or deployment["version"] != expected_version
                or hashlib.sha256(canonical_json(deployment)).hexdigest() != release["deploymentManifestSha256"]):
            raise ReleaseError("Unexpected image manifest")
        subprocess.run(["docker", "image", "load", "-i", str(Path(tmp) / "payload/ubuntu.tar")], check=True)
        image_id = deployment["runtime"]["imageId"]
        subprocess.run(["docker", "image", "inspect", image_id], check=True, stdout=subprocess.DEVNULL)
        return image_id


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_subparsers(dest="action", required=True)
    create = mode.add_parser("pack")
    create.add_argument("image")
    create.add_argument("version")
    create.add_argument("directory", type=Path)
    install = mode.add_parser("load")
    install.add_argument("directory", type=Path)
    install.add_argument("version")
    install.add_argument("--keyring", required=True, type=Path)
    install.add_argument("--fingerprint", required=True)
    install.add_argument("--server", help="Fetch the signed stable image before loading")
    install.add_argument("--reader-token-env", default="CELESTIA_RELEASE_READER_TOKEN")
    args = cli.parse_args()
    if args.action == "pack":
        print(build(args.image, args.version, args.directory))
    else:
        verifier = GpgPinnedVerifier(args.keyring, args.fingerprint)
        if args.server:
            fetch_update(args.server, PACKAGE, "stable", args.reader_token_env, args.directory, verifier)
        print(load(args.directory, verifier, args.version))
