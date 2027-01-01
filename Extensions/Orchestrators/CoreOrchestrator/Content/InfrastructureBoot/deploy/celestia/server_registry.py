"""Private, term-fenced server directory. Only an elected node probes or writes.

The signed deployment configuration is the source of allowed destinations.
Reports can change availability and weight, never a URL, owner or service.
"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import tempfile
import threading
import time


API = "/v1/server-registry/"
MAX_BYTES = 256 * 1024
MAX_AGE = 15
LABEL = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")
BOOT = re.compile(r"[0-9a-f]{32}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?")
STATES = {"empty", "warming", "ready", "standby", "offline", "draining", "retiring", "retired"}
UINT64 = (1 << 64) - 1


def require(condition):
    if not condition:
        raise ValueError("Invalid registry message or identity")


def number(value, lower=1, upper=UINT64):
    require(type(value) is int and lower <= value <= upper)
    return value


def private_json(path, *, limit=MAX_BYTES):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1)
        raw = src.read(limit + 1)
        require(len(raw) <= limit)
        data = json.loads(raw)
        require(isinstance(data, dict))
        return data


def write_json(path, data, *, limit=MAX_BYTES):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    require(len(raw) <= limit)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(fd)
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def identity(item):
    return item["service"], item["id"]


def stamp(data):
    entries = json.dumps(data["instances"], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"term": data["term"], "primary": data["primary"], "revision": data["revision"],
            "digest": hashlib.sha256(entries.encode()).hexdigest()}


def declaration(entry):
    config = entry.get("registry", {})
    require(isinstance(config, dict) and set(config) <= {"manager", "role", "network", "site", "weight"})
    data = {"service": entry["service"], "id": entry["id"], "host_id": entry["host_id"],
            "manager": config.get("manager", entry["host_id"]), "network": config.get("network", "first"),
            "site": config.get("site", "local"), "role": config.get("role")}
    require(all((key == "role" and value is None) or LABEL.fullmatch(value) for key, value in data.items()))
    if "gateway" in entry or (data["role"] and (
            entry.get("probe") == "gateway" or data["service"] == "novagatewayservice")):
        # A local update role authorizes a particular class of gateway. A
        # replica's health check must never authorize retirement of a primary.
        require(entry.get("probe") == "gateway" and data["service"] == "novagatewayservice")
        gateway = entry.get("gateway")
        require(isinstance(gateway, dict))
        shared = gateway.get("role") == "shared"
        if shared:
            require(isinstance(gateway.get("workload_cluster"), str)
                    and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", gateway["workload_cluster"]))
        require(set(gateway) == ({"role", "shard", "workload_cluster"} if shared else {"role", "shard"})
                and gateway["role"] in ("primary", "replica", "shared")
                and isinstance(gateway["shard"], str)
                and re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,95}", gateway["shard"]))
        require(entry.get("route", {}).get("upstream", "").startswith("https://"))
    # Detect a changed upstream or deployment mapping without publishing it to callers.
    binding = {k: entry[k] for k in ("probe", "route", "gateway", "public_origin", "health_origin", "health_path") if k in entry}
    data["binding"] = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return data


def initial(entry):
    row = declaration(entry)
    return dict(row, boot_id=None, state="empty" if row["role"] else "ready",
                address=None, version=None, instance_revision=1, activated=0, last_contact=0,
                weight=number(entry.get("registry", {}).get("weight", 100), 1, 100),
                health="unknown", observed=0, due=0, replacement=None)


class Registry:
    def __init__(self, config, topology, clock=time.time):
        self.config, self.topology, self.clock = config, topology, clock
        self.node = config["node"]
        require(LABEL.fullmatch(self.node) and topology.selection == (config["environment"], config["deployment"]))
        self.directory = Path(config["state_dir"])
        st = self.directory.lstat()
        require(self.directory.is_absolute() and stat.S_ISDIR(st.st_mode)
                and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
        require(Path(config["lease_file"]).is_absolute())
        if "bootstrap_term" in config:
            number(config["bootstrap_term"])
        self.entries = {identity(e): (e, u) for e, u in topology.instances}
        self.bindings = {key: declaration(e) for key, (e, _) in self.entries.items()}
        self.path = self.directory / "snapshot.json"
        self.lock = threading.RLock()
        self.current = None
        self.source = None
        self.failed = False
        self.replica = self.directory / "replica.json"
        self.replica_id = None
        self.highwater = self.directory / "accepted.json"
        self.accepted = private_json(self.highwater) if self.highwater.exists() else None

    def now(self):
        return int(self.clock())

    def lease(self):
        lease = private_json(self.config["lease_file"])
        require(LABEL.fullmatch(lease["primary"]) and number(lease["term"]))
        if number(lease["expires_at"]) <= self.now():
            raise PermissionError("Lease expired")
        return lease

    def _check(self, data):
        require(set(data) == {"schema_version", "primary", "term", "revision", "valid_until",
                              "environment", "deployment", "instances"})
        require(number(data["schema_version"]) == 1 and
                self.topology.selection == (data["environment"], data["deployment"]) and
                LABEL.fullmatch(data["primary"]))
        for key in ("term", "revision", "valid_until"):
            number(data[key])
        rows = data["instances"]
        require(isinstance(rows, list) and len(rows) == len(self.bindings)
                and {identity(row) for row in rows} == self.bindings.keys())
        boots = set()
        for row in rows:
            binding = self.bindings[identity(row)]
            require(set(row) == binding.keys() | {"boot_id", "state", "address", "version", "instance_revision",
                                                   "activated", "last_contact", "weight", "health", "observed",
                                                   "due", "replacement"})
            require(all(row[k] == v for k, v in binding.items()))
            require(row["state"] in STATES and row["health"] in {"healthy", "unknown", "unhealthy"})
            number(row["instance_revision"], 1, data["revision"])
            number(row["weight"], 1, 100)
            for key in ("observed", "activated", "last_contact", "due"):
                number(row[key], 0)
            if row["boot_id"] is not None:
                require(BOOT.fullmatch(row["boot_id"]) and row["boot_id"] not in boots)
                boots.add(row["boot_id"])
            if row["state"] == "standby":
                require(row["role"] and row["network"] == "first"
                        and self.entries[identity(row)][0]["gateway"]["role"] in {"replica", "shared"})
            if row["role"] and row["state"] not in {"empty", "retired"}:
                require(row["boot_id"] and VERSION.fullmatch(row["version"]))
            if row["address"] is not None:
                require(isinstance(row["address"], str) and str(ipaddress.ip_address(row["address"])) == row["address"])
            if row["replacement"] is not None:
                require(BOOT.fullmatch(row["replacement"]) and row["due"] > 0)
                self._successor(data, row)
        return data

    def _fence(self, data):
        lease = self.lease()
        if (lease["primary"], lease["term"]) != (data["primary"], data["term"]):
            raise PermissionError("Lease changed")
        return min(lease["expires_at"], self.now() + MAX_AGE)

    def _commit(self, data):
        require(data["primary"] == self.node)
        data["valid_until"] = self._fence(data)
        try:
            write_json(self.path, self._check(data))
        except OSError:
            self.failed = True
            raise
        self.current, self.source = data, self.path
        self._fence(data)

    def _promote(self, lease):
        # A vote alone does not prove a candidate holds the last committed revision.
        # Only an explicit cutover from a fenced writer can lift this interlock.
        saved = None
        if self.path.exists():
            saved = private_json(self.path)
            if (saved["term"], saved["primary"]) == (lease["term"], self.node):
                require(not self.accepted or saved["term"] > self.accepted["term"])
                additions = sorted(self.bindings.keys() - {identity(r) for r in saved["instances"]})
                if additions:
                    # No implicit resurrection when a slot is missing from disk.
                    approval = private_json(self.directory / "admission.json")
                    require(approval == {"primary": self.node, "term": saved["term"], "revision": saved["revision"],
                                         "add": [list(key) for key in additions]})
                    saved["revision"] += 1
                    for key in additions:
                        saved["instances"].append(dict(initial(self.entries[key][0]),
                                                       instance_revision=saved["revision"]))
                    self._commit(saved)
                else:
                    self.current, self.source = self._check(saved), self.path
                return
            require(saved["term"] < lease["term"])
        elif (not self.accepted and not (self.directory / "replica.json").exists()
              and self.config.get("bootstrap_term") == lease["term"]):
            self._commit({"schema_version": 1, "primary": self.node, "term": lease["term"], "revision": 1,
                          "environment": self.topology.selection[0], "deployment": self.topology.selection[1],
                          "instances": [initial(e) for e, _ in self.entries.values()]})
            return
        handoff = private_json(self.directory / "handoff.json")
        data = self._check(private_json(self.directory / "replica.json"))
        require(handoff == {"from": data["primary"], "term": data["term"], "revision": data["revision"],
                            "to": self.node, "next_term": lease["term"]} and data["term"] < lease["term"])
        if saved:
            require(data["term"] > saved["term"] or stamp(saved) == stamp(data))
        if self.accepted:
            self._check_advance(stamp(data))
        data.update(primary=self.node, term=lease["term"], revision=data["revision"] + 1)
        for row in data["instances"]:
            row.update(health="unknown", observed=0)
        self._commit(data)

    def _check_advance(self, new):
        old = self.accepted
        require(not old or new == old or new["term"] > old["term"] or
                (new["term"] == old["term"] and new["primary"] == old["primary"] and
                 new["revision"] > old["revision"]))

    def _state(self, *, write=False):
        if self.failed:
            raise OSError("Uncertain registry persistence")
        lease = self.lease()
        if self.current and (lease["term"] < self.current["term"] or
                             (lease["term"] == self.current["term"] and self.current["primary"] != lease["primary"])):
            raise PermissionError("Lease regressed or conflicted")
        if lease["primary"] == self.node:
            if self.source != self.path or self.current["term"] != lease["term"]:
                self._promote(lease)
            return self.current
        if write:
            raise PermissionError("Replica is read only")
        # MeshCore atomically replaces the file. Revalidate the lease on every read
        # while avoiding repeated parsing of the same snapshot under a burst of reads.
        st = self.replica.lstat()
        file_id = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if self.source == self.replica and self.replica_id == file_id:
            require(self.now() < self.current["valid_until"] <= self.now() + MAX_AGE)
            self.current["valid_until"] = min(self.current["valid_until"], self._fence(self.current))
            return self.current
        data = self._check(private_json(self.replica))
        require(self.now() < data["valid_until"] <= self.now() + MAX_AGE)
        data["valid_until"] = min(data["valid_until"], self._fence(data))
        accepted = stamp(data)
        self._check_advance(accepted)
        if accepted != self.accepted:
            write_json(self.highwater, accepted)
            self.accepted = accepted
        self.current, self.source, self.replica_id = data, self.replica, file_id
        return data

    def snapshot(self, *, primary=False):
        with self.lock:
            data = self._state(write=primary)
            result = deepcopy(data)
            if data["primary"] == self.node:
                result["valid_until"] = self._fence(data)
            return result

    def approved_host(self, host, site, ring):
        """One prerequisite for future placement. Never authorizes a route or role."""
        if not self.config.get("owner_account"):
            return False
        from dashboard_servers import approved
        with self.lock:
            return approved(self, host, site, ring)

    @staticmethod
    def _slot(data, key):
        for row in data["instances"]:
            if identity(row) == key:
                return row
        raise KeyError("Unknown instance")

    def observation(self, entry):
        with self.lock:
            data = self._state(write=True)
            row = self._slot(data, identity(entry))
            if row["state"] in {"empty", "retiring", "retired"}:
                return None
            return data["term"], row["instance_revision"]

    def commit_observations(self, results):
        with self.lock:
            data = deepcopy(self._state(write=True))
            slots = {identity(row): row for row in data["instances"]}
            changed = False
            for key, stamp, health, version, observed in results:
                row = slots[key]
                if (stamp != (data["term"], row["instance_revision"]) or
                        not 0 <= self.now() - observed < MAX_AGE or observed < row["observed"]):
                    continue
                row.update(health=health, observed=observed)
                if health == "healthy":
                    row["last_contact"] = observed
                    if not row["role"] and isinstance(version, str) and LABEL.fullmatch(version):
                        row["version"] = version
                changed = True
            if changed:
                data["revision"] += 1
                self._commit(data)

    def _address(self, peer, data, row, address):
        if address is not None:
            require(isinstance(address, str))
            ip = ipaddress.ip_address(address)
            require(not ip.is_unspecified and not ip.is_multicast and not ip.is_loopback and not ip.is_link_local
                    and not getattr(ip, "scope_id", None) and not getattr(ip, "ipv4_mapped", None))
            if peer["kind"] == "host":
                allowed = [ipaddress.ip_network(cidr) for cidr in peer.get("address_networks", [])]
                if not any(net.prefixlen > 0 and ip in net for net in allowed):
                    raise PermissionError("Address outside assigned host networks")
            address = str(ip)
            require(all(other["address"] != address or other["host_id"] == row["host_id"]
                        or other["network"] != row["network"] for other in data["instances"]))
        row["address"] = address

    def _allowed(self, peer, data, message):
        if number(message["term"]) != data["term"]:
            raise PermissionError("Stale election")
        row = self._slot(data, identity(message))
        if peer["kind"] == "host":
            if (peer["host"] != row["manager"] or not row["role"] or
                    row["role"] != message["role"] or row["role"] not in peer["roles"]):
                raise PermissionError("Host cannot manage this role")
        elif peer["kind"] != "operator":
            raise PermissionError("Operator or managing host required")
        return row

    @staticmethod
    def _successor(data, row):
        by_boot = {item["boot_id"]: item for item in data["instances"] if item["boot_id"]}
        current = row
        visited = set()
        while current["replacement"]:
            require(current["boot_id"] not in visited)
            visited.add(current["boot_id"])
            current = by_boot[current["replacement"]]
            require(all(current[key] == row[key] for key in ("service", "role", "manager")))
        return current

    def event(self, peer, message):
        action = message["action"]
        with self.lock:
            current = self._state(write=True)
            original = self._allowed(peer, current, message)
            if action == "inspect":
                return deepcopy(original)
            if (number(message["instance_revision"]) != original["instance_revision"] or
                    original["state"] == "retired"):
                raise PermissionError("Retired or outdated instance")
            if not original["role"] and action not in {"offline", "restore", "kill", "address", "weight"}:
                raise PermissionError("Unmanaged service")
            if action == "killed" and peer["kind"] != "host":
                raise PermissionError("Managing host must confirm shutdown")
            if original["state"] == "retiring" and action != "killed":
                raise PermissionError("Shutdown requested")
            if action not in {"warm", "activate", "abort", "drain", "stop", "restart", "killed"} and peer["kind"] != "operator":
                raise PermissionError("Operator required")
            key = identity(original)
            if action == "activate":
                require(original["state"] == "warming" and message["boot_id"] == original["boot_id"])
            if action == "drain":
                require(original["state"] in {"ready", "standby", "draining"} and original["replacement"]
                        and original["due"] <= self.now())
                key = (original["service"], message["active"]["id"])
                replacement = self._slot(current, key)
                require(self._successor(current, original) is replacement
                        and replacement["boot_id"] == message["active"]["boot_id"] and replacement["state"] == "ready")
        if action in {"activate", "drain"}:
            # Never hold the write lock across a remote readiness check.
            entry, upstream = self.entries[key]
            if entry.get("gateway", {}).get("role") == "shared":
                self.topology.observe_instance(entry, upstream, require_workload=True)
            else:
                self.topology.observe_instance(entry, upstream)
        with self.lock:
            data = deepcopy(self._state(write=True))
            row = self._allowed(peer, data, message)
            if (original["instance_revision"] != row["instance_revision"] or (action == "drain" and
                    self._slot(data, key)["instance_revision"] != replacement["instance_revision"])):
                raise PermissionError("Concurrent change")
            data["revision"] += 1
            if action in {"warm", "restart"} and "address" in message:
                self._address(peer, data, row, message["address"])
            self._transition(data, row, message)
            row["instance_revision"] = data["revision"]
            self._commit(data)
            return deepcopy(row)

    def _transition(self, data, row, message):
        action = message["action"]
        boot = message["boot_id"]
        if action in {"warm", "restart"}:
            require(row["role"] and BOOT.fullmatch(boot)
                    and all(other["boot_id"] != boot for other in data["instances"]))
            if action == "restart":
                require(row["state"] in {"ready", "standby"} and message["previous_boot"] == row["boot_id"]
                        and row["version"] == message["version"] and not row["replacement"])
                for prior in data["instances"]:
                    if prior["replacement"] == row["boot_id"]:
                        prior.update(replacement=boot, instance_revision=data["revision"])
            else:
                require(row["state"] == "empty")
            require(isinstance(message["version"], str) and len(message["version"]) <= 128 and
                    VERSION.fullmatch(message["version"]))
            row.update(state="warming", boot_id=boot, version=message["version"], observed=0,
                       activated=0, health="unknown", due=0, replacement=None)
            return
        if row["boot_id"] != boot:
            raise PermissionError("Different boot identity")
        if action in {"activate", "abort"}:
            old = message.get("previous")
            if old:
                other = self._slot(data, (row["service"], old["id"]))
                require(other is not row and other["role"] == row["role"] and other["manager"] == row["manager"]
                        and other["boot_id"] == old["boot_id"] and other["state"] in {"ready", "standby"})
                require(self.entries[identity(row)][0].get("gateway") ==
                        self.entries[identity(other)][0].get("gateway"))
                if action == "activate":
                    require(other["replacement"] is None)
                    other.update(replacement=row["boot_id"], due=number(old["due"]), instance_revision=data["revision"])
                elif other["replacement"] == row["boot_id"]:
                    other.update(replacement=None, due=0, instance_revision=data["revision"])
            if action == "activate":
                now = self.now()
                row.update(state="ready", health="healthy", observed=now, activated=now, last_contact=now)
            else:
                require(row["state"] in {"warming", "ready"} and not row["replacement"]
                        and not any(item["replacement"] == boot for item in data["instances"]))
                row.update(state="empty", address=None, boot_id=None, health="unknown", version=None, observed=0)
        elif action == "drain":
            require(row["state"] in {"ready", "standby", "draining"} and row["replacement"])
            row["state"] = "draining"
        elif action == "stop":
            require(row["state"] == "draining")
            for prior in data["instances"]:
                if prior["replacement"] == boot:
                    prior.update(replacement=row["replacement"], instance_revision=data["revision"])
            row.update(state="empty", address=None, boot_id=None, health="unknown", version=None,
                       replacement=None, due=0, observed=0)
        elif action == "offline":
            require(row["state"] in {"ready", "standby"})
            row["state"] = "offline"
        elif action == "restore":
            require(row["state"] == "offline")
            row.update(state="ready", health="unknown", observed=0)
        elif action == "kill":
            # Never infer a successful shutdown solely from a failed probe.
            require(row["state"] in {"offline", "empty"})
            if row["role"] and boot:
                require(message.get("confirm") == boot and not row["replacement"]
                        and not any(r["replacement"] == boot for r in data["instances"]))
                row.update(state="retiring", health="unknown", observed=0)
            else:
                require(message["stopped"] is True)
                row.update(state="retired", address=None, health="unknown", observed=0, version=None)
        elif action == "killed":
            require(row["state"] == "retiring" and message["stopped"] is True)
            row.update(state="retired", address=None, health="unknown", observed=0, version=None)
        elif action == "address":
            self._address({"kind": "operator"}, data, row, message["address"])
        elif action == "weight":
            row["weight"] = number(message["weight"], 1, 100)
        else:
            raise ValueError("Unknown registry action")

    def _capacity(self, peer, data):
        # A certificate pin binds the controller to one pool. Slot families
        # follow Fleet blue/green swaps without granting any provisioning rights.
        require(peer["kind"] == "autoscaler" and LABEL.fullmatch(peer["group"])
                and (peer["environment"], peer["deployment"]) == (data["environment"], data["deployment"])
                and len(peer["base"]) >= 2 and peer["reserve"])
        result = {k: peer[k] for k in ("group", "region", "shard", "workload_cluster")}
        result.update(term=data["term"], environment=data["environment"], deployment=data["deployment"],
                      generation=0, targets={})
        owners, base_hosts = set(), set()
        now = self.now()
        for tier in ("base", "reserve"):
            for family in peer[tier]:
                require(isinstance(family, list) and family and len(set(family)) == len(family))
                rows = [self._slot(data, ("novagatewayservice", slot)) for slot in family]
                owner = (rows[0]["manager"], rows[0]["role"])
                require(owner[1] and owner not in owners)
                owners.add(owner)
                if tier == "base":
                    base_hosts.add(owner[0])
                for row in rows:
                    gateway = self.entries[identity(row)][0]["gateway"]
                    require((row["manager"], row["role"]) == owner and row["network"] == "first"
                            and row["site"] == peer["region"] and gateway["shard"] == peer["shard"]
                            and gateway.get("workload_cluster") == peer["workload_cluster"]
                            and (tier == "base" or gateway["role"] != "primary"))
                    result["generation"] = max(result["generation"], row["instance_revision"])
                live = [r for r in rows if r["state"] not in {"empty", "retired"}]
                # Freeze this pool while a rollout or a retirement is in flight.
                require(len(live) <= 1)
                row = live[0] if live else rows[0]
                require(row["state"] in {"ready", "standby", "offline", "empty", "retired"}
                        and not row["replacement"] and not row["due"]
                        and not any(r["replacement"] and r["replacement"] == row["boot_id"]
                                    for r in data["instances"]))
                result["targets"][row["id"]] = dict(
                    tier=tier, state=row["state"], activated=row["activated"],
                    healthy=row["health"] == "healthy" and 0 <= now - row["observed"] < MAX_AGE)
        require(len(base_hosts) >= 2)
        return result

    def capacity(self, peer, change=None):
        if peer.get("kind") != "autoscaler":
            raise PermissionError("Autoscaler required")
        with self.lock:
            view = self._capacity(peer, self._state(write=True))
            if change is None:
                return view
            require(set(change) == {"term", "generation", "id", "action"})
            require(number(change["term"]) == view["term"] and number(change["generation"]) == view["generation"])
            key = ("novagatewayservice", change["id"])
            target = view["targets"][key[1]]
            require(target["tier"] == "reserve" and target["healthy"])
            resume = change["action"] == "resume"
            require((resume and target["state"] == "standby")
                    or (change["action"] == "standby" and target["state"] == "ready"))
        # A published route can be healthy while its workload DB is down.
        # Before parking any reserve, recheck every retained base workload.
        check = [key] if resume else [(key[0], k) for k, t in view["targets"].items() if t["tier"] == "base"]
        deadline = time.monotonic() + 3
        for identity_key in check:
            entry, upstream = self.entries[identity_key]
            self.topology.observe_instance(entry, upstream, require_workload=entry["gateway"]["role"] == "shared")
            require(time.monotonic() < deadline)
        with self.lock:
            data = deepcopy(self._state(write=True))
            current = self._capacity(peer, data)
            require(view == current)
            now = self.now()
            if not resume:
                require(all(t["healthy"] and t["state"] == "ready" and now - t["activated"] >= 30
                            for t in current["targets"].values() if t["tier"] == "base"))
            row = self._slot(data, key)
            data["revision"] += 1
            row.update(state="ready" if resume else "standby", instance_revision=data["revision"])
            if resume:
                row.update(activated=now, observed=now, last_contact=now)
            self._commit(data)
            return self._capacity(peer, data)

    def dns_inventory(self):
        # Only approved gateway routes, no peer identities, private IPs or
        # service origins. The DNS primary must still preview and apply this.
        view = self.eligibility(primary=True)
        instances = []
        for row in view["instances"]:
            entry, _ = self.entries[identity(row)]
            if entry.get("registry", {}).get("network", "first") != "first":
                continue
            instances.append({"service": row["service"], "id": row["id"], "host_id": row["host_id"],
                              "environment": view["environment"], "deployment": view["deployment"],
                              "hostname": row["public_origin"].removeprefix("https://")})
        return {"schema_version": 1, "term": view["term"], "revision": view["revision"],
                "instances": instances}

    def eligibility(self, *, primary=False):
        snapshot = self.snapshot(primary=primary)
        now = self.now()
        eligible = []
        fresh = snapshot["valid_until"]
        for row in snapshot["instances"]:
            entry, upstream = self.entries[identity(row)]
            if ("route" not in entry or upstream is None or row["state"] != "ready" or row["health"] != "healthy"
                    or not 0 <= now - row["observed"] < MAX_AGE or (row["due"] and row["due"] <= now)):
                continue
            weight = row["weight"]
            if row["activated"]:
                # After the first successful probe, ramp to configured capacity over 30 s.
                weight = max(1, weight * min(30, 3 + max(0, now - row["activated"])) // 30)
            if row["replacement"]:
                until = row["due"]
                replacement = self._successor(snapshot, row)
                if (replacement["state"] == "ready" and replacement["health"] == "healthy"
                        and 0 <= now - replacement["observed"] < MAX_AGE):
                    until = min(until, replacement["activated"] + 30)
                if until <= now:
                    continue
                fresh = min(fresh, until)
                weight = max(1, weight * min(30, until - now) // 30)
            fresh = min(fresh, row["observed"] + MAX_AGE)
            eligible.append({"service": row["service"], "id": row["id"], "host_id": row["host_id"],
                             "public_origin": entry["route"]["public_origin"], "weight": weight,
                             "instance_revision": row["instance_revision"], "update_phase": "ready"})
        return {**snapshot, "instances": eligible, "valid_until": fresh}

    def renew(self):
        with self.lock:
            data = self._state(write=True)
            if data["valid_until"] <= self.now() + 8 and self._fence(data) > data["valid_until"]:
                self._commit(deepcopy(data))


UNAVAILABLE = (OSError, KeyError, ValueError, TypeError, RecursionError, AttributeError,
               http.client.HTTPException)


class RegistryHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def request_data(self):
        fingerprint = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
        peer = self.server.peers.get(fingerprint)
        if self.command == "GET" and self.path == API + "dns-inventory":
            if not peer or peer["kind"] not in {"operator", "dns-reader"}:
                raise PermissionError()
            return self.server.registry.dns_inventory()
        if self.command == "GET" and self.path == API + "snapshot":
            if not peer or peer["kind"] != "replica" or not LABEL.fullmatch(peer["node"]):
                raise PermissionError()
            return self.server.registry.snapshot(primary=True)
        enrollment = self.path == API + "enroll"
        if enrollment and (peer or not self.server.registry.config.get("listener", {}).get("enrollment_ca")):
            raise PermissionError()
        capacity = self.path == API + "capacity"
        if capacity and self.command == "GET" and peer:
            return self.server.registry.capacity(peer)
        if self.command != "POST" or (not (capacity or enrollment) and self.path != API + "event"):
            raise PermissionError()
        require(self.headers.get_content_type() == "application/json" and
                len(self.headers.get_all("Content-Length", [])) == 1 and not self.headers.get("Transfer-Encoding"))
        size = number(int(self.headers["Content-Length"]), 1, 2048)
        body = self.rfile.read(size)
        if enrollment:
            from dashboard_servers import enroll
            certificate = self.connection.getpeercert()
            return enroll(self.server.registry, fingerprint, int(ssl.cert_time_to_seconds(certificate["notAfter"])), body)
        if capacity and peer:
            change = json.loads(body)
            require(isinstance(change, dict))
            return self.server.registry.capacity(peer, change)
        if not peer or peer["kind"] not in {"host", "operator"}:
            raise PermissionError()
        return self.server.registry.event(peer, json.loads(body))

    def respond(self):
        try:
            result = self.request_data()
            status = 200
        except PermissionError:
            status, result = 403, {"error": "forbidden"}
        except UNAVAILABLE:
            status, result = 503, {"error": "unavailable"}
        data = json.dumps(result, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = respond


class BoundedHTTPServer(http.server.ThreadingHTTPServer):
    """Keep slow TLS handshakes and handlers off the accept loop."""
    request_queue_size = 64
    client_timeout = 3

    def __init__(self, address, handler, context=None):
        self.capacity = threading.BoundedSemaphore(16)
        self.context = context
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.capacity.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(self.client_timeout)
            if self.context is None:
                self.finish_request(request, client_address)
                return
            with self.context.wrap_socket(request, server_side=True) as client:
                self.finish_request(client, client_address)
        except OSError:
            pass
        finally:
            request.close()
            self.capacity.release()


class RegistryServer(BoundedHTTPServer):
    """Dedicated mTLS listener. Never expose the inventory through /catalog."""

    def __init__(self, registry, config):
        self.registry = registry
        self.peers = config["peers"]
        require(all(re.fullmatch("[0-9a-f]{64}", fingerprint) for fingerprint in self.peers))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_3
        self.context.load_cert_chain(config["cert"], config["key"])
        if "enrollment_ca" in config:
            # Enrollment-only listeners cannot authenticate traffic operators,
            # replicas, DNS readers or hosts with service management privileges.
            require(not self.peers and registry.config.get("owner_account") and registry.config["listener"] == config)
            authority = Path(config["ca_file"]).read_bytes()
            require(hashlib.sha256(authority).hexdigest() == config["enrollment_ca"])
            self.context.load_verify_locations(cadata=authority.decode("ascii"))
        else:
            self.context.load_verify_locations(cafile=config["ca_file"])
        self.context.verify_mode = ssl.CERT_REQUIRED
        address = ipaddress.IPv4Address(config["address"])
        require(address.is_private and not address.is_unspecified and not address.is_multicast)
        super().__init__((str(address), number(config.get("port", 19443), 0, 65535)), RegistryHandler, self.context)



@contextmanager
def serve_registry(registry):
    if registry is None:
        yield
        return
    import fcntl
    with (registry.directory / "daemon.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not registry.config.get("listener"):
            yield
            return
        with RegistryServer(registry, registry.config["listener"]) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                yield
            finally:
                server.shutdown()
                worker.join()
