import http.client
import json
import os
import pathlib
import queue
import re
import ssl
import threading
import time
from urllib.parse import urlsplit

from websites import website
from server_registry import Registry, UNAVAILABLE, private_json


PROBES = {
    "primary": ("celestia-primary", 19080, "/status", "ready"),
    "gateway": ("gateway-runtime", 8090, "/gateway/v1/status", "ready"),
    "auth": ("auth-api", 8080, "/up", None),
    "cdn": ("cdn", 8091, "/v1/cdn/status", "ready"),
    "storage": ("storage-api", 8075, "/health", "ready"),
}
ROUTED_SERVICES = {
    "primary": "celestia-primary",
    "gateway": "novagatewayservice",
    "auth": "auth-api",
    "cdn": "novacdnservice",
}
SANDBOX_NAMES = {"production": "yukichans-empire", "staging": "akiras-harbor", "development": "sakuras-playtime"}
DEPLOYMENT_NAMES = {"release": "hikarukuns-path", "beta": "satoshis-venture", "alpha": "akitos-genesis",
                    "testing": "satorus-laboratory"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
HTTPS_ORIGIN = re.compile(r"https://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?")
PUBLIC_FIELDS = ("service", "id", "name", "host_id")
MAX_INSTANCES = 128
MAX_INVENTORY_BYTES = 64 * 1024
PROBE_WORKERS = 16
PROBE_INTERVAL_SECONDS = 5
PROBE_MAX_AGE_SECONDS = 15
PROBE_TIMEOUT_SECONDS = 0.8


def load_cdn_service(environment, deployment):
    path = os.environ.get("CELESTIA_CDN_CATALOG_DESCRIPTOR")
    if not path:
        return None
    try:
        with pathlib.Path(path).open("rb") as source:
            raw = source.read(32 * 1024 + 1)
        if len(raw) > 32 * 1024:
            return None
        descriptor = json.loads(raw)
        if descriptor["id"] != "novacdnservice" or descriptor["name"] != "NovaCDNService" or not ID.fullmatch(descriptor["version"]):
            return None
        publication = descriptor["optional"]["publicApi"]
        endpoints = publication["endpoints"]
        if not isinstance(endpoints, list) or not 0 < len(endpoints) <= 32:
            return None
        return {"id": descriptor["id"], "name": descriptor["name"], "version": descriptor["version"],
                "environment": environment, "deployment": deployment, "layer": "artifacts",
                "dependencies": ["auth-api"], "endpoints": endpoints,
                **({"portal": publication["portal"]} if "portal" in publication else {})}
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return None


def load_storage_service(environment, deployment):
    path = os.environ.get("CELESTIA_STORAGE_CATALOG_DESCRIPTOR")
    if not path:
        return None
    try:
        with pathlib.Path(path).open("rb") as source:
            raw = source.read(32 * 1024 + 1)
        if len(raw) > 32 * 1024:
            return None
        descriptor = json.loads(raw)
        if descriptor["id"] != "novastorageservice" or descriptor["name"] != "NovaStorageService" or not ID.fullmatch(descriptor["version"]):
            return None
        publication = descriptor.get("optional", {}).get("dashboardApi", {})
        return {"id": descriptor["id"], "name": "Storage API", "version": descriptor["version"],
                "environment": environment, "deployment": deployment, "layer": "artifacts",
                "dependencies": ["auth-api", "novacdnservice"], "endpoints": [],
                **({"portal": publication["portal"]} if "portal" in publication else {})}
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return None


def validate_route(entry):
    route = entry["route"]
    if not isinstance(route, dict):
        raise ValueError("Invalid instance route")
    environment = route.get("environment")
    deployment = route.get("deployment")
    if (not isinstance(environment, str) or environment not in SANDBOX_NAMES
            or not isinstance(deployment, str) or deployment not in DEPLOYMENT_NAMES):
        raise ValueError("Invalid instance route scope")

    origin = route.get("public_origin")
    if not isinstance(origin, str) or len(origin) > 240 or not origin.startswith("https://"):
        raise ValueError("Invalid instance branch origin")
    expected = f'https://{entry["service"]}.{SANDBOX_NAMES[environment]}.{entry["host_id"]}.{DEPLOYMENT_NAMES[deployment]}.epicnova.net'
    if (origin != expected or entry["host_id"].startswith("cmd-")
            or not all(DNS_LABEL.fullmatch(entry[key]) for key in ("service", "host_id", "id"))):
        raise ValueError("Invalid instance branch origin")

    probe = entry["probe"]
    if ROUTED_SERVICES.get(probe) != entry["service"]:
        raise ValueError("Invalid instance route service")
    host, port, _, _ = PROBES[probe]
    upstream = route.get("upstream")
    if upstream == f"http://{host}:{port}":
        return (environment, deployment), urlsplit(upstream)
    if not isinstance(upstream, str) or len(upstream) > 240 or not HTTPS_ORIGIN.fullmatch(upstream):
        raise ValueError("Invalid instance route upstream")
    target = urlsplit(upstream)
    authority = target.hostname.removesuffix(".").split(".")
    if (target.port == 0 or (len(authority) >= 4 and authority[-2:] == ["epicnova", "net"]
                             and (authority[1] in (*DEPLOYMENT_NAMES.values(), *SANDBOX_NAMES.values()) or authority[-3] in DEPLOYMENT_NAMES.values()))):
        raise ValueError("Invalid instance route upstream")
    return (environment, deployment), target


class Topology:
    def __init__(self, observe_primary, environment, deployment, clock=time.monotonic):
        self.observe_primary = observe_primary
        self.gateway_host = os.environ.get("CELESTIA_GATEWAY_PROBE_HOST")
        if self.gateway_host is not None and (len(self.gateway_host) > 253 or not all(
                DNS_LABEL.fullmatch(label) for label in self.gateway_host.split("."))):
            raise ValueError("Invalid gateway probe hostname")
        self.selection = (environment, deployment)
        self.clock = clock
        self.instances = []
        self.observations = {}
        self.completed = None
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.tls = ssl.create_default_context()
        self.optional_services = {"cdn": load_cdn_service(environment, deployment),
                                  "storage": load_storage_service(environment, deployment)}
        self.seen = set()
        self.website_services = {}
        path = os.environ.get("CELESTIA_STATUS_INSTANCES_FILE")
        if path:
            with pathlib.Path(path).open("rb") as source:
                raw = source.read(MAX_INVENTORY_BYTES + 1)
            if len(raw) > MAX_INVENTORY_BYTES:
                raise ValueError("Instance declaration exceeds its byte limit")
            document = json.loads(raw)
            instances = document.get("instances")
            if (type(document.get("schema_version")) is not int or document["schema_version"] != 1
                    or not isinstance(instances, list) or len(instances) > MAX_INSTANCES):
                raise ValueError("Invalid instance declarations")
            ids = set()
            origins = set()
            for entry in instances:
                values = tuple(entry[key] for key in ("service", "id", "host_id"))
                if any(not isinstance(value, str) or not ID.fullmatch(value) for value in values):
                    raise ValueError("Invalid instance declaration")
                if entry["probe"] == "website":
                    _, target, path = website(entry)
                    if (entry["environment"], entry["deployment"]) != self.selection:
                        continue
                    if values[:2] in ids:
                        raise ValueError("Duplicate website instance")
                    service = {"id": entry["service"], "name": entry["name"], "environment": environment,
                               "deployment": deployment, "layer": "edge", "dependencies": entry["dependencies"], "endpoints": []}
                    if self.website_services.setdefault(entry["service"], service) != service:
                        raise ValueError("Inconsistent website service declaration")
                    ids.add(values[:2])
                    self.instances.append((entry, (target, path)))
                    continue
                if values[:2] in ids or entry["probe"] not in PROBES:
                    raise ValueError("Invalid instance probe")
                if not isinstance(entry["name"], str) or not 0 < len(entry["name"]) <= 96:
                    raise ValueError("Invalid instance display name")
                ids.add(values[:2])
                upstream = None
                if "route" in entry:
                    scope, upstream = validate_route(entry)
                    if scope != self.selection:
                        continue
                    origin = entry["route"]["public_origin"]
                    if origin in origins:
                        raise ValueError("Duplicate instance branch origin")
                    origins.add(origin)
                else:
                    probe = entry["probe"]
                    service = self.optional_services.get(probe)
                    if probe in self.optional_services and (service is None or entry["service"] != service["id"]):
                        continue
                self.instances.append((entry, upstream))

        config = os.environ.get("CELESTIA_SERVER_REGISTRY_CONFIG")
        self.registry = Registry(private_json(config), self) if config else None
        sync = os.environ.get("CELESTIA_MESH_SYNC_CONFIG")
        if self.registry and sync:
            mesh = private_json(sync)
            for key in ("node", "environment", "deployment", "state_dir", "lease_file"):
                if mesh.get(key) != self.registry.config[key]:
                    raise ValueError(f"Mesh and registry disagree on {key}")
        if self.registry and any("gateway" in entry for entry, _ in self.instances):
            # Require the same transport as the ingress, without changing
            # probes of other services that may still permit TLS 1.2.
            self.gateway_tls = ssl.create_default_context()
            self.gateway_tls.minimum_version = ssl.TLSVersion.TLSv1_3

    def describe(self, entry, health, version=None):
        visible = {field: entry[field] for field in PUBLIC_FIELDS if field in entry}
        visible["health"] = health
        if entry["probe"] == "website":
            visible["public_origin"] = entry["public_origin"]
        elif "route" in entry:
            visible["public_origin"] = entry["route"]["public_origin"]
        if isinstance(version, str) and ID.fullmatch(version):
            visible["version"] = version
        return visible

    @property
    def current(self):
        if self.registry:
            data = self.registry.snapshot()
            now = self.registry.now()
            visible = []
            for row in data["instances"]:
                key = (row["service"], row["id"])
                entry = self.registry.entries[key][0]
                if row["state"] in {"empty", "retired"}:
                    continue
                if entry["probe"] in self.optional_services and (
                        self.optional_services[entry["probe"]] is None or not row["last_contact"]):
                    continue
                health = row["health"] if 0 <= now - row["observed"] < PROBE_MAX_AGE_SECONDS else "unknown"
                if row["state"] != "ready" or (row["due"] and row["due"] <= now):
                    health = "unhealthy"
                visible.append(self.describe(entry, health, row["version"]))
            return visible
        with self.lock:
            now = self.clock()
            snapshot = []
            for entry, _ in self.instances:
                key = (entry["service"], entry["id"])
                probe = entry["probe"]
                service = self.optional_services.get(probe)
                if probe in self.optional_services and (service is None or key not in self.seen):
                    continue
                timestamp, health, version = self.observations.get(key, (now, "unknown", None))
                if now - timestamp >= PROBE_MAX_AGE_SECONDS:
                    health, version = "unknown", None
                elif health == "healthy" and service is not None:
                    version = service["version"]
                snapshot.append(self.describe(entry, health, version))
            return snapshot

    def routing_eligibility(self):
        if self.registry:
            return self.registry.eligibility()
        with self.lock:
            now = self.clock()
            eligible = []
            for entry, upstream in self.instances:
                key = (entry["service"], entry["id"])
                timestamp, health, _ = self.observations.get(key, (now, "unknown", None))
                if "route" in entry and upstream is not None and health == "healthy" and now - timestamp < PROBE_MAX_AGE_SECONDS:
                    eligible.append({"service": entry["service"], "id": entry["id"], "host_id": entry["host_id"],
                                     "public_origin": entry["route"]["public_origin"]})
        environment, deployment = self.selection
        return {"schema_version": 1, "environment": environment, "deployment": deployment, "instances": eligible}

    def observe_instance(self, entry, upstream, *, require_workload=False):
        if self.registry and "gateway" in entry:
            return self.observe(entry["probe"], upstream, gateway=entry["gateway"], require_workload=require_workload)
        return self.observe(entry["probe"], upstream)

    def observe(self, probe, upstream, *, gateway=None, require_workload=False):
        if probe == "primary" and (upstream is None or upstream.scheme == "http"):
            self.observe_primary()
            return None
        if probe == "website":
            upstream, path = upstream
            host, port, expected = upstream.hostname, upstream.port, None
        else:
            host, port, path, expected = PROBES[probe]
            if upstream is not None:
                host, port = upstream.hostname, upstream.port
        if upstream is not None and upstream.scheme == "https":
            context = self.gateway_tls if gateway is not None else self.tls
            connection = http.client.HTTPSConnection(host, port, timeout=PROBE_TIMEOUT_SECONDS, context=context)
        else:
            connection = http.client.HTTPConnection(host, port, timeout=PROBE_TIMEOUT_SECONDS)
        try:
            headers = {"Accept": "application/json"}
            if probe == "gateway" and self.gateway_host:
                headers["Host"] = self.gateway_host
            connection.request("GET", path, headers=headers)
            result = connection.getresponse()
            if result.status != 200:
                raise ValueError("Instance probe unavailable")
            if expected is None:
                return None
            data = result.read(2049)
            if len(data) > 2048:
                raise ValueError("Instance probe unavailable")
            document = json.loads(data)
            if probe == "primary" and document.get("service") != "celestianova-daemon":
                raise ValueError("Unexpected Primary health contract")
            if probe == "storage":
                if document["schema_version"] != 1 or document["data"]["service"] != "nova-storage":
                    raise ValueError("Unexpected Storage health contract")
                document = document["data"]
            if document.get("status") != expected:
                raise ValueError("Instance is not healthy")
            if gateway is not None:
                # Match the independent Rust ingress gate before changing
                # traffic or authorizing a drain. Reject ambiguous identities.
                required = {"X-Nova-Gateway-Role": gateway["role"], "X-Nova-Shard": gateway["shard"],
                            "X-Nova-Environment": self.selection[0], "X-Nova-Deployment": self.selection[1]}
                cluster = result.headers.get_all("X-Nova-Workload-Cluster")
                if gateway["role"] == "shared":
                    required["X-Nova-Workload-Cluster"] = gateway["workload_cluster"]
                    # Keep published routes live on a DB outage, but never activate
                    # a replacement or retire its predecessor without a writable DB.
                    if require_workload:
                        required["X-Nova-Workload-Ready"] = "1"
                elif cluster is not None:
                    raise ValueError("Unexpected gateway storage identity")
                if (type(document.get("schema_version")) is not int or document["schema_version"] != 1
                        or any(result.headers.get_all(k) != [v] for k, v in required.items())):
                    raise ValueError("Gateway identity does not match the enrolled target")
            return document.get("version")
        finally:
            connection.close()

    def refresh(self, entry, upstream):
        key = (entry["service"], entry["id"])
        if self.registry:
            try:
                stamp = self.registry.observation(entry)
                if stamp is None:
                    return
            except UNAVAILABLE:
                return
        try:
            version = self.observe_instance(entry, upstream)
            health = "healthy"
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, http.client.HTTPException):
            version, health = None, "unhealthy"
        if self.registry:
            try:
                result = (key, stamp, health, version, self.registry.now())
                if self.completed is not None:
                    self.completed.put_nowait(result)
                else:
                    self.registry.commit_observations([result])
            except UNAVAILABLE:
                pass  # An expired lease or invalid snapshot can never become traffic authority.
            return
        with self.lock:
            self.observations[key] = (self.clock(), health, version)
            if health == "healthy" and entry["probe"] in self.optional_services:
                self.seen.add(key)

    def observe_queued(self, assignments, pending):
        while not self.stopping.is_set():
            try:
                entry, upstream = assignments.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.refresh(entry, upstream)
            finally:
                with self.lock:
                    pending.remove((entry["service"], entry["id"]))

    def run(self):
        if not self.instances and not self.registry:
            return
        assignments = queue.Queue(maxsize=len(self.instances))
        pending = set()
        if self.registry:
            self.completed = queue.Queue(maxsize=MAX_INSTANCES * 2)
        for _ in range(min(len(self.instances), PROBE_WORKERS)):
            worker = threading.Thread(target=self.observe_queued, args=(assignments, pending), daemon=True)
            worker.start()
        while not self.stopping.is_set():
            if self.registry:
                try:
                    self.registry.renew()
                except UNAVAILABLE:
                    self.stopping.wait(1)
                    continue
            with self.lock:
                for entry, upstream in self.instances:
                    key = (entry["service"], entry["id"])
                    # A target occupies at most one queue slot or worker until its probe completes.
                    if key not in pending:
                        pending.add(key)
                        assignments.put_nowait((entry, upstream))
            if self.registry:
                # Coalesce observations into one durable write per burst, without
                # waiting for all remote endpoints or another 5 s probe cycle.
                end = time.monotonic() + PROBE_INTERVAL_SECONDS
                while not self.stopping.is_set() and time.monotonic() < end:
                    self.stopping.wait(0.1)
                    results = [self.completed.get_nowait() for _ in range(self.completed.qsize())]
                    if results:
                        try:
                            self.registry.commit_observations(results)
                        except UNAVAILABLE:
                            pass
            else:
                self.stopping.wait(PROBE_INTERVAL_SECONDS)
