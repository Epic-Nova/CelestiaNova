"""Pack one CMake shipping profile with its complete runtime dependency closure."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import tempfile

from celestia_release import (ReleaseError, canonical_json, included_files, pack, read_json,
                              safe_extract, sha256_file, validate_release, version_tuple)

CLIENT = "1.0.0"


def descriptors(root):
    for path in (root / "Extensions").rglob("*.json"):
        item = json.loads(path.read_bytes())
        if isinstance(item, dict) and {"file", "id", "autostart"} <= item.keys():
            yield path, item


def check_tree(root, ids):
    if not (root / "bin/CelestiaNova").is_file():
        raise ReleaseError("Missing CelestiaNova")
    seen = set()
    for _, item in descriptors(root):
        name = item["file"]
        if (item["id"] in seen or not re.fullmatch(r"lib[\w.-]+\.so", name)
                or not (root / "Binaries" / name).is_file()
                or not set(item.get("dependencies", [])).issubset(ids)):
            raise ReleaseError("Incomplete or ambiguous extension dependency closure")
        seen.add(item["id"])
    if seen != set(ids):
        raise ReleaseError("Shipping profile and descriptors differ")


def build(source, profile, package, version, out, channel="stable"):
    ids = read_json(profile)["extensions"]
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "tree"
        for path in included_files(source):
            rel = path.relative_to(source)
            if rel.parts[0] not in {"bin", "Binaries", "Content", "Extensions", "share"}:
                continue
            if (path.name.startswith(".env") or path.suffix in {".pem", ".key", ".p12"}
                    or "credentials" in rel.parts):
                raise ReleaseError("Credential-like file in shipping tree")
            (root / rel.parent).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, root / rel)
        for path, item in descriptors(root):
            name = item["file"]
            if not re.fullmatch(r"lib[\w.-]+\.so", name):
                raise ReleaseError("Invalid descriptor library")
            lib = root / "Binaries" / name
            if not lib.exists():
                shutil.copyfile(lib.with_name(lib.stem + "-Production.so"), lib)
            # Enable only the extensions in this signed role and its closure.
            item["autostart"] = True
            path.write_bytes(canonical_json(item))
        check_tree(root, ids)
        deployment = Path(temp) / "deployment.json"
        deployment.write_bytes(canonical_json({
            "schemaVersion": "1.0", "packageId": package, "version": version,
            "runtime": {"kind": "celestia-role", "abi": "nova-linux-1", "extensions": ids},
            "artifacts": [], "operations": [], "healthChecks": [{"kind": "nova-status"}],
            "secrets": {"mode": "external-env-file", "requiredKeys": []},
        }))
        return pack(root, deployment, out / "package.zip", out / "release.json", channel,
                    "linux-amd64", CLIENT, 30)


def unpack(directory, plan, verifier):
    manifest = directory / "release.json"
    verifier.verify(manifest, directory / "release.asc")
    release = read_json(manifest)
    validate_release(release)
    package = directory / "package.zip"
    if (platform.system() != "Linux" or platform.machine() != "x86_64"
            or release["targetPlatform"] != "linux-amd64"
            or version_tuple(release["minimumClientVersion"]) > version_tuple(CLIENT)
            or any(release[k] != plan[k] for k in ("packageId", "version", "channel"))
            or release["package"]["sha256"] != plan["sha256"]
            or package.stat().st_size != release["package"]["size"]
            or sha256_file(package) != plan["sha256"]):
        raise ReleaseError("Assignment, platform or signed release mismatch")
    deployment = safe_extract(package, directory / "runtime")
    if (deployment["runtime"]["kind"] != "celestia-role"
            or any(deployment[k] != plan[k] for k in ("packageId", "version"))
            or hashlib.sha256(canonical_json(deployment)).hexdigest() != release["deploymentManifestSha256"]):
        raise ReleaseError("Wrong deployment contract")
    root = directory / "runtime/payload"
    ids = deployment["runtime"]["extensions"]
    check_tree(root, ids)
    (root / "bin/CelestiaNova").chmod(0o755)
    return ids


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("profile", type=Path)
    cli.add_argument("package")
    cli.add_argument("version")
    cli.add_argument("out", type=Path)
    cli.add_argument("--channel", default="stable")
    print(json.dumps(build(**vars(cli.parse_args()))))
