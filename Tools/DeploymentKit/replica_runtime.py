"""Private, operator-configured replica execution for the Celestia mesh."""

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import http.client
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from urllib.parse import quote, urlencode, urlsplit


CONTROL_LIMIT = 256 * 1024
ARCHIVE_LIMIT = 512 * 1024 * 1024
PROXY_LIMIT = 16 * 1024 * 1024
ID = re.compile(r"[a-z][a-z0-9-]{0,62}")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,149}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?")
DIGEST = re.compile(r"[a-f0-9]{64}")
IMAGE = re.compile(r"sha256:[a-f0-9]{64}")
TAG = re.compile(r"[a-z0-9][a-z0-9./_-]{0,190}:[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
HOP_HEADERS = {"connection", "proxy-connection", "keep-alive", "proxy-authenticate",
               "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade", "content-length"}


class Unavailable(Exception):
    """A plan or local workload could not be verified."""


def read_json(file, limit=CONTROL_LIMIT):
    data = file.read(limit + 1)
    if len(data) > limit:
        raise Unavailable("Document exceeds its size limit")
    return json.loads(data)


def document(path, limit=CONTROL_LIMIT):
    with Path(path).open("rb") as file:
        return read_json(file, limit)


def tls_origin(value):
    origin = urlsplit(value)
    if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.path not in ("", "/") or origin.query or origin.fragment):
        raise Unavailable("Expected an exact HTTPS origin")
    return origin


