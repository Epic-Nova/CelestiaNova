"""Private per-user desktop agent. Stdio belongs to its parent UI, never to a web listener."""

import fcntl
import ipaddress
import json
import re
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import time
import tempfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from compute import check, ID, port, save
from fleet_common import call
from private_service import private_config, origin
from relay import Relay
from nova_promote import submit


def local(port_number):
    try:
        with socket.create_connection(("127.0.0.1", port_number), timeout=0.25):
            return True
    except OSError:
        return False


def vpn(name, start=False, address=None):
    # Some WireGuard.app profiles expose a utun address but no scutil service.
    # This signal never authorizes a request. The controller still verifies mTLS and peer IP.
    if address and sys.platform == "darwin":
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.bind((address, 0))
            return "VPN address active"
        except OSError:
            pass
    if sys.platform != "darwin":
        return "Use system VPN"

    def run(op):
        return subprocess.run(
            ["/usr/sbin/scutil", "--nc", op, name],
            timeout=5,
            capture_output=True,
            text=True,
        )

    if not name or name.startswith("-"):
        return "Disconnected"
    try:
        state = run("status").stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return "Disconnected"
    if state and state[0] in ("Connected", "Connecting"):
        return state[0]
    if start:
        try:
            if run("start").returncode == 0:
                return "Connecting"
        except (OSError, subprocess.TimeoutExpired):
            pass
    return "Disconnected"


