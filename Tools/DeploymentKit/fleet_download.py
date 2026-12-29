"""Authenticated exact-version downloads for packages and other pinned resources."""
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode

from celestia_release import SAFE_ID, SAFE_VERSION, sha256_file, ReleaseError
from fleet_common import call, name
from fleet_secrets import authorization


def release_path(plan):
    base = f"/v1/releases/{plan['packageId']}/{plan['version']}"
    if "host" in plan:
        return f"/v1/fleet/artifact/{name(plan['host'])}/{name(plan['role'])}" + base
    return base


def download(cfg, plan, target):
    package, version = plan["packageId"], plan["version"]
    if not SAFE_ID.fullmatch(package) or not SAFE_VERSION.fullmatch(version):
        raise ValueError("Invalid resource identity")
    source = plan.get("DownloadType", "PackageServer")
    if source == "PackageServer":
        call(cfg, cfg["registry"], release_path(plan) + "/package",
             target=target, timeout=120, mutual="fleet_registry" in cfg, **authorization(cfg, "package", "package_token_file"))
    elif source == "CDN":
        cdn = cfg["cdn"]
        reference = f"cdn:Protected:Application/{cdn['application']}/packages/{package}.zip"
        scope = {"environment": name(cdn["environment"]), "deployment": name(cdn["deployment"])}
        selector = dict(scope, reference=reference, version=version)
        asset = call(cfg, cdn["origin"], "/v1/cdn/resolve", selector, **authorization(cfg, "cdn"))
        path = asset["asset_path"]
        if (asset["reference"] != reference or asset["version"] != version
                or asset["sha256"] != plan["sha256"] or asset["visibility"] != "protected"
                or any(asset.get(k) != v for k, v in scope.items())
                or not re.fullmatch(r"/v1/cdn/assets/[a-f0-9]{64}", path)):
            raise ReleaseError("CDN resolution mismatch")
        call(cfg, cdn["origin"], path + "?" + urlencode(scope), target=target, timeout=120,
             **authorization(cfg, "cdn"))
    elif source == "GitHub":
        repo = cfg["repositories"][package]
        asset = plan["assetId"]
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or type(asset) is not int or asset <= 0:
            raise ValueError("Invalid GitHub release asset")
        call(cfg, "https://api.github.com", f"/repos/{repo}/releases/assets/{asset}", target=target,
             github=True, timeout=120, **authorization(cfg, "github"))
    else:
        raise ValueError("Download source not enrolled")
    if isinstance(target, Path) and sha256_file(target) != plan["sha256"]:
        target.unlink()
        raise ReleaseError("Resource digest mismatch")


def acquire(cfg, plan, target):
    helper = cfg.get("contentforge", "/opt/celestia-fleet/contentforge-bootstrap")
    cache = Path(cfg["root"]) / "journal" / "contentforge"
    archive = cache / "packages" / (plan["sha256"] + ".zip")
    if not re.fullmatch("[0-9a-f]{64}", plan["sha256"]):
        raise ReleaseError("Invalid content digest")
    if not archive.is_file():
        with subprocess.Popen([helper, cfg["registry"], plan["packageId"], plan["version"],
                               plan["sha256"], str(cache)], stdin=subprocess.PIPE) as process:
            with process.stdin as stream:
                download(cfg, plan, stream)
            if process.wait(timeout=30):
                raise ReleaseError("ContentForge rejected the download")
    if archive.is_symlink() or sha256_file(archive) != plan["sha256"]:
        raise ReleaseError("Untrusted ContentForge cache entry")
    os.link(archive, target)