def epoch(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def token(path):
    with Path(path).open("r", encoding="ascii") as file:
        value = file.read(8193).strip()
    if not re.fullmatch(r"[A-Za-z0-9._~-]{20,8192}", value):
        raise Unavailable("Invalid service credential")
    return value


@contextlib.contextmanager
def request(origin, path, ca, bearer=None):
    connection = http.client.HTTPSConnection(origin.hostname, origin.port or 443, context=ca, timeout=8)
    try:
        headers = {"Accept": "application/json"}
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise Unavailable(f"Authority or registry returned {response.status}")
        yield response
    finally:
        connection.close()


@contextlib.contextmanager
def lock(path, mode, timeout=20):
    with path.open("a+b") as file:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(file.fileno(), mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Unavailable("Replica lock timed out")
                time.sleep(0.05)
        yield


def write_state(path, state):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        name = Path(staged.name)
        try:
            staged.write(json.dumps(state, separators=(",", ":")).encode("utf-8"))
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            name.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            name.unlink(missing_ok=True)


class Replica:
    def __init__(self, config):
        self.config = config
        if config["environment"] != "development":
            raise Unavailable("Raw registry image archives require the Development deployment")
        self.slot = config["slot"]
        self.service = config["service"]
        self.worker = config["worker"]
        if not all(isinstance(item, str) and ID.fullmatch(item) for item in (self.slot, self.service, self.worker)):
            raise Unavailable("Invalid replica or worker identifier")
        self.index = config["slot_index"]
        if type(self.index) is not int or not 1 <= self.index <= 16:
            raise Unavailable("Invalid replica slot index")
        self.root = Path(config["state_directory"]).resolve(strict=True)
        self.state_file = self.root / (self.slot + ".json")
        self.action_lock = self.root / (self.slot + ".actions.lock")
        self.gate_lock = self.root / (self.slot + ".gate.lock")
        self.authority = tls_origin(config["auth_origin"])
        self.registry = tls_origin(config["registry_origin"])
        self.ca = ssl.create_default_context(cafile=config["ca_file"])
        self.blueprint = Path(config["compose_file"]).resolve(strict=True)
        health_path = config["health_path"]
        if not re.fullmatch(r"/[A-Za-z0-9/_-]{1,120}", health_path) or "//" in health_path:
            raise Unavailable("Invalid backend health path")
        self.backend_port = config["backend_port"]
        if type(self.backend_port) is not int or not 1024 <= self.backend_port <= 65535:
            raise Unavailable("Invalid loopback backend port")
        self.vpn = ipaddress.ip_network(config["vpn_network"])
        if self.vpn.version != 4 or not self.vpn.is_private or self.vpn.is_loopback or self.vpn.is_link_local:
            raise Unavailable("The replica listener needs a private VPN network")
        self.bind = ipaddress.ip_address(config["gate_address"])
        gate_port = config["gate_port"]
        if type(gate_port) is not int or not 1024 <= gate_port <= 65535:
            raise Unavailable("Invalid private gate port")
        if self.bind not in self.vpn or self.bind.is_unspecified or self.bind.is_multicast:
            raise Unavailable("The gate address must be on the configured VPN")

    def state(self):
        try:
            state = document(self.state_file, 8192)
        except FileNotFoundError:
            return {"phase": "stopped"}
        if (state["phase"] not in ("stopped", "starting", "ready", "draining")
                or state["phase"] != "stopped" and (
                    not IMAGE.fullmatch(state["image"]) or not DIGEST.fullmatch(state["sha256"])
                    or not KEY.fullmatch(state["key"]) or not VERSION.fullmatch(state["version"]))):
            raise Unavailable("Invalid persisted replica state")
        return state

    def plan(self, sender, term):
        query = urlencode({"worker": self.worker, "service": self.service, "environment": self.config["environment"],
                           "deployment": self.config["deployment"]})
        with request(self.authority, "/api/v1/internal/celestia/replica-plan?" + query, self.ca,
                     token(self.config["worker_bearer_file"])) as response:
            plan = read_json(response)
        leader = plan["election"]
        if (leader["primary"] != sender or leader["term"] != term
                or leader["expires_at"] <= time.time()):
            raise Unavailable("The sender is not the current Mesh Primary")
        if not isinstance(plan["assignments"], list) or len(plan["assignments"]) > 2000:
            raise Unavailable("Invalid package assignment snapshot")
        return plan

    def compose(self, image, *action):
        if not IMAGE.fullmatch(image):
            raise Unavailable("Docker image is not pinned by ID")
        environment = {key: value for key, value in os.environ.items()
                       if key not in {"DOCKER_HOST", "DOCKER_CONTEXT", "COMPOSE_FILE", "COMPOSE_PROJECT_NAME",
                                      "COMPOSE_ENV_FILES", "COMPOSE_PROFILES"}}
        environment.update(CELESTIA_REPLICA_IMAGE=image, CELESTIA_REPLICA_PORT=str(self.backend_port))
        return subprocess.run(
            [*DOCKER, "compose", "-p", "celestia-replica-" + self.slot, "-f", str(self.blueprint),
             "--env-file", self.config["runtime_env_file"], *action, "app"],
            env=environment, check=True, timeout=70, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout

    def stop(self, image):
        containers = self.compose(image, "ps", "-q").decode("ascii").split()
        if not containers:
            return
        if len(containers) != 1 or not re.fullmatch(r"[a-f0-9]{64}", containers[0]):
            raise Unavailable("Replica project contains an unexpected container")
        inspected = subprocess.run(
            [*DOCKER, "inspect", "--format", '{{.Config.Image}} {{index .Config.Labels "com.docker.compose.project"}}', containers[0]],
            check=True, timeout=8, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout.decode("ascii").split()
        if inspected != [image, "celestia-replica-" + self.slot]:
            raise Unavailable("The running container no longer matches its pinned deployment")
        subprocess.run([*DOCKER, "stop", "--time", "10", containers[0]], check=True, timeout=20,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def check_pin(self, pin):
        if (not KEY.fullmatch(pin["key"]) or ".." in pin["key"]
                or not DIGEST.fullmatch(pin["sha256"]) or not VERSION.fullmatch(pin["version"])):
            raise Unavailable("Invalid artifact pin")

    @staticmethod
    def archive_tag(path):
        with tarfile.open(path, "r:") as image_tar:
            members = []
            for item in image_tar:
                if len(members) >= 4096:
                    raise Unavailable("Docker archive has too many members")
                members.append(item)
            manifests = [item for item in members if item.name == "manifest.json"]
            if len(manifests) != 1 or not manifests[0].isfile():
                raise Unavailable("Docker archive has no unique manifest")
            with image_tar.extractfile(manifests[0]) as content:
                entries = read_json(content, 16384)
            if not isinstance(entries, list) or len(entries) != 1:
                raise Unavailable("Docker archive must contain exactly one image")
            tags = entries[0]["RepoTags"]
            if not isinstance(tags, list) or len(tags) != 1 or not TAG.fullmatch(tags[0]) or ".." in tags[0]:
                raise Unavailable("Docker archive must contain one versioned image reference")
            return tags[0]

    def stage(self, pin):
        self.check_pin(pin)
        directory = "/packages/" + quote(pin["key"], safe="") + "/"
        registry_token = token(self.config["registry_bearer_file"]) if self.config.get("registry_bearer_file") else None
        with request(self.registry, directory + "manifest.json", self.ca, registry_token) as response:
            bundle = read_json(response, 16384)
        archive = bundle["archive"]
        name = archive["name"]
        reference = bundle["image"]
        size = archive["size"]
        if (bundle["kind"] != "docker-image-archive" or bundle["schemaVersion"] != 1
                or bundle["packageId"] != pin["package"] or bundle["version"] != pin["version"]
                or archive["sha256"] != pin["sha256"] or not TAG.fullmatch(reference)
                or not KEY.fullmatch(name) or ".." in name or not name.endswith(".tar")
                or type(size) is not int or not 0 < size <= ARCHIVE_LIMIT):
            raise Unavailable("Manifest does not match the approved Docker archive")

        with tempfile.TemporaryDirectory(dir=self.root) as directory_on_disk:
            path = Path(directory_on_disk) / "image.tar"
            digest = hashlib.sha256()
            count = 0
            with request(self.registry, directory + quote(name, safe=""), self.ca, registry_token) as response, path.open("wb") as file:
                while chunk := response.read(1024 * 1024):
                    count += len(chunk)
                    if count > size:
                        raise Unavailable("Archive exceeds its approved size")
                    digest.update(chunk)
                    file.write(chunk)
            if count != size or digest.hexdigest() != pin["sha256"]:
                raise Unavailable("Archive failed integrity verification")
            if self.archive_tag(path) != reference:
                raise Unavailable("Registry image reference does not match the verified archive")
            # Compose uses the immutable local image ID, which can differ from
            # the producer's ID when the Docker stores use different formats.
            with lock(self.root / "image-load.lock", fcntl.LOCK_EX, timeout=15):
                subprocess.run([*DOCKER, "image", "load", "--input", str(path)], check=True, timeout=90,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                inspected = subprocess.run([*DOCKER, "image", "inspect", "--format", "{{.Id}}", reference], check=True,
                                           timeout=10, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                image = inspected.stdout.decode("ascii").strip()
            if not IMAGE.fullmatch(image):
                raise Unavailable("Docker did not resolve the loaded image by ID")
        return image

    def admitted(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.backend_port, timeout=2)
        try:
            connection.request("GET", self.config["health_path"])
            return connection.getresponse().status == 200
        finally:
            connection.close()

    def running_pin(self, state, assignments):
        return next((pin for pin in assignments if pin["key"] == state["key"]
                     and pin["sha256"] == state["sha256"]), None)

    def expiry(self, pin):
        deadline = pin.get("retireAt") if pin else None
        return deadline is not None and time.time() >= epoch(deadline)

    def wants_start(self, plan):
        scaling = plan["scaling"]
        minimum = scaling.get("min_replicas")
        maximum = scaling.get("max_replicas")
        return (scaling.get("enabled") is True and type(minimum) is int and type(maximum) is int
                and self.index <= minimum <= maximum <= 16)

    def reconcile(self, sender, term):
        with lock(self.action_lock, fcntl.LOCK_EX, timeout=1):
            plan = self.plan(sender, term)
            state = self.state()
            if state["phase"] != "stopped":
                pin = self.running_pin(state, plan["assignments"])
                if pin is None:
                    raise Unavailable("Running pin missing from the authoritative snapshot")
                if self.expiry(pin):
                    write_state(self.state_file, {**state, "phase": "draining"})
                    with lock(self.gate_lock, fcntl.LOCK_EX):
                        latest = self.plan(sender, term)
                        if self.expiry(self.running_pin(state, latest["assignments"])):
                            self.stop(state["image"])
                            write_state(self.state_file, {"phase": "stopped"})
                            return "stopped"
                    if self.admitted():
                        write_state(self.state_file, {**state, "phase": "ready"})
                    return "retirement-cancelled"
                if state["phase"] == "starting" and ("retireAt" in pin or not self.wants_start(plan)):
                    # Link removal during startup cannot put this replica into service.
                    self.stop(state["image"])
                    write_state(self.state_file, {"phase": "stopped"})
                    return "stopped-before-admission"
                if state["phase"] == "draining":
                    if not self.admitted():
                        raise Unavailable("The retained replica did not pass its healthcheck")
                    write_state(self.state_file, {**state, "phase": "ready"})
                    return "retirement-cancelled"
                if state["phase"] == "ready":
                    try:
                        if self.admitted():
                            return "ready"
                    except (OSError, http.client.HTTPException):
                        pass
                    if "retireAt" in pin or not self.wants_start(plan):
                        return "idle"
                    state = {**state, "phase": "starting"}
                    write_state(self.state_file, state)
                image = state["image"]
            else:
                if not self.wants_start(plan):
                    return "idle"
                pins = [pin for pin in plan["assignments"] if "retireAt" not in pin]
                if not pins:
                    return "idle"
                if len(pins) != 1:
                    raise Unavailable("Package namespace has multiple active deployment pins")
                pin = pins[0]
                image = self.stage(pin)
                state = {key: pin[key] for key in ("key", "sha256", "version")}
                state.update(phase="starting", image=image)
                plan = self.plan(sender, term)
                pin = self.running_pin(state, plan["assignments"])
                if not pin or "retireAt" in pin or not self.wants_start(plan):
                    return "pin-changed"
                write_state(self.state_file, state)
            self.compose(image, "up", "-d", "--no-deps", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "45")
            if not self.admitted():
                raise Unavailable("The replica did not pass its application healthcheck")
            plan = self.plan(sender, term)
            latest = self.running_pin(state, plan["assignments"])
            if not latest or "retireAt" in latest or not self.wants_start(plan):
                return "pin-changed"
            write_state(self.state_file, {**state, "phase": "ready"})
            return "ready"


class Gate(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, *_):
        pass

    def proxy(self):
        replica = self.server.replica
        peer = ipaddress.ip_address(self.client_address[0])
        if peer not in replica.vpn:
            self.send_error(403)
            return
        try:
            with lock(replica.gate_lock, fcntl.LOCK_SH, timeout=0.5):
                if replica.state()["phase"] != "ready":
                    self.send_error(503)
                    return
                self.forward(replica)
        except (OSError, Unavailable, ValueError, http.client.HTTPException):
            self.close_connection = True

    def forward(self, replica):
        if not self.path.startswith("/") or self.path.startswith("//") or self.headers.get("Transfer-Encoding"):
            self.send_error(400)
            return
        if len(self.headers.get_all("Content-Length", [])) > 1:
            self.send_error(400)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= PROXY_LIMIT:
            self.send_error(413)
            return
        connection = http.client.HTTPConnection("127.0.0.1", replica.backend_port, timeout=8)
        try:
            skip = HOP_HEADERS | {name.strip().lower() for name in self.headers.get("Connection", "").split(",")}
            headers = {name: value for name, value in self.headers.items() if name.lower() not in skip}
            body = self.rfile.read(length) if length else None
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read(PROXY_LIMIT + 1)
            if len(data) > PROXY_LIMIT:
                self.send_error(502)
                return
            self.send_response(response.status)
            skip = HOP_HEADERS | {name.strip().lower() for name in response.getheader("Connection", "").split(",")}
            for name, value in response.getheaders():
                if name.lower() not in skip:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        finally:
            connection.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = proxy


class GateServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, replica):
        self.replica = replica
        self.capacity = threading.BoundedSemaphore(16)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(replica.config["gate_certificate"], replica.config["gate_key"])
        super().__init__((str(replica.bind), replica.config["gate_port"]), Gate)

    def process_request(self, connection, client_address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(connection)
            return
        try:
            super().process_request(connection, client_address)
        except BaseException:
            self.capacity.release()
            raise

    def process_request_thread(self, connection, client_address):
        try:
            connection.settimeout(8)
            try:
                connection = self.tls.wrap_socket(connection, server_side=True)
            except OSError:
                self.shutdown_request(connection)
                return
            super().process_request_thread(connection, client_address)
        finally:
            self.capacity.release()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("serve")
    control = actions.add_parser("reconcile")
    control.add_argument("--sender", required=True, help="Bound by the SSH forced command for this Mesh credential")
    args = parser.parse_args()
    try:
        replica = Replica(document(args.config, 16384))
        if args.action == "serve":
            with GateServer(replica) as server:
                server.serve_forever()
        else:
            peer = os.environ.get("SSH_CONNECTION", "").split()
            if len(peer) != 4 or ipaddress.ip_address(peer[0]) not in replica.vpn or ipaddress.ip_address(peer[2]) != replica.bind:
                raise Unavailable("Replica control requires the private VPN listener")
            command = read_json(sys.stdin.buffer, 256)
            if not isinstance(command, dict) or set(command) != {"term"} or type(command["term"]) is not int or command["term"] < 1:
                raise Unavailable("Invalid replica reconciliation request")
            print(json.dumps({"slot": replica.slot, "result": replica.reconcile(args.sender, command["term"])}))
    except (Unavailable, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, http.client.HTTPException, tarfile.TarError):
        print("Replica operation could not be verified or completed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