class Agent:
    def __init__(self, path):
        self.path = path
        self.cfg = private_config(path)
        self.projects = self.cfg.get("projects", {})
        self.relays = {}
        self.started = None
        self.retry_after = 0
        self.message = ""
        self.control_ip = self.cfg["server_ip"]
        self.ip = self.cfg["vpn_ip"]
        check(
            self.control_ip != self.ip
            and all(
                ipaddress.IPv4Address(x).is_private
                and not ipaddress.IPv4Address(x).is_unspecified
                and not ipaddress.IPv4Address(x).is_link_local
                for x in (self.control_ip, self.ip)
            )
        )
        check(path.parent.stat().st_mode & 0o077 == 0 and len(self.projects) <= 24)
        for key, p in self.projects.items():
            check(ID.fullmatch(key) and port(p))
        origin(self.cfg["origin"])

    def request(self, **body):
        return call(
            self.cfg,
            self.cfg["origin"],
            "/v1/development/workspace",
            body,
            token=self.cfg["workspace_token_file"],
            mutual=True,
            timeout=8,
        )

    def close(self):
        for _, relay in self.relays.values():
            relay.close()
        self.relays.clear()

    def update(self, command):
        action = command["action"]
        if action in ("add", "remove"):
            name = command["name"]
            check(
                ID.fullmatch(name)
                and name not in ("db", "redis", "mariadb", "auth-seed")
            )
            updated = dict(self.projects)
            if action == "add":
                updated[name] = port(command["port"])
            else:
                updated.pop(name, None)
            check(len(updated) <= 24 and len(set(updated.values())) == len(updated))
            save(self.path, dict(self.cfg, projects=updated))
            self.projects = updated
            self.close()
            self.started = True
            return "Project list saved."
        if action == "connect":
            self.started = True
            return vpn(self.cfg["vpn_name"], True, self.ip)
        if action == "database":
            result = self.request(action="database")
            check(
                result["host"] == self.control_ip
                and result["username"] in ("developer", "observer")
                and result["database"] == "sandbox"
                and len(result["password"]) == 64
                and all(c in "0123456789abcdef" for c in result["password"])
            )
            dest = self.path.with_name(self.path.stem + ".db.env")
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
                os.fchmod(f.fileno(), 0o600)
                for key in ("host", "port", "database", "username", "password"):
                    value = port(result[key]) if key == "port" else result[key]
                    f.write(f"DB_{key.upper()}={value}\n".encode())
                os.replace(f.name, dest)
            if "auth" in result:
                settings = result["auth"]
                from compute import auth_env

                check(
                    set(settings)
                    == set(
                        auth_env(
                            dict(app_key="", auth_secret="", restrictions_secret="")
                        )
                    )
                )
                for key, value in settings.items():
                    check(
                        isinstance(value, str)
                        and re.fullmatch(r"[a-zA-Z0-9._:/+=-]{1,128}", value)
                    )
                    if key.endswith("_HOST"):
                        check(value == self.control_ip)
                target = self.path.with_name(self.path.stem + ".auth.env")
                with tempfile.NamedTemporaryFile(
                    dir=target.parent, delete=False
                ) as out:
                    os.fchmod(out.fileno(), 0o600)
                    for key, value in settings.items():
                        out.write(f"{key}={value}\n".encode())
                    os.replace(out.name, target)
                return (
                    "Saved private "
                    + dest.name
                    + " and "
                    + target.name
                    + ". Refresh both after reset."
                )
            return (
                "Saved " + dest.name + " beside your profile. Refresh it after reset."
            )
        if action in ("promote", "inspect", "upload"):
            cfg = private_config(self.cfg["packages"])
            bundle = command["bundle"]
            check(re.fullmatch("[a-z0-9][a-z0-9.-]{0,62}", bundle))
            root = Path(cfg["outbox"]).resolve(strict=True)
            folder = root / bundle
            check(folder.resolve(strict=True) == folder)
            manifest = json.loads((folder / "release.json").read_bytes())
            identity = (
                manifest["packageId"],
                manifest["version"],
                manifest["package"]["sha256"],
            )
            if action == "upload":
                sys.path.insert(
                    0,
                    str(
                        HERE.parents[2]
                        / "Extensions/Services/Infrastructure/NovaPackageService/Content/Runtime"
                    ),
                )
                from package_service import manage

                # A misconfigured client must not upload to a legacy or production endpoint.
                intake = call(
                    cfg,
                    cfg["origin"],
                    "/v1/promotions",
                    {"action": "intake", "service": identity[0]},
                    token=cfg["promotion_token_file"],
                    mutual=True,
                    timeout=8,
                )
                check(
                    intake == {"stage": "development/testing", "service": identity[0]}
                )
                result = manage(cfg, dict(operation="publish", bundle=bundle))
                check(result["sha256"] == identity[2])
                return (
                    "Uploaded " + identity[0] + " " + identity[1] + " to Dev Testing."
                )
            state = submit(cfg, "status", *identity)
            if action == "inspect":
                self.review = (bundle, identity, state["stage"])
                missing = (
                    "Ready"
                    if state["verified"]
                    else "Needs verified checks"
                    if state["published"]
                    else "Awaiting signed publication"
                )
                return f"{identity[0]} {identity[1]} · {state['stage']} → {state['next'] or 'complete'} · {missing} · {identity[2]}"
            check(
                getattr(self, "review", None) == (bundle, identity, state["stage"])
                and state["verified"]
                and state["stage"].startswith("development/")
                and state["stage"] != "development/release"
            )
            self.review = None
            result = submit(
                cfg, "promote", *identity, stage=state["stage"], proof=command["proof"]
            )
            return (
                "Approved for "
                + result["stage"]
                + ". Publisher must deliver the signed bundle."
            )
        check(action in ("pause", "wake", "invite", "revoke"))
        self.started = True
        self.request(**command)
        return "Request accepted."

    def tick(self):
        detected = sorted(name for name, p in self.projects.items() if local(p))
        if self.started is None:
            self.started = bool(detected)
        if detected:
            self.started = True
        now = time.monotonic()
        start = (
            bool(detected)
            and now >= self.retry_after
            and self.cfg.get("auto_vpn", True)
        )
        if start:
            self.retry_after = now + 60
        status = vpn(self.cfg["vpn_name"], start, self.ip)
        result = dict(
            projects=self.projects,
            detected=detected,
            vpn=status,
            workspace=self.cfg["name"],
            state="idle",
        )
        if not self.started:
            return result
        try:
            if status in ("Disconnected", "Connecting"):
                self.close()
                return dict(result, state="waiting for VPN")
            view = self.request(action="status")
            if view["owner"]:
                check(set(self.projects) <= set(view["services"]))
                wanted = {
                    k: (port(view["routes"][k]), self.projects[k]) for k in detected
                }
                for key, (pair, relay) in list(self.relays.items()):
                    if wanted.get(key) != pair:
                        relay.close()
                        del self.relays[key]
                for key, pair in wanted.items():
                    if key not in self.relays:
                        bridge = Relay(
                            (self.ip, pair[0]),
                            lambda ip, touch, p=pair[1]: (
                                ("127.0.0.1", p) if ip == self.control_ip else None
                            ),
                        )
                        self.relays[key] = (pair, bridge)
                view = self.request(
                    action="sync", local=detected, projects=sorted(self.projects)
                )
            return dict(
                result,
                **{
                    k: view[k]
                    for k in (
                        "owner",
                        "services",
                        "routes",
                        "guests",
                        "state",
                        "reset_at",
                    )
                },
            )
        except (OSError, ValueError, RuntimeError, KeyError):
            self.close()
            return dict(
                result,
                state="unavailable",
                error="Check VPN, client enrollment and configured service names.",
            )


def run(path):
    agent = Agent(path)
    try:
        with path.with_suffix(".agent.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            while True:
                result = agent.tick()
                print(json.dumps(dict(result, message=agent.message)), flush=True)
                if select.select([sys.stdin], [], [], 8)[0]:
                    line = sys.stdin.readline(8192)
                    if not line:
                        break
                    try:
                        agent.message = agent.update(json.loads(line))
                    except Exception as exc:
                        agent.message = (
                            "Request failed · "
                            + type(exc).__name__
                            + ". Check the current stage and access grants."
                        )
    finally:
        agent.close()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run(Path(sys.argv[1]).absolute())
    except Exception as exc:
        print(
            json.dumps(
                dict(
                    state="unavailable",
                    error="Close other clients and check your private profile · "
                    + type(exc).__name__,
                )
            ),
            flush=True,
        )
        sys.exit(1)
