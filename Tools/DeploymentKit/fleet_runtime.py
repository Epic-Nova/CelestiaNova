"""Fixed local service adapters. Remote requests cannot select a command, unit or image."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

from celestia_release import parse_time


def command(*argv):
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=60).stdout.strip()


def daemon_args(root, state):
    return [str(root / "bin/CelestiaNova"), "--service-mode", "--status-file",
            str(state / "status.json"), "--status-interval-seconds", "5"]


class Runtime:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mode = cfg["runtime"]
        self.root = Path(cfg["root"]).resolve()
        self.processes = {}
        if self.mode not in {"systemd", "docker", "embedded"}:
            raise ValueError("Invalid runtime")
        if self.mode == "systemd" and self.root != Path("/var/lib/celestia-fleet"):
            raise ValueError("Unexpected systemd unit root")

    def hook(self, phase, role, instance):
        # A site-owned, synchronous traffic/health hook. Never sourced from the role.
        if self.cfg.get("traffic_hook"):
            slot = instance.get("routing")
            extra = (slot["id"], slot["boot_id"]) if slot else ()
            command(self.cfg["traffic_hook"], phase, role, instance["id"], instance["handle"], *extra)

    def start(self, item):
        uid = item["id"]
        root = self.root / "instances" / uid
        if self.mode == "docker":
            image = self.cfg["image"]
            if not re.fullmatch(r"(?:sha256:|[a-z0-9._:/-]+@sha256:)[a-f0-9]{64}", image):
                raise ValueError("Docker requires a pinned local image")
            item["handle"] = command(
                "docker", "run", "--pull=never", "-d", "--init", "--read-only",
                "--name", "nova-" + uid, "--label", "nova.instance=" + uid,
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "10001:10001",
                "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m", "--volume", "nova-" + uid + ":/state",
                "--mount", f"type=bind,src={root},dst=/opt/role,readonly",
                "--workdir", "/opt/role", "--env", "HOME=/state", "--env", "CELESTIA_RUNTIME_ROOT=/state/content",
                "--env", "CELESTIA_LOG_DIRECTORY=/state/logs", "--entrypoint", "/opt/role/bin/CelestiaNova",
                image, *daemon_args(Path("/opt/role"), Path("/state"))[1:])
        elif self.mode == "systemd":
            unit = "celestia-role@" + uid + ".service"
            command("systemctl", "start", unit)
            item["handle"] = command("systemctl", "show", "-p", "InvocationID", "--value", unit)
            if not re.fullmatch("[0-9a-f]{32}", item["handle"]):
                raise RuntimeError("Missing systemd invocation ID")
        else:
            state = self.root / "data" / uid
            state.mkdir(parents=True, mode=0o700, exist_ok=True)
            if os.geteuid() != 0:
                raise RuntimeError("Embedded supervisor needs to drop privileges")
            os.chown(state, 10001, 10001)
            proc = subprocess.Popen(daemon_args(root, state), cwd=root, user=10001, group=10001,
                                    extra_groups=[], env={"HOME": str(state), "PATH": "/usr/bin:/bin",
                                    "CELESTIA_RUNTIME_ROOT": str(state / "content"),
                                    "CELESTIA_LOG_DIRECTORY": str(state / "logs")})
            self.processes[uid] = proc
            item["handle"] = str(proc.pid)

    def alive(self, item):
        uid, handle = item["id"], item["handle"]
        if self.mode == "docker":
            return command("docker", "inspect", "-f",
                           '{{.Id}} {{.State.Running}} {{index .Config.Labels "nova.instance"}}',
                           handle) == f"{handle} true {uid}"
        if self.mode == "systemd":
            unit = "celestia-role@" + uid + ".service"
            return (command("systemctl", "show", "-p", "InvocationID", "--value", unit) == handle
                    and command("systemctl", "is-active", unit) == "active")
        proc = self.processes.get(uid)
        return bool(proc and str(proc.pid) == handle and proc.poll() is None)

    def stopped(self, item):
        uid, handle = item["id"], item["handle"]
        if self.mode == "embedded":
            proc = self.processes.get(uid)
            return proc is None or proc.poll() is not None
        if self.mode == "docker":
            return command("docker", "inspect", "-f",
                           '{{.Id}} {{.State.Status}} {{index .Config.Labels "nova.instance"}}',
                           handle) == f"{handle} exited {uid}"
        return command("systemctl", "show", "-p", "ActiveState", "--value",
                       "celestia-role@" + uid + ".service") in {"inactive", "failed"}

    def restart(self, item):
        if self.mode == "docker":
            command("docker", "start", item["handle"])
        else:
            self.start(item)

    def healthy(self, item):
        if not self.alive(item):
            return False
        if self.mode == "docker":
            raw = command("docker", "exec", item["handle"], "cat", "/state/status.json")
        else:
            folder = self.root / "data" / item["id"] if self.mode == "embedded" else (
                self.root.parent / ("celestia-role-" + item["id"]))
            raw = (folder / "status.json").read_bytes()
        status = json.loads(raw)
        loaded = {x["id"] for x in status["extensions"] if x.get("loaded") is True}
        age = time.time() - parse_time(status["generatedAtUtc"]).timestamp()
        return -10 <= age <= 20 and set(item["extensions"]) <= loaded

    def wait_ready(self, item):
        end = time.monotonic() + self.cfg.get("ready_timeout", 60)
        while time.monotonic() < end:
            try:
                if self.healthy(item):
                    return
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            if self.stopped(item):
                raise RuntimeError("Role stopped before readiness")
            time.sleep(1)
        raise RuntimeError("Role readiness timeout")

    def stop(self, item):
        if not self.alive(item):
            raise RuntimeError("Service identity changed")
        if self.mode == "docker":
            # Never escalate to SIGKILL on timeout.
            command("docker", "kill", "--signal=TERM", item["handle"])
            for _ in range(30):
                if not self.alive(item):
                    return
                time.sleep(1)
            raise RuntimeError("Docker drain timed out")
        if self.mode == "systemd":
            unit = "celestia-role@" + item["id"] + ".service"
            command("systemctl", "stop", unit)
            if command("systemctl", "show", "-p", "ActiveState", "--value", unit) != "inactive":
                raise RuntimeError("Unit did not stop cleanly")
        else:
            proc = self.processes[item["id"]]
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=30)
