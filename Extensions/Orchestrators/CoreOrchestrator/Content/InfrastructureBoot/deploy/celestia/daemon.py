import datetime as dt
import http.client
import http.server
import json
import os
import pathlib
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading

from topology import Topology
from server_registry import BoundedHTTPServer, serve_registry, UNAVAILABLE
from mesh_control import serve_control


NATIVE_PORT = 9080
BRIDGE_PORT = 19080
STATUS_LIMIT = 512 * 1024
CATALOG_LIMIT = 64 * 1024
MAX_AGE_SECONDS = 30
NATIVE_BINARY = "/opt/celestianova/bin/CelestiaNova"
STATUS_FILE = "/var/lib/celestianova/status/service-status.json"


def read_native_json(path, limit=STATUS_LIMIT):
    connection = http.client.HTTPConnection("127.0.0.1", NATIVE_PORT, timeout=1.5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("native status request failed")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("native status exceeded its response limit")
        return json.loads(data)
    finally:
        connection.close()


def observe_native():
    health = read_native_json("/api/v1/health")
    if health != {"status": "ok", "service": "celestianova-daemon"}:
        raise ValueError("unexpected native health response")

    snapshot = read_native_json("/api/v1/status")
    observed_at = dt.datetime.fromisoformat(snapshot["generatedAtUtc"].replace("Z", "+00:00"))
    age = (dt.datetime.now(dt.timezone.utc) - observed_at).total_seconds()
    if not -5 <= age <= MAX_AGE_SECONDS:
        raise ValueError("native status is stale")

    extensions = snapshot["extensions"]
    if isinstance(extensions, dict):
        extensions = extensions["extensions"]
    required = {"novaapiservice"}
    if os.environ.get("CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED") == "1":
        required.add("novaauthenticationproviderservice")
    if os.environ.get("CELESTIA_MESH_SYNC_CONFIG"):
        required.add("meshcore")
    loaded = {extension["id"] for extension in extensions if extension["loaded"] is True}
    if not required <= loaded:
        raise ValueError("required native extension is not loaded")

    return observed_at.astimezone(dt.timezone.utc).isoformat()


class StatusHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.respond(body=True)

    def do_HEAD(self):
        self.respond(body=False)

    def respond(self, body):
        if self.path == "/catalog":
            self.respond_catalog(body)
            return
        if self.path == "/routing/eligibility":
            try:
                if self.server.worker.poll() is None and self.send_json(
                    200, self.server.topology.routing_eligibility(), body, CATALOG_LIMIT
                ):
                    return
            except UNAVAILABLE:
                pass
            self.send_json(503, {"error": "routing_eligibility_unavailable"}, body)
            return
        if self.path != "/status":
            self.send_error(404)
            return

        status = {"service": "celestianova-daemon", "role": "bootstrap-primary", "status": "unavailable"}
        code = 503
        try:
            if self.server.worker.poll() is None:
                topology = self.server.topology
                if isinstance(topology, Topology) and topology.registry:
                    status["role"] = "unavailable"
                    snapshot = topology.registry.snapshot()
                    status["role"] = "primary" if snapshot["primary"] == topology.registry.node else "replica"
                if os.environ.get("CELESTIA_OWNER_DASHBOARD") and not self.server.control.worker.is_alive():
                    raise ValueError("Owner control thread unavailable")
                status["observed_at"] = observe_native()
                status["status"] = "ready"
                code = 200
        except (OSError, ValueError, TypeError, KeyError, AttributeError, http.client.HTTPException):
            pass

        self.send_json(code, status, body)

    def respond_catalog(self, body):
        try:
            if self.server.worker.poll() is None:
                catalog = read_native_json("/catalog", CATALOG_LIMIT)
                if (set(catalog) == {"schema_version", "data"}
                    and type(catalog.get("schema_version")) is int and catalog["schema_version"] == 1
                    and isinstance(catalog["data"].get("services"), list)):
                    environment, deployment = self.server.selection
                    services = catalog["data"]["services"]
                    project_services(services, environment, deployment, self.server.auth_prefix)
                    instances = self.server.topology.current
                    project_runtime_health(services, instances, *self.server.topology.optional_services.values(),
                                           *self.server.topology.website_services.values())
                    catalog["data"]["instances"] = instances
                    if self.send_json(200, catalog, body, CATALOG_LIMIT):
                        return
        except (OSError, ValueError, TypeError, KeyError, AttributeError, http.client.HTTPException):
            pass
        self.send_json(503, {"error": "catalog_unavailable"}, body)

    def send_json(self, code, document, body, limit=STATUS_LIMIT):
        payload = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
        if len(payload) > limit:
            return False
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if body:
            self.wfile.write(payload)
        return True

    def log_message(self, *args):
        pass


def project_services(services, environment, deployment, auth_prefix):
    by_id = {service["id"]: service for service in services}

    def publish_runtime(source_id, runtime_id, name, operations, dependencies):
        if source_id not in by_id or runtime_id in by_id:
            return
        source = by_id[source_id]
        endpoints = [endpoint for endpoint in source["endpoints"] if endpoint["operation"] in operations]
        if not endpoints:
            return
        source["endpoints"] = [endpoint for endpoint in source["endpoints"] if endpoint["operation"] not in operations]
        runtime = {"id": runtime_id, "name": name, "health": source["health"], "layer": source["layer"],
                   "endpoints": endpoints, "dependencies": dependencies}
        services.append(runtime)
        by_id[runtime_id] = runtime

    publish_runtime("novaapiservice", "celestia-primary", "Celestia Primary", {"celestia.primary.status"}, ["novaapiservice"])
    publish_runtime("novaauthenticationproviderservice", "auth-api", "Auth API",
                    {"auth.discovery.list", "auth.discovery.detail"}, ["novagatewayservice"])
    if "novaauthenticationproviderservice" in by_id:
        by_id["novaauthenticationproviderservice"]["dependencies"] = ["celestia-primary"]
    if auth_prefix and "auth-api" in by_id:
        for endpoint in by_id["auth-api"]["endpoints"]:
            path = endpoint["path"]
            if path.startswith("/api/v1/discovery/endpoints"):
                endpoint["path"] = "/api/" + auth_prefix + path[4:]
    for service in services:
        service.update(environment=environment, deployment=deployment)


def project_runtime_health(services, instances, *optional_services):
    auth = next((service for service in services if service["id"] == "auth-api"), None)
    for service in (auth, *optional_services):
        if service is None:
            continue
        health = {instance["health"] for instance in instances if instance["service"] == service["id"]}
        if health:
            value = next(iter(health)) if len(health) == 1 else "degraded"
            if service is not auth:
                existing = next((entry for entry in services if entry["id"] == service["id"]), None)
                if existing is None:
                    services.append(dict(service, health=value))
                else:
                    existing.update(service, health=value)
            else:
                service["health"] = value


class StatusServer(BoundedHTTPServer):
    timeout = 0.3
    client_timeout = 2


def bridge_tls_context():
    certificate = os.environ.get("CELESTIA_PRIMARY_TLS_CERT_FILE")
    key = os.environ.get("CELESTIA_PRIMARY_TLS_KEY_FILE")
    if not certificate and not key:
        return None
    if not certificate or not key:
        raise ValueError("Primary bridge TLS requires a certificate chain and a private key.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    return context


def healthcheck():
    connection = http.client.HTTPConnection("127.0.0.1", BRIDGE_PORT, timeout=4)
    try:
        hostname = os.environ.get("CELESTIA_PRIMARY_TLS_HEALTH_HOST")
        if hostname:
            context = ssl.create_default_context()
            with socket.create_connection(("127.0.0.1", BRIDGE_PORT), timeout=4) as transport:
                connection.sock = context.wrap_socket(transport, server_hostname=hostname)
                connection.request("HEAD", "/status", headers={"Host": hostname})
                return 0 if connection.getresponse().status == 200 else 1
        connection.request("HEAD", "/status")
        return 0 if connection.getresponse().status == 200 else 1
    except (OSError, http.client.HTTPException):
        return 1
    finally:
        connection.close()


def native_command():
    command = [
        NATIVE_BINARY, "--service-mode", "--status-file", STATUS_FILE,
        "--status-interval-seconds", "15", "--load-extension", "novaapiservice",
    ]
    if os.environ.get("CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED") == "1":
        command.extend(["--load-extension", "novaauthenticationproviderservice"])
    if os.environ.get("CELESTIA_MESH_SYNC_CONFIG"):
        command.extend(["--load-extension", "meshcore"])
    return command


def run_daemon():
    from owner_dashboard import enabled
    with enabled():
        return _run_daemon()


def _run_daemon():
    pathlib.Path(STATUS_FILE).parent.mkdir(parents=True, exist_ok=True)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    environment = os.environ.get("CELESTIA_CATALOG_ENVIRONMENT", "production")
    deployment = os.environ.get("CELESTIA_CATALOG_DEPLOYMENT", "release")
    auth_prefix = os.environ.get("CELESTIA_AUTH_PUBLIC_ROUTE_PREFIX", "")
    if environment not in ("production", "staging", "development") or deployment not in ("release", "beta", "alpha", "testing"):
        raise ValueError("Invalid configured catalog deployment")
    if auth_prefix and not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", auth_prefix):
        raise ValueError("Invalid configured Auth route prefix")
    topology = Topology(observe_native, environment, deployment)

    # The independent voter uses the host VPN. Keep the unprivileged bridge local there.
    bridge = "127.0.0.1" if os.environ.get("CELESTIA_PRIMARY_BRIDGE_LOCAL_ONLY") == "1" else "0.0.0.0"
    with serve_registry(topology.registry), serve_control(topology.registry) as control, StatusServer(
            (bridge, BRIDGE_PORT), StatusHandler, bridge_tls_context()) as server:
        worker = subprocess.Popen(native_command())
        server.control = control
        server.worker = worker
        server.topology = topology
        server.selection = (environment, deployment)
        server.auth_prefix = auth_prefix
        observer = threading.Thread(target=topology.run, daemon=True)
        observer.start()
        try:
            while not stopping.is_set() and worker.poll() is None:
                server.handle_request()
        finally:
            topology.stopping.set()
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()

    return 0 if stopping.is_set() else worker.returncode or 1


if __name__ == "__main__":
    sys.exit(healthcheck() if sys.argv[1:] == ["--healthcheck"] else run_daemon())
