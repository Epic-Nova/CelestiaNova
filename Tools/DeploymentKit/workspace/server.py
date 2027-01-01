"""A single development/testing workspace. Run on a dedicated, private sandbox host."""

import fcntl
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from compute import auth_env, Compute, ID, check, fresh, port, save
from fleet_common import secret
from private_service import ControlHandler, PrivateServer, private_config, check_tokens
from relay import Relay

IDLE = 1800
LEASE = 45


class Workspace:
    def __init__(self, cfg, compute=None):
        self.cfg = cfg
        self.clock = time.time
        self.lock = threading.RLock()
        self.compute = compute or Compute(cfg)
        self.path = Path(cfg["state_file"])
        check(
            cfg["environment"] == "development"
            and cfg["deployment"] == "testing"
            and self.path.is_absolute()
            and self.path.parent.resolve() == self.path.parent
            and self.path.parent.stat().st_uid == os.geteuid()
            and self.path.parent.stat().st_mode & 0o077 == 0
        )
        self.apps = cfg["services"]
        self.ports = {
            k: port(v["public"]) for k, v in {**self.apps, "db": cfg["db"]}.items()
        }
        if "mariadb" in cfg:
            self.ports["mariadb"] = port(cfg["mariadb"]["public"])
        check(len(set(self.ports.values())) == len(self.ports))
        self.clients = cfg["clients"]
        check_tokens([c["token_file"] for c in self.clients.values()])
        self.users = {c["id"]: c["vpn_ip"] for c in self.clients.values()}
        self.peers = {ip: user for user, ip in self.users.items()}
        check(
            len(self.peers) == len(self.clients)
            and len(self.users) == len(self.clients)
        )
        for user, ip in self.users.items():
            addr = ipaddress.IPv4Address(ip)
            check(
                ID.fullmatch(user)
                and addr.is_private
                and not addr.is_unspecified
                and not addr.is_link_local
                and ip != cfg["bind"]
                and addr not in ipaddress.IPv4Network(cfg["subnet"])
            )
        self.owner = cfg["owner"]
        check(self.owner in self.users)
        self.state = private_config(self.path) if self.path.exists() else None
        self.last_sync = 0
        self.previous = None
        self.mode = None
        self.relays = []
        self.retry_after = 0

    def authenticate(self, cert, token, ip):
        actor = self.clients[hashlib.sha256(cert).hexdigest()]
        if actor["vpn_ip"] != ip or not hmac.compare_digest(
            token, secret(actor["token_file"])
        ):
            raise PermissionError()
        return actor["id"]

    def allowed(self, user, now):
        if user == self.owner:
            return list(self.ports)
        invite = (self.state or {}).get("guests", {}).get(user)
        if not invite or now >= invite["until"]:
            raise PermissionError()
        return invite["services"]

    def authorize(self, user, data):
        with self.lock:
            now = int(self.clock())
            action = data["action"]
            allowed = self.allowed(user, now)
            if action in ("status", "database"):
                check(set(data) == {"action"})
                if action == "database":
                    if (
                        "db" not in allowed
                        or not self.state
                        or self.state["state"] != "running"
                        or now >= self.state["reset_at"]
                    ):
                        raise PermissionError()
                    write = user == self.owner
                    settings = dict(
                        host=self.cfg["bind"],
                        port=self.ports["db"],
                        database="sandbox",
                        username="developer" if write else "observer",
                        password=self.state["writer" if write else "reader"],
                    )
                    if write and "mariadb" in self.cfg:
                        settings["auth"] = auth_env(
                            self.state, self.cfg["bind"], self.ports["mariadb"]
                        )
                    return settings
            elif user != self.owner:
                raise PermissionError()
            elif action == "sync":
                check(
                    set(data) == {"action", "local", "projects"}
                    and type(data["local"]) is list
                    and type(data["projects"]) is list
                    and set(data["local"]) <= set(data["projects"]) <= self.apps.keys()
                )
                active = sorted(set(data["local"]))
                self.last_sync = now
                if active and set(active) - set(self.previous or []):
                    self.mode = "wake"
                if active and not self.state:
                    self.state = fresh(now)
                # Omit previously local services until the user explicitly removes them.
                if self.state:
                    desired = sorted(
                        (set(self.state["local"]) & set(data["projects"])) | set(active)
                    )
                    if desired != self.state["local"]:
                        self.state["local"] = desired
                        if self.state["state"] == "running":
                            self.mode = "wake"
                        save(self.path, self.state)
                self.previous = active
            elif action in ("wake", "pause"):
                check(set(data) == {"action"})
                if not self.state and action == "wake":
                    self.state = fresh(now)
                self.mode = action
            elif action in ("invite", "revoke"):
                guest = data["guest"]
                check(self.state and guest in self.users and guest != self.owner)
                if action == "invite":
                    check(
                        set(data) == {"action", "guest", "services", "minutes"}
                        and type(data["services"]) is list
                        and 0 < len(data["services"])
                        and set(data["services"]) <= (self.ports.keys() - {"mariadb"})
                        and type(data["minutes"]) is int
                        and 1 <= data["minutes"] <= 480
                    )
                    self.state["guests"][guest] = dict(
                        services=sorted(set(data["services"])),
                        until=now + data["minutes"] * 60,
                    )
                else:
                    check(set(data) == {"action", "guest"})
                    self.state["guests"].pop(guest, None)
                save(self.path, self.state)
            else:
                raise ValueError()
            s = self.state or {}
            return dict(
                state=("starting" if self.mode == "wake" else s.get("state", "idle")),
                reset_at=s.get("reset_at"),
                local=[n for n in s.get("local", []) if n in allowed],
                routes={k: self.ports[k] for k in allowed},
                guests={
                    k: v for k, v in s.get("guests", {}).items() if v["until"] > now
                }
                if user == self.owner
                else {},
                services=[name for name in self.apps if name in allowed],
                owner=user == self.owner,
            )

    def destination(self, name, ip, touched, internal=False):
        with self.lock:
            s = self.state
            now = int(self.clock())
            if (
                not s
                or s["state"] != "running"
                or now >= s["reset_at"]
                or self.mode == "pause"
            ):
                return
            if internal:
                if (
                    ipaddress.IPv4Address(ip)
                    not in ipaddress.IPv4Network(self.cfg["subnet"])
                    or name not in s["local"]
                ):
                    return
            elif name not in self.allowed(
                self.peers[ip] if ip in self.peers else None, now
            ):
                return
            if name in s["local"]:
                if (
                    self.previous is None
                    or name not in self.previous
                    or now - self.last_sync > LEASE
                ):
                    return
                result = (self.users[self.owner], self.ports[name])
            else:
                result = (
                    "127.0.0.1",
                    (self.cfg[name] if name in ("db", "mariadb") else self.apps[name])[
                        "backend"
                    ],
                )
            if touched and not internal:
                s["last"] = now
            return result

    def drop_bridges(self):
        while self.relays:
            self.relays.pop().close()

    def tick(self):
        # Only the single background worker calls Docker. HTTP never receives Docker arguments.
        now = int(self.clock())
        with self.lock:
            s = self.state
            if not s:
                return
            if now < self.retry_after and not self.mode:
                return
            if s["state"] == "failed" and not self.mode and now < s["reset_at"]:
                return
            if now >= s["reset_at"]:
                op = "discard"
            elif self.mode:
                op = self.mode
            elif s["state"] == "running" and now - s["last"] >= IDLE:
                op = "pause"
            elif s["state"] in ("starting", "stopping"):
                op = "pause"
            else:
                return
            resume = op == "discard" and (
                self.mode == "wake"
                or (
                    s["state"] == "running"
                    and self.mode != "pause"
                    and now - s["last"] < IDLE
                )
            )
            self.mode = None
            s["state"] = "starting" if op == "wake" else "stopping"
            selected = list(s["local"])
            save(self.path, s)
        try:
            temp = {**s, "local": selected}
            self.drop_bridges()
            if op == "discard":
                self.compute.discard(temp)
            elif op == "wake":
                self.compute.up(temp)
                if self.cfg.get("bridge_routes", True):
                    for name in selected:
                        self.relays.append(
                            Relay(
                                (self.compute.gateway, self.ports[name]),
                                lambda ip, active, n=name: self.destination(
                                    n, ip, active, True
                                ),
                                self.cfg["bind"],
                            )
                        )
            else:
                self.compute.pause(temp)
            with self.lock:
                if op == "discard":
                    self.state = fresh(now)
                    self.state["local"] = s["local"]
                    if resume and not self.mode:
                        self.mode = "wake"
                elif op == "wake":
                    s.update(state="running", seeded=temp["seeded"], last=now)
                else:
                    s["state"] = "paused"
                save(self.path, self.state)
        except Exception as exc:
            with self.lock:
                self.retry_after = now + 60
                self.state["state"] = "failed"
                if op == "wake" and temp["seeded"]:
                    self.state["seeded"] = True
                save(self.path, self.state)
            print(
                "Workspace operation failed",
                op,
                type(exc).__name__,
                file=sys.stderr,
                flush=True,
            )


