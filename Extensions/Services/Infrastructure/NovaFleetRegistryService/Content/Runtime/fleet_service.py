"""Private fleet policy, version approval, status and retirement authority."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if not (HERE / "private_service.py").is_file() and len(HERE.parents) > 5:
    sys.path.append(str(HERE.parents[5] / "Tools/DeploymentKit"))

from celestia_release import SAFE_VERSION
from fleet_common import SOURCES, WINDOWS, call, name, submit
from fleet_model import Registry
from fleet_updates import route_key
from private_service import ControlHandler, PrivateServer, check_tokens, launch, origin, private_config, start_broker


class Fleet(Registry):
    def __init__(self, cfg):
        self.cfg = cfg
        self._guard = threading.Lock()
        self._version = None
        origin(cfg["registry"])
        super().__init__(cfg["policy"], cfg["database"], self.selected)
        self.config()

    def config(self):
        # A policy replacement revalidates all role and token bindings. Avoid
        # reading every other host's credentials on each individual heartbeat.
        with self._guard:
            state = self.path.lstat()
            version = (state.st_ino, state.st_ctime_ns, state.st_mtime_ns)
            if version != self._version:
                self._policy = self._validate()
                self._version = version
            return self._policy

    def _validate(self):
        policy = private_config(self.path)
        paths = [self.cfg[k] for k in ("catalog_token_file", "artifact_token_file", "view_token_file")]
        paths.append(policy["controller_token_file"])
        for role, spec in policy["roles"].items():
            route_key({"role": role, "package": spec["package"], "channel": spec["channel"]})
            if (spec.get("update_window", "1h") not in WINDOWS or spec.get("DownloadType", "PackageServer") not in SOURCES
                    or type(spec["feature_seconds"]) is not int or not 300 < spec["feature_seconds"] <= 31536000):
                raise ValueError("Invalid role policy")
        for host, node in policy["hosts"].items():
            name(host)
            if not set(node.get("initial", [])) <= set(node["allowed"]) <= policy["roles"].keys():
                raise ValueError("Unknown or unauthorized initial role")
            paths.extend([node["token_file"], node["package_token_file"]])
        check_tokens(paths)
        return policy

    def selected(self, role, spec):
        answer = call(self.cfg, self.cfg["registry"], "/v1/internal/catalog", {"role": role},
                      token=self.cfg["catalog_token_file"], mutual=True, timeout=4)["release"]
        if answer is None:
            return None
        if (answer["role"] != role or answer["package"] != spec["package"] or answer["channel"] != spec["channel"]
                or answer["window"] != spec.get("update_window", "1h")
                or not SAFE_VERSION.fullmatch(answer["version"]) or not re.fullmatch("[a-f0-9]{64}", answer["sha256"])):
            raise ValueError("Catalog policy mismatch")
        return answer["version"], answer["sha256"]

    def view(self, item):
        policy = self.config()
        hosts = [name(item["host"])] if "host" in item else sorted(policy["hosts"])
        rows = []
        with closing(sqlite3.connect(self.database)) as db, db:
            for host in hosts:
                node = policy["hosts"][host]
                for role in sorted(node["allowed"]):
                    row = db.execute("SELECT assigned,target,released,report FROM fleet WHERE host=? AND role=?",
                                     (host, role)).fetchone()
                    assigned, target, released, raw = row or (0, None, None, None)
                    latest = db.execute("SELECT version FROM fleet_latest WHERE host=? AND role=?", (host, role)).fetchone()
                    report = json.loads(raw or "{}")
                    rows.append({"host": host, "role": role, "assigned": bool(assigned or role in node.get("initial", [])),
                                 "targetVersion": latest[0] if latest else None, "released": released,
                                 "activeVersion": report.get("active", {}).get("version"),
                                 "activeSha256": report.get("active", {}).get("sha256"),
                                 "confirmed": bool(target and report.get("target") == target),
                                 "pending": sorted(report.get("pending", {}).values()),
                                 "featureSeconds": policy["roles"][role]["feature_seconds"]})
        return {"items": rows}


class FleetHandler(ControlHandler):
    def control(self, token, data):
        registry = self.server.registry
        if self.path == "/v1/internal/artifact":
            self.require("artifact_token_file", token)
            source = registry.authorize_artifact(name(data["host"]), name(data["role"]), data["package"],
                                                  data["version"], data["credential"], data)
            return {"allowed": True, "DownloadType": source}
        if self.path == "/v1/fleet/view" and not set(data) - {"host"}:
            self.require("view_token_file", token)
            return registry.view(data)
        match = re.fullmatch(r"/v1/fleet/(plan|report|assign|approve)/([^/]+)/([^/]+)", self.path)
        if not match:
            raise PermissionError()
        return registry.request(*match.groups(), token, data)


def build(cfg):
    registry = Fleet(cfg)
    service = PrivateServer(cfg, FleetHandler)
    service.registry = registry
    try:
        start_broker(cfg, "retire", registry)
    except Exception:
        service.server_close()
        raise
    return service


def manage(cfg, item):
    op = item["operation"]
    if op == "list" and not set(item) - {"operation", "host"}:
        data = {"host": name(item["host"])} if "host" in item else {}
        return call(cfg, origin(cfg["fleet_registry"]), "/v1/fleet/view", data,
                    token=cfg["view_token_file"], mutual=True, timeout=6)
    if op not in ("assign", "reconcile") or set(item) != {"operation", "host", "role"}:
        raise ValueError()
    # Writes from the local menu follow the same elected-primary path as desktop jobs.
    result = submit(cfg, [dict(action=op, host=name(item["host"]), role=name(item["role"]))])
    if len(result["results"]) != 1 or result["results"][0]["ok"] is not True:
        raise RuntimeError("Primary rejected fleet action")
    return {"status": "completed", "operation": op}


if __name__ == "__main__":
    launch(build, manage)
