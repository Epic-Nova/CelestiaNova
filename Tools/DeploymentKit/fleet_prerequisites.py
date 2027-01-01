"""Fixed host prerequisites for a verified role. Only local policy selects an image."""
import json
import os
from pathlib import Path
import platform
import re
import subprocess

DOCKER = "/usr/bin/docker"
SOCKET = "unix:///var/run/docker.sock"
APT = "/usr/bin/apt-get"
_DIGEST = r"sha256:[0-9a-f]{64}"
_COMPONENT = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
_REMOTE = rf"(?:[a-z0-9]+(?:-[a-z0-9]+)*\.)+[a-z0-9]+(?::[0-9]{{1,5}})?(?:/{_COMPONENT})+@{_DIGEST}"


def validate(cfg):
    policy = cfg.get("prerequisites", {})
    if (not isinstance(policy, dict) or set(policy) - {"allow_docker_install", "allow_image_pull"}
            or any(type(v) is not bool for v in policy.values())):
        raise ValueError("Invalid local prerequisite policy")
    if cfg.get("runtime") == "systemd":
        if any(policy.values()):
            raise ValueError("Docker permission on a systemd role")
        return
    image = cfg.get("image")
    if cfg.get("runtime") != "docker" or not isinstance(image, str) or len(image) > 512:
        raise ValueError("Unknown runtime or missing local image pin")
    if not re.fullmatch(_REMOTE, image):
        if not re.fullmatch(_DIGEST, image) or policy.get("allow_image_pull"):
            raise ValueError("Expected a pinned image, with an explicit registry for pulls")


def _run(*args, probe=False):
    # Avoid ambient Docker contexts, proxy variables, shell expansion and inherited apt options.
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if probe else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=not probe, timeout=30 if probe else 900, text=True, umask=0o022,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
                                 "DEBIAN_FRONTEND": "noninteractive"})
    return result.stdout.strip() if result.returncode == 0 and probe else None


def _installed(image):
    raw = _run(DOCKER, "--host", SOCKET, "image", "inspect", "--format",
               "{{json .Id}} {{json .RepoDigests}}", image, probe=True)
    if raw is None:
        return False
    image_id, digests = (json.loads(item) for item in raw.split(" ", 1))
    if (not isinstance(image_id, str) or not re.fullmatch(_DIGEST, image_id)
            or not (image_id == image or (isinstance(digests, list) and image in digests))):
        raise RuntimeError("Docker image does not match the approved local pin")
    return True


def ensure(cfg, recipe, guard):
    """Call only after Host.stage verifies the signed package. Recheck authority before each change."""
    validate(cfg)
    if recipe["runtime"] != cfg["runtime"] or {"image", "command", "commands", "prerequisites"} & recipe.keys():
        raise PermissionError("Recipe does not match local runtime policy")
    guard()
    if cfg["runtime"] == "systemd":
        return
    policy = cfg.get("prerequisites", {})
    image = cfg["image"]
    if not os.access(DOCKER, os.X_OK):
        if not policy.get("allow_docker_install") or os.geteuid() != 0:
            raise PermissionError("Docker installation needs explicit local approval")
        release = platform.freedesktop_os_release()
        if (release.get("ID"), release.get("VERSION_ID")) != ("ubuntu", "22.04"):
            raise PermissionError("Automatic Docker installation requires Ubuntu 22.04")
        # Never activate a leftover, possibly network-exposed daemon configuration.
        if any(Path(p).exists() for p in ("/etc/docker/daemon.json", "/etc/default/docker",
                                         "/etc/systemd/system/docker.service", "/etc/systemd/system/docker.service.d",
                                         "/etc/systemd/system/docker.socket", "/etc/systemd/system/docker.socket.d")):
            raise PermissionError("Existing Docker overrides require local setup")
        _run(APT, "-o", "APT::Update::Error-Mode=any", "update")
        guard()
        _run(APT, "-y", "--no-install-recommends", "--no-remove", "install", "docker.io")
        guard()
    if _installed(image):
        return
    if not policy.get("allow_image_pull"):
        raise PermissionError("Approved image missing or Docker unavailable, pulls disabled")
    guard()
    _run(DOCKER, "--host", SOCKET, "image", "pull", "--quiet", image)
    guard()
    if not _installed(image):
        raise RuntimeError("Approved Docker image unavailable after pull")