class Control(ControlHandler):
    def control(self, token, data):
        if self.path != "/v1/development/workspace":
            raise PermissionError()
        workspace = self.server.workspace
        actor = workspace.authenticate(
            self.connection.getpeercert(binary_form=True), token, self.client_address[0]
        )
        return workspace.authorize(actor, data)


def run(cfg):
    with open(cfg["state_file"] + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        workspace = Workspace(cfg)
        with PrivateServer(cfg, Control) as server:
            server.workspace = workspace
            proxies = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for name, p in workspace.ports.items():
                    proxies.append(
                        Relay(
                            (cfg["bind"], p),
                            lambda ip, touch, n=name: workspace.destination(
                                n, ip, touch
                            ),
                            lambda dest: (
                                cfg["bind"]
                                if dest[0] == workspace.users[workspace.owner]
                                else None
                            ),
                        )
                    )

                if workspace.state and workspace.state["state"] == "running":
                    workspace.mode = (
                        "pause"
                        if time.time() - workspace.state["last"] >= IDLE
                        else "wake"
                    )
                while True:
                    workspace.tick()
                    time.sleep(2)
            finally:
                server.shutdown()
                workspace.drop_bridges()
                for relay in proxies:
                    relay.close()


if __name__ == "__main__":
    os.umask(0o077)
    run(private_config(sys.argv[1]))
