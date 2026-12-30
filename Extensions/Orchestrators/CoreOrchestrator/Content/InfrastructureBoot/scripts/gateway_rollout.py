"""Deploy one NovaGateway ingress and publish its approved public names."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
from shutil import which
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request


ASSETS = Path(__file__).resolve().parents[1]
ZONE_ID = re.compile(r"[0-9a-f]{32}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SCOPES = {"production": "yukichans-empire", "staging": "akiras-harbor"}
DEPLOYMENTS = {"release": "hikarukuns-path", "beta": "satoshis-venture", "alpha": "akitos-genesis",
               "testing": "satorus-laboratory"}
ROUTED_SERVICES = {"auth-api", "novacdnservice", "celestia-primary", "novagatewayservice"}
RECORD_TYPES = {"A", "AAAA", "CNAME", "NS"}
MAX_JSON = 512 * 1024
MAX_HOSTS = 100  # The ACME certificate includes one SAN per public hostname.
LOCAL_DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")


# Fixed assets only. An operator manifest cannot inject a Compose file.
OVERLAYS = {
    "valve": "deploy/gateway-direct-valve.compose.yaml",
    "mesh-control": "deploy/gateway-mesh-control.compose.yaml",
    "mesh": "deploy/gateway-mesh.compose.yaml",
    "policy": "deploy/gateway-policy.compose.yaml",
}
MOUNTS = {
    "valve": "/run/valve",
    "mesh-control": "/run/control",
    "policy": "/run/gateway-policy",
    "private-ca": "/run/tls/trust-bundle.pem",
}
MATERIAL = {"valve": ("cluster.json",), "mesh-control": ("ca.pem", "client.pem", "client-key.pem")}
FEATURES = {
    "NOVA_VALVE_CLUSTER_FILE": "valve",
    "GATEWAY_MESH_CONTROL_URL": "mesh-control",
    "NOVA_GATEWAY_POLICY_FILE": "policy",
    "GATEWAY_VPN_PORTALS": "VPN portals",
    "GATEWAY_ROUTING_READERS": "routing readers",
    "GATEWAY_WORKLOAD_PG_CONFIG": "shared workload",
    "GATEWAY_PROVIDER_HOSTS_FILE": "local provider stack",
    "GATEWAY_INSTANCE_DEV_HTTP_PORT": "development stack",
}
FLAGS = {
    "GATEWAY_ROUTING_REQUIRE_REVISION=1": "mesh",
    "GATEWAY_PRIVATE_POOL_WORKER=1": "private pool worker",
    "GATEWAY_ROLE=shared": "shared workload",
}
UNSUPPORTED = {"private pool worker", "shared workload", "local provider stack", "development stack"}


class RolloutError(ValueError):
    pass


def read_json(data, maximum=MAX_JSON):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise RolloutError("A JSON document contains a duplicate field.")
            result[key] = value
        return result

    raw = data.read(maximum + 1)
    if len(raw) > maximum:
        raise RolloutError("A JSON document exceeds the size limit.")
    return json.loads(raw, object_pairs_hook=unique)


def document(path, maximum=MAX_JSON):
    with path.open("rb") as stream:
        return read_json(stream, maximum)


def dns_name(value):
    if (not isinstance(value, str) or len(value) > 253 or "." not in value
            or not all(LABEL.fullmatch(part) for part in value.split("."))):
        raise RolloutError("DNS names must be lowercase, fully qualified and omit the final dot.")
    return value


def in_zone(name, zone):
    return name == zone or name.endswith("." + zone)


@dataclass(frozen=True)
class Rollout:
    workspace: Path
    settings: Path
    inventory: Path
    credentials: Path
    certificate_directory: Path
    ca_bundle: Path | None
    project: str
    mode: str
    environment: str
    deployment: str
    primary_origin: str
    zone: str
    zone_id: str
    ingress: str
    public_ip: str
    bind_ip: str
    email: str
    hosts: tuple
    shared_services: frozenset
    candidates: frozenset
    overlays: tuple = ()

    @property
    def gateway_role(self):
        return "gateway-runtime" if self.mode == "direct" else "gateway-host-proxy"

    @property
    def certificate_name(self):
        return self.project + "-gateway"

    @property
    def owner(self):
        return "Celestia Gateway " + self.project

    def dns_records(self):
        address_type = "AAAA" if ipaddress.ip_address(self.public_ip).version == 6 else "A"
        return [{"name": name, "type": address_type if name == self.ingress else "CNAME",
                 "content": self.public_ip if name == self.ingress else self.ingress,
                 "proxied": False, "ttl": 300}
                for name, _ in self.hosts]


def load_rollout(path):
    config = document(path, 32 * 1024)
    if type(config["schema_version"]) is not int or config["schema_version"] != 1:
        raise RolloutError("Unsupported rollout manifest version.")
    resolve = lambda item: (path.parent / config[item]).resolve()
    scope = (config["environment"], config["deployment"])
    if scope[0] not in SCOPES or scope[1] not in DEPLOYMENTS:
        raise RolloutError("The public rollout requires a Production or Staging deployment.")
    zone = dns_name(config["zone"])
    zone_id = config["zone_id"]
    ingress = dns_name(config["ingress_hostname"])
    project = config["compose_project"]
    if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", project) or not ZONE_ID.fullmatch(zone_id)
            or not in_zone(ingress, zone) or config["mode"] not in {"direct", "host-proxy"}):
        raise RolloutError("Invalid Compose project, gateway mode or Cloudflare zone.")
    public_ip = ipaddress.ip_address(config["public_ip"])
    bind_ip = ipaddress.ip_address(config.get("bind_ip", str(public_ip)))
    if (public_ip.is_unspecified or public_ip.is_multicast or bind_ip.version != public_ip.version
            or bind_ip.is_unspecified or bind_ip.is_multicast):
        raise RolloutError("Supply an ingress address and a matching local address family.")
    primary = urlsplit(config["primary_catalog_url"])
    if (primary.scheme != "https" or not primary.hostname or primary.username is not None
            or primary.port == 0 or primary.path != "/catalog" or primary.query or primary.fragment):
        raise RolloutError("Use a verified private HTTPS Primary URL ending in /catalog.")
    email = config["acme_email"]
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise RolloutError("Supply an ACME account email address.")

    requested = config.get("gateway_overlays", [])
    if (not isinstance(requested, list) or any(type(name) is not str or name not in OVERLAYS for name in requested)
            or len(set(requested)) != len(requested)):
        raise RolloutError("Use distinct gateway_overlays from valve, mesh-control, mesh and policy.")
    if "valve" in requested and config["mode"] != "direct":
        raise RolloutError("The Valve overlay requires direct ingress with the original client address.")
    inventory = resolve("inventory")
    roster = document(inventory, 64 * 1024)
    if roster["schema_version"] != 1:
        raise RolloutError("Unsupported gateway inventory version.")
    routes = {}
    candidates = set()
    for row in roster.get("shared_routes", []):
        if (row["environment"], row["deployment"]) == scope:
            name = dns_name(row["hostname"])
            if name in routes or row["service"] not in ROUTED_SERVICES:
                raise RolloutError("Invalid or repeated shared hostname in the selected inventory.")
            routes[name] = (200, row["service"])
    for row in roster["instances"]:
        route = row.get("route")
        if route and (route["environment"], route["deployment"]) == scope:
            origin = route["public_origin"]
            name = dns_name(origin.removeprefix("https://"))
            branch = f'{row["service"]}.{SCOPES[scope[0]]}.{row["host_id"]}.{DEPLOYMENTS[scope[1]]}.epicnova.net'
            if (origin != "https://" + name or name != branch or not LABEL.fullmatch(row["host_id"])
                    or row["host_id"].startswith("cmd-") or not LABEL.fullmatch(row["id"])
                    or name in routes or row["service"] not in ROUTED_SERVICES):
                raise RolloutError("Invalid or repeated exact branch hostname in the selected inventory.")
            routes[name] = (401, None)
            candidates.add((row["service"], row["id"], origin))

    names = config["public_hosts"]
    if not isinstance(names, list) or not 1 <= len(names) < MAX_HOSTS or ingress in routes:
        raise RolloutError("Select public aliases and a distinct Gateway ingress hostname.")
    names = [dns_name(name) for name in names]
    if len(names) != len(set(names)) or any(name not in routes or not in_zone(name, zone) or name == zone for name in names):
        raise RolloutError("Every public alias must be a distinct, registered name below the Cloudflare zone.")
    services = frozenset(routes[name][1] for name in names if routes[name][1] is not None)
    if not services:
        raise RolloutError("Select at least one registered shared service hostname.")
    return Rollout(
        resolve("workspace"), resolve("compose_env"), inventory, resolve("cloudflare_credentials"),
        resolve("certificate_directory"), resolve("ca_bundle") if config.get("ca_bundle") else None,
        project, config["mode"], *scope, f"https://{primary.netloc}", zone, zone_id, ingress,
        str(public_ip), str(bind_ip), email,
        ((ingress, 200), *((name, routes[name][0]) for name in sorted(names))),
        services, frozenset(candidates), tuple(name for name in OVERLAYS if name in requested),
    )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def https_opener(ca_bundle=None):
    context = ssl.create_default_context(cafile=str(ca_bundle) if ca_bundle else None)
    return build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))


def read_cloudflare_token(path):
    with path.open("r", encoding="ascii") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
            raise RolloutError("Cloudflare credentials require a private regular file (0600).")
        match = re.fullmatch(r"\s*dns_cloudflare_api_token\s*=\s*([A-Za-z0-9_-]{20,128})\s*", stream.read(513))
    if not match:
        raise RolloutError("The Certbot credentials file must contain one scoped Cloudflare API token.")
    return match.group(1)


def request_json(opener, url, headers=None, body=None):
    packet = None if body is None else json.dumps(body).encode()
    request = Request(url, packet, {"Accept": "application/json", "Content-Type": "application/json", **(headers or {})})
    with opener.open(request, timeout=8) as response:
        return read_json(response)


class Cloudflare:
    def __init__(self, rollout):
        self.zone = "https://api.cloudflare.com/client/v4/zones/" + rollout.zone_id
        self.opener = https_opener()
        self.authorization = {"Authorization": "Bearer " + read_cloudflare_token(rollout.credentials)}

    def request(self, path, body=None):
        try:
            response = request_json(self.opener, self.zone + path, self.authorization, body)
        except (OSError, URLError, ValueError) as error:
            raise RolloutError("Cloudflare request failed. Recheck the DNS records before retrying.") from error
        if response.get("success") is not True:
            raise RolloutError("Cloudflare rejected the DNS operation.")
        return response

    def nameservers(self, name):
        info = self.request("")["result"]
        nameservers = info.get("name_servers", [])
        if (info.get("name") != name or info.get("status") != "active" or not isinstance(nameservers, list)
                or not 1 <= len(nameservers) <= 8):
            raise RolloutError("The Cloudflare zone ID does not identify the active rollout zone.")
        return [dns_name(server) for server in nameservers]

    def snapshot(self, names):
        snapshot = {}
        for name in names:
            query = urlencode({"name.exact": name, "per_page": 100})
            result = self.request("/dns_records?" + query)
            if (not isinstance(result["result"], list) or len(result["result"]) >= 100
                    or result.get("result_info", {}).get("total_pages", 1) > 1):
                raise RolloutError(f"Cloudflare returned too many records for {name}.")
            records = {}
            for row in result["result"]:
                if row["name"] != name or not ZONE_ID.fullmatch(row["id"]):
                    raise RolloutError("Unexpected Cloudflare record identity.")
                if row["type"] in RECORD_TYPES:
                    records[row["id"]] = {key: row.get(key) for key in
                                          ("type", "content", "proxied", "ttl", "comment", "modified_on")}
            snapshot[name] = records
        return snapshot

    def publish(self, operations):
        if any(operations.values()):
            self.request("/dns_records/batch", operations)


def dns_changes(desired, current, owner):
    changes = {"posts": [], "patches": []}
    for wanted in desired:
        name = wanted["name"]
        records = current[name]
        if not records:
            changes["posts"].append({**wanted, "comment": owner})
            continue
        if len(records) != 1:
            raise RolloutError(f"Unexpected address, alias or delegation records for {name}.")
        (identifier, existing), = records.items()
        if existing["type"] != wanted["type"]:
            raise RolloutError(f"An existing record has a different type at {name}.")
        if existing["content"] == wanted["content"] and existing["proxied"] is False:
            continue
        if existing["comment"] != owner:
            raise RolloutError(f"An existing DNS record for {name} belongs to another deployment.")
        changes["patches"].append({"id": identifier, "content": wanted["content"],
                                   "proxied": False, "ttl": wanted["ttl"]})
    return changes


def verify_primary(rollout):
    try:
        snapshot = request_json(https_opener(rollout.ca_bundle), rollout.primary_origin + "/routing/eligibility")
        if (snapshot["schema_version"] != 1 or snapshot["environment"] != rollout.environment
                or snapshot["deployment"] != rollout.deployment or len(snapshot["instances"]) > 128):
            raise RolloutError("Primary reports a different deployment scope.")
        identities = {(row["service"], row["id"], row["public_origin"]) for row in snapshot["instances"]}
    except (OSError, URLError, KeyError, TypeError, ValueError) as error:
        raise RolloutError("The private Primary eligibility endpoint is unavailable or has a different scope.") from error
    healthy = {row[0] for row in identities & rollout.candidates}
    if not rollout.shared_services <= healthy:
        raise RolloutError("Primary must report an eligible registered replica for each public shared service.")


def run(command, purpose, *, timeout, **options):
    try:
        result = subprocess.run(command, timeout=timeout, capture_output=True, text=True, **options)
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise RolloutError(f"{purpose} could not run or timed out.") from error
    if result.returncode:
        raise RolloutError(f"{purpose} failed with exit code {result.returncode}. Inspect its local logs.")
    return result.stdout


def docker_environment():
    excluded = {"DOCKER_CONTEXT", "DOCKER_HOST", "BUILDKIT_HOST", "BUILDX_BUILDER"}
    return {key: value for key, value in os.environ.items() if key not in excluded}


def verify_compose_owner(rollout):
    owners = run([*LOCAL_DOCKER, "ps", "-a", "--filter", f"label=com.docker.compose.project={rollout.project}",
                  "--format", '{{.Label "com.docker.compose.project.working_dir"}}'],
                 "Gateway Compose workspace verification", timeout=10, env=docker_environment())
    if any(owner != str(rollout.workspace) for owner in owners.splitlines()):
        raise RolloutError("The existing Gateway Compose project belongs to a different operator workspace.")


def rendered_features(rollout, runtime):
    env = runtime.get("environment", {})
    mounted = {item["target"]: item.get("source") for item in runtime.get("volumes", [])
               if item.get("type") == "bind" and item.get("read_only") is True}
    active = {feature for key, feature in FEATURES.items() if env.get(key)}
    for flag, feature in FLAGS.items():
        name, value = flag.split("=")
        if env.get(name) == value:
            active.add(feature)
    if rollout.ca_bundle:
        active.add("private-ca")
    if (active & UNSUPPORTED or not set(rollout.overlays) <= active
            or any(target not in mounted for name, target in MOUNTS.items() if name in active)):
        raise RolloutError("Gateway Compose configuration lacks a required read-only mount or conflicts with public mode.")
    for name in MATERIAL.keys() & active:
        path = Path(mounted[MOUNTS[name]] or "")
        if not path.is_absolute() or path.resolve() != path or not path.is_dir() or path.stat().st_mode & 0o077:
            raise RolloutError(f"Provide a private, non-symlink directory for {name}.")
        for filename in MATERIAL[name]:
            info = (path / filename).lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_mode & 0o077 or not 1 <= info.st_size <= 65536):
                raise RolloutError(f"Invalid protected file {filename} for {name}.")
    if "mesh-control" in active:
        endpoint = urlsplit(env["GATEWAY_MESH_CONTROL_URL"])
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                or endpoint.port == 0 or endpoint.path != "/gateway/v1/mesh/control"
                or endpoint.geturl() != env["GATEWAY_MESH_CONTROL_URL"] or endpoint.query or endpoint.fragment):
            raise RolloutError("Mesh control requires the private HTTPS /gateway/v1/mesh/control endpoint.")
    return active


# Ask Docker for marker names, fixed flags and mount destinations only.
# No runtime credentials or process environment values enter the output.
INSPECT = (
    '{{range .Config.Env}}{{$name := index (split . "=") 0}}'
    '{{if and (ne . (print $name "=")) (eq $name ' +
    ' '.join(json.dumps(key) for key in FEATURES) +
    ')}}{{println $name}}{{else if eq . ' +
    ' '.join(json.dumps(key) for key in FLAGS) +
    '}}{{println .}}{{end}}{{end}}{{range .Mounts}}{{println .Destination}}{{end}}'
)


def verify_runtime_features(rollout, selected, *, installed=False):
    ids = run([*LOCAL_DOCKER, "ps", "-a", "--filter", f"label=com.docker.compose.project={rollout.project}",
               "--filter", "label=com.docker.compose.service=gateway-runtime", "--format", "{{.ID}}"],
              "Gateway runtime lookup", timeout=10, env=docker_environment()).splitlines()
    if installed and not ids:
        raise RolloutError("Gateway runtime missing after rollout.")
    for uid in ids:
        if not re.fullmatch(r"[a-f0-9]{12,64}", uid):
            raise RolloutError("Invalid Gateway runtime identity.")
        markers = run([*LOCAL_DOCKER, "inspect", "--type", "container", "--format", INSPECT, uid],
                      "Gateway protection inspection", timeout=10, env=docker_environment()).splitlines()
        active = {FEATURES[key] for key in markers if key in FEATURES}
        active.update(FLAGS[key] for key in markers if key in FLAGS)
        active.update(feature for feature, location in MOUNTS.items() if location in markers)
        if active - selected:
            raise RolloutError("Refusing to remove Gateway protections: " + ", ".join(sorted(active - selected)))
        if installed and selected - active:
            raise RolloutError("Installed Gateway is missing protections: " + ", ".join(sorted(selected - active)))


def compose(rollout, action, certificate_hash="pending"):
    paths = ["compose.yaml", "deploy/gateway-runtime.compose.yaml", "deploy/gateway-production.compose.yaml",
             "deploy/gateway-direct.compose.yaml" if rollout.mode == "direct" else "deploy/gateway-host-proxy.compose.yaml"]
    paths.extend(OVERLAYS[name] for name in rollout.overlays)
    if rollout.ca_bundle:
        paths.append("deploy/gateway-private-ca.compose.yaml")
    command = [*LOCAL_DOCKER, "compose", "--env-file", str(rollout.settings),
               "--project-directory", str(rollout.workspace), "-p", rollout.project]
    for path in paths:
        command.extend(("-f", str(ASSETS / path)))
    environment = {**docker_environment(),
                   "CELESTIA_INFRASTRUCTURE_ASSETS": str(ASSETS),
                   "CELESTIA_INSTANCE_INVENTORY_FILE": str(rollout.inventory),
                   "CELESTIA_GATEWAY_INGRESS_ADDRESS": rollout.bind_ip,
                   "CELESTIA_GATEWAY_TLS_HEALTH_HOST": rollout.ingress,
                   "CELESTIA_GATEWAY_TLS_CERT_FILE": str(rollout.certificate_directory / "gateway-chain.pem"),
                   "CELESTIA_GATEWAY_TLS_KEY_FILE": str(rollout.certificate_directory / "gateway-key.pem"),
                   "CELESTIA_HOST_PROXY_CERT_DIRECTORY": str(rollout.certificate_directory),
                   "GATEWAY_CATALOG_ENVIRONMENT": rollout.environment, "GATEWAY_CATALOG_DEPLOYMENT": rollout.deployment,
                   "GATEWAY_PRIMARY_CATALOG_URL": rollout.primary_origin + "/catalog"}
    if rollout.ca_bundle:
        environment["CELESTIA_GATEWAY_CA_BUNDLE"] = str(rollout.ca_bundle)
    override = {"services": {rollout.gateway_role: {
        "labels": {"org.epicnova.gateway.certificate-sha256": certificate_hash}}}}
    return run([*command, "-f", "-", *action], "Gateway Compose", timeout=600,
               input=json.dumps(override), env=environment)


def certificate_material(rollout, group):
    state = rollout.workspace / ".gateway-acme"
    state.mkdir(mode=0o700, exist_ok=True)
    if state.stat().st_mode & 0o077:
        raise RolloutError("The Gateway ACME state directory must be private.")
    config = state / "config"
    command = [
        "certbot", "certonly", "--non-interactive", "--agree-tos", "--keep-until-expiring",
        "--server", "https://acme-v02.api.letsencrypt.org/directory",
        "--config-dir", str(config), "--work-dir", str(state / "work"), "--logs-dir", str(state / "log"),
        "--email", rollout.email, "--cert-name", rollout.certificate_name, "--dns-cloudflare",
        "--dns-cloudflare-credentials", str(rollout.credentials), "--dns-cloudflare-propagation-seconds", "60",
    ]
    for name, _ in rollout.hosts:
        command.extend(("--domain", name))
    run(command, "Certbot DNS-01 issuance or renewal", timeout=900)
    lineage = config / "live" / rollout.certificate_name
    chain, key = (lineage / "fullchain.pem").read_bytes(), (lineage / "privkey.pem").read_bytes()
    rollout.certificate_directory.mkdir(mode=0o750, exist_ok=True)
    for filename, content in (("gateway-chain.pem", chain), ("gateway-key.pem", key)):
        target = rollout.certificate_directory / filename
        if target.is_file() and not target.is_symlink():
            metadata = target.stat()
            if metadata.st_gid == group and stat.S_IMODE(metadata.st_mode) == 0o640 and target.read_bytes() == content:
                continue
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".gateway-pem-", delete=False) as temporary:
            temp = Path(temporary.name)
            try:
                temporary.write(content)
                temporary.flush()
                os.fchown(temporary.fileno(), -1, group)
                os.fchmod(temporary.fileno(), 0o640)
                os.fsync(temporary.fileno())
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
    return hashlib.sha256(chain).hexdigest()


def verify_ingress(rollout):
    address = f"[{rollout.bind_ip}]" if ":" in rollout.bind_ip else rollout.bind_ip
    for hostname, expected in rollout.hosts:
        path = "/gateway/v1/status" if hostname == rollout.ingress else "/"
        result = run(["curl", "--disable", "--silent", "--show-error", "--max-time", "8", "--noproxy", "*",
                      "--resolve", f"{hostname}:443:{address}", "--output", os.devnull,
                      "--write-out", "%{http_code}", f"https://{hostname}{path}"],
                     f"HTTPS probe for {hostname}", timeout=10)
        if result != str(expected):
            raise RolloutError(f"HTTPS probe for {hostname} returned {result}, expected {expected}.")


def authoritative_answer(server, record, address_record):
    name = record["name"]
    record_type = address_record["type"]
    result = subprocess.run(
        ["dig", "+norecurse", "+time=2", "+tries=1", "+noall", "+comments", "+answer",
         "@" + server, name, record_type], capture_output=True, text=True, timeout=5,
    )
    if result.returncode or not re.search(r"flags:[^;]*\baa\b", result.stdout):
        return False
    for line in result.stdout.splitlines():
        columns = line.split()
        if len(columns) != 5 or columns[0].rstrip(".").lower() != name or columns[2] != "IN":
            continue
        if columns[3] == "CNAME" and record["type"] == "CNAME" and columns[4].rstrip(".").lower() == record["content"]:
            return True
        if columns[3] == record_type and ipaddress.ip_address(columns[4]) == ipaddress.ip_address(address_record["content"]):
            return True
    return False


def verify_public_dns(nameservers, desired):
    pending = [(server, record) for server in nameservers for record in desired]
    deadline = time.monotonic() + 90

    def observed(pair):
        try:
            return authoritative_answer(*pair, desired[0])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        while pending and time.monotonic() < deadline:
            pending = [pair for pair, ready in zip(pending, pool.map(observed, pending)) if not ready]
            if pending:
                time.sleep(2)
    if pending:
        raise RolloutError("Cloudflare accepted the changes, but some authoritative DNS answers could not be confirmed.")


def apply(rollout):
    if not ipaddress.ip_address(rollout.public_ip).is_global:
        raise RolloutError("Apply requires a public ingress address, including when a local NAT bind address is used.")
    if any(not which(program) for program in ("docker", "certbot", "curl", "dig")):
        raise RolloutError("Install Docker Compose, Certbot with its Cloudflare plugin, curl and dig on the Gateway host.")
    # The project and ACME lineage share the host-local workspace lock.
    import fcntl
    with (rollout.workspace / (".gateway-rollout-" + rollout.project + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RolloutError("A rollout for this project is already running.") from error
        verify_compose_owner(rollout)
        rendered = json.loads(compose(rollout, ["config", "--format", "json"]))
        runtime = rendered["services"]["gateway-runtime"]
        selected = rendered_features(rollout, runtime)
        verify_runtime_features(rollout, selected)
        identity = runtime["user"].split(":")
        if len(identity) != 2 or not all(part.isascii() and part.isdecimal() for part in identity):
            raise RolloutError("The Gateway Compose user must use a numeric UID and GID.")
        verify_primary(rollout)
        provider = Cloudflare(rollout)
        nameservers = provider.nameservers(rollout.zone)
        desired = rollout.dns_records()
        names = [row["name"] for row in desired]
        before = provider.snapshot(names)
        changes = dns_changes(desired, before, rollout.owner)
        fingerprint = certificate_material(rollout, int(identity[1]))
        services = ["gateway-runtime"] if rollout.mode == "direct" else ["gateway-runtime", "gateway-host-proxy"]
        verify_compose_owner(rollout)
        verify_runtime_features(rollout, selected)
        compose(rollout, ["up", "-d", "--build", "--wait", "--wait-timeout", "180", *services], fingerprint)
        verify_runtime_features(rollout, selected, installed=True)
        verify_ingress(rollout)
        if provider.snapshot(names) != before:
            raise RolloutError("The Cloudflare records changed during preparation. Review DNS and rerun the rollout.")
        provider.publish(changes)
        if any(dns_changes(desired, provider.snapshot(names), rollout.owner).values()):
            raise RolloutError("Cloudflare did not confirm all intended DNS records.")
        verify_public_dns(nameservers, desired)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "apply"))
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        rollout = load_rollout(args.manifest.resolve())
        if args.action == "plan":
            print(json.dumps({"ingress": rollout.gateway_role, "environment": rollout.environment,
                              "deployment": rollout.deployment, "zone": rollout.zone,
                              "gateway_overlays": rollout.overlays,
                              "certificate_names": [hostname for hostname, _ in rollout.hosts],
                              "dns_records": rollout.dns_records()}, indent=2))
        else:
            if sys.platform != "linux":
                raise RolloutError("Run apply on the Linux host that owns the Gateway ingress.")
            apply(rollout)
            print("Gateway HTTPS checks passed and Cloudflare's authoritative DNS returned the intended records.")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Gateway rollout: {error}\n")


if __name__ == "__main__":
    main()
