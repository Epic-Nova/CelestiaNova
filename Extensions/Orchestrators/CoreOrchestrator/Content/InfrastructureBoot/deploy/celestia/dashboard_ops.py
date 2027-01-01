"""Private operator inbox shared by the Celestia dashboard and the client.

The HTTP process never runs a CLI or reads a database password. Its only inputs
are the filtered grant set and the worker's bounded, public projection.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from server_registry import LABEL, private_json, require, write_json

KINDS = {"dns": "CoreDNS", "mail": "Stalwart", "backups": "Backup & staging",
         "fleet": "Fleet", "packages": "Package server", "gateways": "Gateway pool"}
MAX_AGE = 90
START_WITHIN = 45
BUSY = {"queued", "running"}


class Conflict(Exception):
    """State changed. Reload the resource and request a new preview."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def binding(profile):
    # Permissions differ by user. The actual destination must always match.
    return digest({k: v for k, v in profile.items() if k != "commands"})


def private_directory(profile):
    root = Path(profile["directory"])
    require(root.is_absolute() and root.resolve(strict=True) == root)
    st = root.stat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
    return root


@contextmanager
def locked(root, name="inbox"):
    fd = os.open(root / (name + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                and stat.S_IMODE(st.st_mode) == 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Conflict from None
        yield
    finally:
        os.close(fd)


def optional(path):
    try:
        return private_json(path)
    except FileNotFoundError:
        return {}


def lease():
    path = os.environ.get("CELESTIA_SERVER_REGISTRY_CONFIG")
    if not path:
        return None
    registry = private_json(path)
    current = private_json(registry["lease_file"])
    if current["primary"] != registry["node"] or current["expires_at"] <= time.time():
        raise Conflict
    return [current["primary"], current["term"]]


def checked_projection(item):
    # One invalid mailbox label or oversized selector must not prevent the
    # native Inventory parser from accepting all other profiles on this page.
    def text(value, limit=160, optional=False):
        require(isinstance(value, str) and (optional or value) and value.isprintable()
                and len(value.encode()) <= limit)

    require(item["status"] in {"healthy", "degraded", "offline", "unknown"})
    text(item["detail"], 4096, optional=True)
    require(len(item["attributes"]) <= 256 and len(item["actions"]) <= 64)
    for pair in item["attributes"]:
        text(pair["label"])
        text(pair["value"], 8192, optional=True)
    for action in item["actions"]:
        text(action["label"])
        require(len(action["fields"]) <= 32)
        for field in action["fields"]:
            text(field["label"])
            value = field.get("value", "")
            text(value, 2048, optional=True)
            if field["type"] == "select":
                options = field["options"]
                require(0 < len(options) == len(set(options)) <= 256 and (not value or value in options))
                for option in options:
                    text(option, 256)


# Keep each record page below the wire limit. Only a worker DNS snapshot can
# use the larger local bound. Its pages and revision are replaced atomically.
DNS_SNAPSHOT_LIMIT = 12 * 1024 * 1024


def read_snapshot(root, profile):
    if profile["kind"] != "dns":
        return optional(root / "snapshot.json")
    try:
        return private_json(root / "snapshot.json", limit=DNS_SNAPSHOT_LIMIT)
    except FileNotFoundError:
        return {}


def resource(profile_id, profile, sites=(), pages=None):
    require(LABEL.fullmatch(profile_id) and LABEL.fullmatch(profile["network"]))
    kind = profile["kind"]
    item = dict(id=f"ops:{profile_id}:unavailable", section="fleet" if kind == "packages" else kind,
                network=profile["network"], name=profile_id, kind=KINDS[kind],
                status="unknown", detail="Awaiting the local worker", attributes=[], actions=[])
    try:
        label = profile["label"]
        require(isinstance(label, str) and label.isprintable() and 0 < len(label.encode()) <= 256)
        item["name"] = label
        root = private_directory(profile)
        job = optional(root / "job.json")
        snapshot = read_snapshot(root, profile)
        if snapshot.get("binding") != binding(profile) or snapshot.get("profile") != profile_id:
            return item
        require(re.fullmatch(r"[a-f0-9]{64}|offline", snapshot["revision"]))
        item["id"] = f'ops:{profile_id}:{snapshot["revision"][:24]}'
        current = 0 <= time.time() - snapshot["observed"] < MAX_AGE
        if current:
            item.update(status=snapshot["status"], detail=snapshot["detail"], attributes=snapshot["attributes"])
            if job.get("phase") not in BUSY:
                item["actions"] = [a for a in snapshot["actions"] if a["id"] in profile["commands"]
                                   and (a["id"] != "dns.website" or profile["network"] in sites)]
        else:
            item.update(detail="Worker snapshot expired", status="offline")
        if job and job["binding"] == binding(profile):
            phase = job["phase"]
            item["attributes"].insert(0, {"label": "Last job", "value": f'{job["id"]} · {job["command"]} · {phase}'})
            if phase in ("uncertain", "failed", "expired", "conflict", "denied") and item["status"] == "healthy":
                item["status"] = "degraded"
        checked_projection(item)
        if current and kind == "dns" and pages is not None:
            extra = []
            for n, part in enumerate(snapshot.get("record_pages", []), 1):
                actions = [a for a in part["actions"] if job.get("phase") not in BUSY
                           and a["id"] in ("dns.edit", "dns.remove") and a["id"] in profile["commands"]]
                other = dict(item, id=item["id"] + "." + str(n), actions=actions,
                             attributes=[dict(label="Parent", value=item["id"]), *part["attributes"]])
                checked_projection(other)
                extra.append(other)
            pages.extend(extra)
    except (OSError, KeyError, TypeError, ValueError):
        item.update(status="offline", detail="Local worker unavailable", actions=[], attributes=[])
    return item


def view(config, account):
    rows = []
    for key, profile in config.get("profiles", {}).items():
        pages = []
        rows.append(resource(key, profile, config.get("sites", ()), pages))
        rows.extend(pages)
    return rows


def inputs_for(action, inputs):
    fields = action["fields"]
    require(isinstance(inputs, dict) and set(inputs) == {field["id"] for field in fields})
    for field in fields:
        value = inputs[field["id"]]
        require(isinstance(value, str) and value == value.strip() and value.isprintable()
                and 0 < len(value.encode()) <= 1024)
        if field["type"] == "select":
            require(value in field["options"])
        elif field["type"] == "number":
            require(re.fullmatch("0|[1-9][0-9]{0,9}", value)
                    and field["min"] <= int(value) <= field["max"])
        else:
            require(field["type"] in ("text", "textarea") and len(value) <= field.get("max", 253))


def prepare(config, account, id, command, inputs):
    prefix, key, revision = id.split(":")
    require(prefix == "ops" and LABEL.fullmatch(key))
    profile = config["profiles"].get(key)
    if not profile or command not in profile["commands"]:
        raise PermissionError
    pages = []
    item = resource(key, profile, config.get("sites", ()), pages)
    if item["id"] != id:
        item = next((p for p in pages if p["id"] == id), None)
    if item is None:
        raise Conflict
    action = next((a for a in item["actions"] if a["id"] == command), None)
    if not action:
        raise PermissionError
    inputs_for(action, inputs)
    details = [f'{f["label"]} = {inputs[f["id"]]}' for f in action["fields"]]
    if command == "dns.website":
        snap = read_snapshot(private_directory(profile), profile)
        if snap["revision"][:24] != revision:
            raise Conflict
        details.extend(f'{r["name"]} {r["type"]} {r["value"]}' for r in snap["additions"])
    if command in {"dns.edit", "dns.remove"}:
        old = next(a["value"] for a in item["attributes"] if a["label"] == "#" + inputs["record"])
        details.insert(0, "Previous = " + old)
    preview = " · ".join([action["label"], item["name"], item["detail"], *details])
    require(len(preview.encode()) <= 4096 and preview.isprintable())
    state = {"account": account, "profile": key, "resource": id, "command": command, "inputs": inputs,
             "lease": lease(), "binding": binding(profile)}
    return preview, state


def confirm(config, account, state):
    key = state["profile"]
    profile = config["profiles"].get(key)
    if not profile or account != state["account"] or state["command"] not in profile["commands"]:
        raise PermissionError
    try:
        root = private_directory(profile)
        with locked(root):
            if optional(root / "job.json").get("phase") in BUSY:
                raise Conflict
            _, current = prepare(config, account, state["resource"], state["command"], state["inputs"])
            if current != state:
                raise Conflict
            job_id = secrets.token_hex(8)
            write_json(root / "job.json", {**state, "id": job_id, "phase": "queued", "created": int(time.time())})
    except OSError as exc:
        raise ValueError("Worker unavailable") from exc
    return f"Queued {job_id}. Refresh {profile['label']} for the result."
