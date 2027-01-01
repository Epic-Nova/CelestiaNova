"""Host-side signed rollout journal and term-fenced retirement."""
import base64
from contextlib import contextmanager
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
from fleet_updates import patch
from fleet_runtime import Runtime
from fleet_traffic import for_role
from role_bundle import unpack


@contextmanager
def journal_lock(root):
    """Serialize a bootstrap timer and regular host worker sharing one journal."""
    import fcntl
    fd = os.open(root / "journal", os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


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
        origin = self.cfg.get("fleet_registry", self.cfg["registry"])
        return call(self.cfg, origin, f"/v1/fleet/{action}/{name(self.cfg['host'])}/{name(role)}",
                    data or {}, mutual="fleet_registry" in self.cfg, **authorization(self.cfg, "host", "host_token_file"))

    def stage(self, plan, *, verified=None):
        uid = uuid.uuid4().hex
        path = release_path(plan)
        origin = self.cfg["registry"]
        meta = call(self.cfg, origin, path, mutual="fleet_registry" in self.cfg, **authorization(self.cfg, "package", "package_token_file"))
        with tempfile.TemporaryDirectory(dir=self.root / "journal") as tmp:
            directory = Path(tmp)
            for key, file in (("manifest", "release.json"), ("signature", "release.asc")):
                (directory / file).write_bytes(base64.b64decode(meta[key], validate=True))
            self.verifier.verify(directory / "release.json", directory / "release.asc")
            acquire(self.cfg, plan, directory / "package.zip")
            ids = unpack(directory, plan, self.verifier)
            if verified is not None:
                # The signed release, payload and dependency closure have
                # passed verification. Nothing has been installed yet.
                verified()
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

    def execute(self, job, fence, *, validate_plan=None, prepare_runtime=None):
        check_job(job)
        role = job["role"]
        if job["host"] != self.cfg["host"] or job["action"] == "assign":
            raise ValueError("Wrong worker or action")
        with self.lock, journal_lock(self.root):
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
            if validate_plan is not None:
                validate_plan(plan, state)

            def guard():
                if self.registry("plan", role) != plan:
                    raise RuntimeError("Assignment has changed")
                fence()

            traffic = for_role(self.cfg, role, state)
            if job["action"] == "retire":
                return self.retire(path, state, job, plan, guard, traffic)
            if state.get("retired"):
                raise PermissionError("Role instance permanently retired")
            phase = traffic.phase(state["active"]) if traffic and state else None
            if phase not in (None, "warming", "ready", "standby"):
                raise PermissionError("Active role unavailable for update")
            if state.get("target") == plan["target"]:
                active = state["active"]
                stopped = self.runtime.stopped(active)
                if stopped or phase == "warming":
                    guard()
                    if stopped:
                        if traffic and phase != "warming":
                            traffic.prepare(active, restart=True)
                            save(path, state)
                        self.runtime.restart(active)
                        save(path, state)
                    self.runtime.wait_ready(active)
                    if traffic:
                        self.runtime.hook("probe", role, active)
                    guard()
                    self.runtime.hook("activate", role, active)
                    if traffic:
                        guard()
                        traffic.activate(active)
                if not self.runtime.healthy(active):
                    raise RuntimeError("Assigned role unhealthy")
                return self.report(role, state)
            if phase == "warming":
                raise RuntimeError("Finish the previous restart before upgrading")
            if state:
                old = state["active"]
                if (old["packageId"] != plan["packageId"]
                        or version_tuple(plan["version"]) <= version_tuple(old["version"])):
                    raise ValueError("Non-monotonic role update")
            def prepare():
                guard()
                prepare_runtime(guard)
                guard()

            candidate = self.stage(plan, verified=prepare) if prepare_runtime is not None else self.stage(plan)
            try:
                guard()
                if traffic:
                    traffic.prepare(candidate)
                self.runtime.start(candidate)
                self.runtime.wait_ready(candidate)
                self.runtime.hook("probe", role, candidate)
                guard()
                self.runtime.hook("activate", role, candidate)
                updated = transition(state, plan, candidate, int(time.time()))
                if traffic:
                    guard()
                    old = updated["pending"].get(state["active"]["id"]) if state else None
                    traffic.activate(candidate, old)
                save(path, updated)
            except Exception:
                if traffic:
                    # Do not stop a possibly live target on an ambiguous or unfenced rollback.
                    guard()
                    traffic.abort(candidate, state.get("active"))
                if state:
                    self.runtime.hook("activate", role, state["active"])
                if candidate.get("handle") and self.runtime.alive(candidate):
                    self.runtime.stop(candidate)
                raise
            return self.report(role, updated)

    def retire(self, path, state, job, plan, guard, traffic=None):
        if state.get("target") != plan["target"]:
            raise RuntimeError("Replacement no longer assigned")
        active = state["active"]
        if traffic and job["old"] == active["id"]:
            # An active instance requires an independent operator request at the Primary.
            phase = traffic.phase(active)
            if (state["pending"] or phase not in {"retiring", "retired"}
                    or active["sha256"] != plan["sha256"]):
                raise PermissionError("Explicit shutdown authorization missing")
            if phase == "retiring":
                guard()
                if not self.runtime.stopped(active):
                    self.runtime.hook("drain", job["role"], active)
                    guard()
                    self.runtime.stop(active)
                if not self.runtime.stopped(active):
                    raise RuntimeError("Unconfirmed shutdown")
                guard()
                traffic.confirm_shutdown(active)
            elif not self.runtime.stopped(active):
                raise RuntimeError("Retired service still running")
            state.update(retired=True, reported=False)
            save(path, state)
            return {"retired": active["id"]}
        old = state["pending"].get(job["old"])
        if old is None:
            return self.report(job["role"], state)
        if (old["id"] == active["id"] or old["id"] != job["old"] or old["due"] > time.time()
                or active["sha256"] != plan["sha256"] or not self.runtime.healthy(active)):
            raise RuntimeError("Retirement precondition failed")
        stopped = self.runtime.stopped(old)
        if traffic:
            guard()
            traffic.drain(old, active, stopped=stopped)
        if not stopped:
            if not self.runtime.alive(old):
                raise RuntimeError("Historical service replaced")
            guard()
            self.runtime.hook("drain", job["role"], old)
            if not self.runtime.healthy(active):
                raise RuntimeError("Replacement unhealthy after drain")
            self.runtime.hook("probe", job["role"], active)
            guard()
            self.runtime.stop(old)
        if traffic:
            guard()
            traffic.stopped(old)
        del state["pending"][old["id"]]
        save(path, state)
        return self.report(job["role"], state)
