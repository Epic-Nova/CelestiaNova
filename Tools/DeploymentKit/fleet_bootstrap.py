"""One authenticated enrollment and reconciliation pass for a bare Fleet host."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from celestia_release import SAFE_ID, SAFE_VERSION, ALLOWED_CHANNELS
from fleet_common import call, digest, name
from fleet_host import Host, save
import fleet_prerequisites

RINGS = {"internal", "first", "second", "third"}
RESERVED = {"new", "owner", "auto", "local", "localhost", "celestia", "primary", "constructor", "prototype"}
PIN = re.compile("[0-9a-f]{64}")
FIELDS = {"host", "site", "environment", "deployment", "ring", "role", "packageId", "version",
          "sha256", "target", "runtime", "term", "revision"}


def require(ok):
    if not ok:
        raise PermissionError("Bootstrap authorization unavailable")


def validate(cfg):
    local = cfg["bootstrap"]
    require(isinstance(local, dict) and set(local) - {"tls"} == {"primary", "site", "environment", "deployment", "rings", "roles"})
    if "tls" in local:
        tls = local["tls"]
        require(isinstance(tls, dict) and set(tls) == {"cert", "key", "ca_file"}
                and all(Path(path).is_absolute() for path in tls.values()))
    require(re.fullmatch("[a-z][a-z0-9-]{0,46}", cfg["host"]) and cfg["host"] not in RESERVED)
    require(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", local["site"]))
    require(local["environment"] in ("production", "staging", "development")
            and local["deployment"] in ("release", "beta", "alpha", "testing"))
    require(isinstance(local["rings"], list) and 1 <= len(local["rings"]) <= len(RINGS)
            and len(set(local["rings"])) == len(local["rings"]) and set(local["rings"]) <= RINGS)
    require(isinstance(local["roles"], dict) and 1 <= len(local["roles"]) <= 128)
    for role, package in local["roles"].items():
        require(name(role) and SAFE_ID.fullmatch(package))
    for origin in (local["primary"], cfg["fleet_registry"], cfg["registry"]):
        parsed = urlsplit(origin)
        require(parsed.scheme == "https" and parsed.hostname and parsed.username is None
                and parsed.password is None and not parsed.query and not parsed.fragment
                and parsed.path in ("", "/") and parsed.port != 0)
    for field in ("root", "cert", "key", "ca_file", "keyring", "client_cert", "client_key", "contentforge"):
        if field in ("client_cert", "client_key", "contentforge") and field not in cfg:
            continue
        require(Path(cfg[field]).is_absolute())
    require(("client_cert" in cfg) == ("client_key" in cfg))
    require(re.fullmatch("(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", cfg["fingerprint"].replace(" ", "")))
    if "keyforge" in cfg:
        require({"host", "package"} <= cfg["keyforge"]["keys"].keys())
        require(Path(cfg["keyforge"]["workload_token_file"]).is_absolute())
    else:
        require(all(Path(cfg[k]).is_absolute() for k in ("host_token_file", "package_token_file")))
    fleet_prerequisites.validate(cfg)
    if cfg["runtime"] == "systemd":
        require(cfg["root"] == "/var/lib/celestia-fleet")
    return dict(host=cfg["host"], site=local["site"], environment=local["environment"], deployment=local["deployment"])


def positive(value):
    return type(value) is int and 0 < value < 2**63


def enroll(cfg, identity, applied=None):
    body = dict(identity, applied=applied) if applied else identity
    # A dedicated enrollment CA and client can be isolated from both
    # registries. No ordinary Fleet credentials accompany this POST.
    tls = cfg["bootstrap"].get("tls", cfg)
    reply = call(tls, cfg["bootstrap"]["primary"], "/v1/server-registry/enroll", body, mutual=True, timeout=8)
    require(isinstance(reply, dict) and set(reply) in ({"status", "valid_until"}, {"status", "valid_until", "recipe"}))
    now = time.time()
    require(reply["status"] == "verified" and positive(reply["valid_until"])
            and now < reply["valid_until"] <= now + 300)
    if "recipe" not in reply:
        return None
    recipe = reply["recipe"]
    local = cfg["bootstrap"]
    require(isinstance(recipe, dict) and set(recipe) == FIELDS and identity.items() <= recipe.items())
    require(recipe["runtime"] == cfg["runtime"] and recipe["ring"] in local["rings"]
            and recipe["role"] in local["roles"] and local["roles"][recipe["role"]] == recipe["packageId"]
            and positive(recipe["term"]) and positive(recipe["revision"])
            and len(recipe["version"]) <= 128 and recipe["version"].isascii()
            and SAFE_VERSION.fullmatch(recipe["version"]) and PIN.fullmatch(recipe["target"])
            and PIN.fullmatch(recipe["sha256"]))
    return recipe


def remember(path, recipe):
    """Persist the highest approval before side effects. An identical retry is safe."""
    old = None
    if path.exists():
        old = json.loads(path.read_bytes())
        require(isinstance(old, dict) and set(old) == {"term", "revision", "binding", "revoked"} and positive(old["term"])
                and positive(old["revision"]) and PIN.fullmatch(old["binding"]) and type(old["revoked"]) is bool)
    if recipe is None:
        if old and not old["revoked"]:
            save(path, dict(old, revoked=True))
        return
    binding = digest({key: value for key, value in recipe.items() if key != "term"})
    current = dict(term=recipe["term"], revision=recipe["revision"], binding=binding, revoked=False)
    if old:
        require(current["term"] >= old["term"] and current["revision"] >= old["revision"])
        if current["revision"] == old["revision"]:
            require(not old["revoked"] and binding == old["binding"])
    if old != current:
        save(path, current)


def approved(plan, state, recipe):
    fields = ("host", "role", "packageId", "version", "sha256", "target")
    require(all(plan.get(key) == recipe[key] for key in fields))
    require(plan.get("DownloadType") == "PackageServer" and plan["channel"] in ALLOWED_CHANNELS
            and positive(plan["released"]) and positive(plan["featureSeconds"])
            and 300 < plan["featureSeconds"] <= 31536000)
    require(plan["target"] == digest([plan[key] for key in ("host", "role", "packageId", "channel", "version", "sha256")]))
    if state.get("target") == plan["target"]:
        require(all(state["active"][key] == plan[key] for key in ("packageId", "version", "sha256")))


def run(cfg, *, ensure=None, config_path=None):
    identity = validate(cfg)
    root = Path(cfg["root"])
    require(root.resolve() == root and root != Path("/"))
    if not root.exists():
        root.mkdir(mode=0o755, parents=True)
        root.chmod(0o755)
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(fd)
        require(meta.st_uid == os.geteuid() and not meta.st_mode & 0o022)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for folder in ("journal", "instances", "data"):
            path = root / folder
            require(not path.is_symlink())
            if path.exists():
                require(path.is_dir() and path.stat().st_uid == os.geteuid() and not path.stat().st_mode & 0o022)
        journal = root / "journal"
        journal.mkdir(mode=0o700, exist_ok=True)
        require(stat.S_IMODE(journal.stat().st_mode) == 0o700)
        fence_path = journal / ".bootstrap.state"
        require(not fence_path.is_symlink())

        def read(applied=None):
            if config_path is not None:
                require(load(config_path) == cfg)
            value = enroll(cfg, identity, applied)
            remember(fence_path, value)
            if config_path is not None:
                require(load(config_path) == cfg)
            return value

        recipe = read()
        if recipe is None:
            return {"status": "awaiting_recipe"}

        def fence():
            require(read() == recipe)

        def prepare(guard):
            (ensure or fleet_prerequisites.ensure)(cfg, dict(recipe), guard)

        worker = Host(cfg)
        job = dict(action="reconcile", host=cfg["host"], role=recipe["role"],
                   target=recipe["target"], DownloadType="PackageServer")
        result = worker.execute(job, fence, validate_plan=lambda plan, state: approved(plan, state, recipe),
                                prepare_runtime=prepare)
        require(result["target"] == recipe["target"] and worker.runtime.healthy(result["active"]))
        require(read(result["target"]) == recipe)
        return {"status": "applied", "target": result["target"]}
    finally:
        os.close(fd)


def load(path):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == 0
                and stat.S_IMODE(meta.st_mode) == 0o600 and meta.st_size <= 1024 * 1024)
        return json.load(stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--check-config", action="store_true")
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0)
        os.umask(0o077)
        os.environ.clear()
        os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", DOCKER_HOST="unix:///var/run/docker.sock")
        cfg = load(args.config)
        if args.check_config:
            validate(cfg)
            print("Configuration accepted.")
        else:
            print(run(cfg, config_path=args.config)["status"])
    except Exception:
        print("Fleet bootstrap failed. Check local policy and authenticated assignments.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
