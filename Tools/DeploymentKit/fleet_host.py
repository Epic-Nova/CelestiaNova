"""Host-side signed rollout journal and term-fenced retirement."""
import base64
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

from celestia_release import GpgPinnedVerifier, version_tuple
from fleet_common import call, check_job, name
from fleet_download import acquire, release_path
from fleet_secrets import authorization
from fleet_registry import patch
from fleet_runtime import Runtime
from role_bundle import unpack


def save(path, state):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as file:
        json.dump(state, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def transition(state, plan, candidate, now):
    old = state.get("active")
    pending = dict(state.get("pending", {}))
    if old:
        if old["packageId"] != plan["packageId"] or version_tuple(plan["version"]) <= version_tuple(old["version"]):
            raise ValueError("Non-monotonic role update")
        if patch(old["version"], plan["version"]):
            # An older patch on the same line cannot extend its own window.
            for previous in pending.values():
                if patch(previous["version"], plan["version"]):
                    previous["due"] = min(previous["due"], now)
            due = now
            candidate["patchDeadline"] = plan["released"] + 300
            candidate["late"] = now > candidate["patchDeadline"]
        else:
            due = now + plan["featureSeconds"]
        pending[old["id"]] = dict(old, due=due)
    return {"target": plan["target"], "active": dict(candidate, activated=now), "pending": pending}


class Host:
    def __init__(self, cfg, runtime=None, verifier=None):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.runtime = runtime or Runtime(cfg)
        self.root = self.runtime.root
        self.verifier = verifier or GpgPinnedVerifier(Path(cfg["keyring"]), cfg["fingerprint"])
        for folder in ("instances", "data", "journal"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
            (self.root / folder).chmod(0o700 if folder == "journal" else 0o755)

    def registry(self, action, role, data=None):
        return call(self.cfg, self.cfg["registry"], f"/v1/fleet/{action}/{name(self.cfg['host'])}/{name(role)}",
                    data or {}, **authorization(self.cfg, "host", "host_token_file"))

    def stage(self, plan):
        uid = uuid.uuid4().hex
        path = release_path(plan)
        origin = self.cfg["registry"]
        meta = call(self.cfg, origin, path, **authorization(self.cfg, "package", "package_token_file"))
        with tempfile.TemporaryDirectory(dir=self.root / "journal") as tmp:
            directory = Path(tmp)
            for key, file in (("manifest", "release.json"), ("signature", "release.asc")):
                (directory / file).write_bytes(base64.b64decode(meta[key], validate=True))
            self.verifier.verify(directory / "release.json", directory / "release.asc")
            acquire(self.cfg, plan, directory / "package.zip")
            ids = unpack(directory, plan, self.verifier)
            payload = directory / "runtime/payload"
            target = self.root / "instances" / uid
            for entry in [payload, *payload.rglob("*")]:
                executable = entry == payload / "bin/CelestiaNova" or entry.parent == payload / "share/celestianova/bin"
                entry.chmod(0o755 if entry.is_dir() or executable else 0o644)
            os.replace(payload, target)
        return {"id": uid, "packageId": plan["packageId"], "version": plan["version"],
                "sha256": plan["sha256"], "extensions": ids}

    def report(self, role, state):
        result = {"target": state["target"], "active": state["active"],
                  "pending": {uid: item["due"] for uid, item in state["pending"].items()}}
        self.registry("report", role, result)
        if not state.get("reported"):
            state["reported"] = True
            save(self.root / "journal" / (role + ".json"), state)
        return result

    def execute(self, job, fence):
        check_job(job)
        role = job["role"]
        if job["host"] != self.cfg["host"] or job["action"] == "assign":
            raise ValueError("Wrong worker or action")
        with self.lock:
            fence()
            path = self.root / "journal" / (role + ".json")
            state = json.loads(path.read_bytes()) if path.exists() else {}
            if job["action"] == "status":
                return {"state": state, "healthy": bool(state and self.runtime.healthy(state["active"]))}
            plan = self.registry("plan", role)
            if plan["host"] != job["host"] or plan["role"] != role:
                raise ValueError("Assignment mismatch")

            if "target" in job and job["target"] != plan["target"]:
                raise RuntimeError("Assignment changed after primary approval")

            def guard():
                if self.registry("plan", role) != plan:
                    raise RuntimeError("Assignment has changed")
                fence()

            if job["action"] == "retire":
                return self.retire(path, state, job, plan, guard)
            if state.get("target") == plan["target"]:
                active = state["active"]
                if self.runtime.stopped(active):
                    guard()
                    self.runtime.restart(active)
                    save(path, state)
                    self.runtime.wait_ready(active)
                    guard()
                    self.runtime.hook("activate", role, active)
                if not self.runtime.healthy(active):
                    raise RuntimeError("Assigned role unhealthy")
                return self.report(role, state)
            if state:
                old = state["active"]
                if (old["packageId"] != plan["packageId"]
                        or version_tuple(plan["version"]) <= version_tuple(old["version"])):
                    raise ValueError("Non-monotonic role update")
            candidate = self.stage(plan)
            try:
                guard()
                self.runtime.start(candidate)
                self.runtime.wait_ready(candidate)
                self.runtime.hook("probe", role, candidate)
                guard()
                self.runtime.hook("activate", role, candidate)
                updated = transition(state, plan, candidate, int(time.time()))
                save(path, updated)
            except Exception:
                if state:
                    self.runtime.hook("activate", role, state["active"])
                if candidate.get("handle") and self.runtime.alive(candidate):
                    self.runtime.stop(candidate)
                raise
            return self.report(role, updated)

    def retire(self, path, state, job, plan, guard):
        if state.get("target") != plan["target"]:
            raise RuntimeError("Replacement no longer assigned")
        old = state["pending"].get(job["old"])
        if old is None:
            return self.report(job["role"], state)
        active = state["active"]
        if (old["id"] == active["id"] or old["id"] != job["old"] or old["due"] > time.time()
                or active["sha256"] != plan["sha256"] or not self.runtime.healthy(active)):
            raise RuntimeError("Retirement precondition failed")
        if not self.runtime.stopped(old):
            if not self.runtime.alive(old):
                raise RuntimeError("Historical service replaced")
            guard()
            self.runtime.hook("drain", job["role"], old)
            if not self.runtime.healthy(active):
                raise RuntimeError("Replacement unhealthy after drain")
            self.runtime.hook("probe", job["role"], active)
            guard()
            self.runtime.stop(old)
        del state["pending"][old["id"]]
        save(path, state)
        return self.report(job["role"], state)
