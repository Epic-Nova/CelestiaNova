"""Opt-in native operator control on the current Primary, isolated from the registry API."""
from contextlib import contextmanager
import dashboard
import network_directory
import hashlib
import http.client
import http.server
import ipaddress
import json
import os
import re
import secrets
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit

from server_registry import BoundedHTTPServer, LABEL, UNAVAILABLE, identity, number, private_json, require

PATH = "/gateway/v1/mesh/control"
AUTH_OPERATION = "authentication.validate"
AUTH_HEADER = "X-Epic-Nova-Auth-Operation"
ADMIN = "com.epicnova.roles.network-administrator"
ACCOUNT = re.compile("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ACTIONS = {"weight", "offline", "restore"}
MAX_BODY = 2048
TTL = 30


class Denied(Exception):
    pass


class Conflict(Exception):
    pass


def strict_object(raw):
    def pairs(items):
        data = dict(items)
        require(len(data) == len(items))
        return data

    result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    require(isinstance(result, dict))
    return result


def single(headers, key):
    values = headers.get_all(key, [])
    require(len(values) == 1)
    return values[0]


def command(raw):
    message = strict_object(raw)
    action = message.get("action")
    if action == "dashboard":
        require(len(raw) <= MAX_BODY or message.get("op") == "upload")
        if message.get("op") in ("networks", "network-check"):
            require(set(message) == {"action", "op"})
        else:
            dashboard.validate(message)
    elif action == "list":
        require(set(message) == {"action"})
    elif action == "confirm":
        require(set(message) == {"action", "ticket"} and isinstance(message["ticket"], str)
                and re.fullmatch("[A-Za-z0-9_-]{43}", message["ticket"]))
    elif action == "prepare":
        operation = message.get("operation")
        if not isinstance(operation, str) or operation not in ACTIONS:
            raise Denied
        fields = {"action", "operation", "term", "service", "id", "instance_revision"}
        if operation == "weight":
            fields.add("weight")
            number(message.get("weight"), 1, 100)
        require(set(message) == fields)
        for key in ("service", "id"):
            require(isinstance(message[key], str) and LABEL.fullmatch(message[key]))
        number(message["term"])
        number(message["instance_revision"])
    else:
        raise Denied
    return message


def validated_claims(origin, tls, bearer):
    """The trusted Auth API verifies signature, revocation and live role membership."""
    if len(bearer) > 7800 or not re.fullmatch(r"Bearer [A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", bearer):
        raise Denied
    conn = http.client.HTTPSConnection(origin.hostname, origin.port, timeout=2, context=tls)
    try:
        conn.request("POST", "/api/v1/authentication/validate", b"{}", {
            "Content-Type": "application/json", "Accept": "application/json",
            AUTH_HEADER: AUTH_OPERATION, "Authorization": bearer,
        })
        reply = conn.getresponse()
        if reply.status in (401, 403):
            raise Denied
        require(reply.status == 200 and single(reply.headers, AUTH_HEADER) == AUTH_OPERATION and
                reply.headers.get_content_type() == "application/json")
        raw = reply.read(65537)
        require(len(raw) <= 65536)
    finally:
        conn.close()
    document = strict_object(raw)
    claims = document.get("payload")
    if document.get("valid") is not True or not isinstance(claims, dict):
        raise Denied
    return claims


def validate_bearer(origin, tls, bearer):
    claims = validated_claims(origin, tls, bearer)
    subject = claims.get("sub")
    if not (claims.get("client_id") == "celestia-native" and claims.get("token_use") == "operator_account"
            and claims.get("aud") == ["com.epicnova.operator"] and claims.get("Scopes") == ["operator.network.access"]
            and isinstance(claims.get("Roles"), list) and ADMIN in claims["Roles"]
            and type(claims.get("exp")) is int and time.time() < claims["exp"]
            and isinstance(subject, list) and len(subject) == 2 and isinstance(subject[1], str)
            and isinstance(claims.get("jti"), str) and ACCOUNT.fullmatch(claims["jti"])):
        raise Denied
    account = subject[1].removeprefix("account_id:")
    if not ACCOUNT.fullmatch(account) or subject != ["authenticatable_id:" + account, "account_id:" + account]:
        raise Denied
    return account, claims["jti"], claims["exp"]


def grants(config, registry):
    require(set(config) == {"schema_version", "environment", "deployment", "gateway_fingerprints",
                            "auth_origin", "auth_ca_file", "listener", "operators"}
            and number(config["schema_version"]) == 1
            and (config["environment"], config["deployment"]) == registry.topology.selection)
    pins = config["gateway_fingerprints"]
    require(isinstance(pins, list) and 1 <= len(pins) <= 64
            and all(re.fullmatch("[0-9a-f]{64}", pin) for pin in pins))
    result = {}
    require(isinstance(config["operators"], dict) and len(config["operators"]) <= 256)
    for account, rules in config["operators"].items():
        require(ACCOUNT.fullmatch(account) and isinstance(rules, list) and len(rules) <= 128)
        allowed = {}
        for rule in rules:
            require(set(rule) == {"service", "id", "network", "actions"})
            key = identity(rule)
            require(key in registry.entries and key not in allowed
                    and registry.bindings[key]["network"] == rule["network"]
                    and isinstance(rule["actions"], list) and set(rule["actions"]) <= ACTIONS)
            allowed[key] = set(rule["actions"])
        result[account] = allowed
    return result


def possible(row, snapshot, registry, candidates):
    # A maintenance control must not race a rollout or revive a retiring slot.
    if row["replacement"] or (row["boot_id"] and any(
            other["replacement"] == row["boot_id"] for other in snapshot["instances"])):
        return set()
    if row["state"] == "offline":
        return {"restore"}
    if row["state"] != "ready":
        return set()
    result = {"weight"}
    # Removing the last known eligible peer from a matching pool is forbidden.
    source = registry.entries[identity(row)][0]
    for other in snapshot["instances"]:
        if (other["service"] == row["service"] and other["id"] != row["id"]
                and other["network"] == row["network"] and identity(other) in candidates
                and not other["replacement"] and source.get("gateway") == registry.entries[identity(other)][0].get("gateway")):
            result.add("offline")
            break
    return result


class Control:
    def __init__(self, registry, path, config):
        self.registry = registry
        self.path = path
        grants(config, registry)
        self.fixed = {k: v for k, v in config.items() if k not in {"operators", "gateway_fingerprints"}}
        self.origin = urlsplit(config["auth_origin"])
        require(re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[1-9][0-9]{0,4})?", config["auth_origin"])
                and self.origin.hostname and (self.origin.port or 443) <= 65535)
        self.auth_tls = ssl.create_default_context(cafile=config["auth_ca_file"])
        self.auth_tls.minimum_version = ssl.TLSVersion.TLSv1_3
        self.tickets = {}
        self.dashboard = dashboard.Dashboard(os.environ.get("CELESTIA_DASHBOARD_FILE"))

    def execute(self, pin, bearer, request):
        config = private_json(self.path)
        require(all(config[k] == v for k, v in self.fixed.items()))
        if pin not in config["gateway_fingerprints"]:
            raise Denied
        if request.get("action") == "dashboard" and request.get("op") in ("networks", "network-check"):
            claims = validated_claims(self.origin, self.auth_tls, bearer)
            subject = claims.get("sub")
            if not (claims.get("token_use") == "portal_account" and claims.get("aud") == ["com.epicnova.portal"]
                    and claims.get("Scopes") == ["portal.network.read"] and type(claims.get("exp")) is int
                    and all(isinstance(claims.get(k), str) and ACCOUNT.fullmatch(claims[k]) for k in ("jti", "client_id"))
                    and isinstance(subject, list) and len(subject) == 2 and isinstance(subject[1], str)
                    and ACCOUNT.fullmatch(subject[1].removeprefix("account_id:"))
                    and subject == ["authenticatable_id:" + subject[1][11:], "account_id:" + subject[1][11:]]
                    and all(isinstance(claims.get(k), list) and all(isinstance(v, str) for v in claims[k])
                            for k in ("Roles", "Permissions"))):
                raise Denied
            config = private_json(self.path)
            require(all(config[k] == v for k, v in self.fixed.items()))
            grants(config, self.registry)
            if pin not in config["gateway_fingerprints"]:
                raise Denied
            return network_directory.directory(config, self.registry, claims, request["op"] == "network-check")
        account, jti, expiry = validate_bearer(self.origin, self.auth_tls, bearer)
        # Re-read after the network round trip, including for a confirmation.
        config = private_json(self.path)
        require(all(config[k] == v for k, v in self.fixed.items()))
        allowed = grants(config, self.registry).get(account)
        if allowed is None or pin not in config["gateway_fingerprints"]:
            raise Denied
        if request["action"] == "dashboard":
            return self.dashboard.execute(self, allowed, account, jti, expiry, request)
        if not allowed:
            raise Denied
        return self.traffic(allowed, account, jti, expiry, request)

    def traffic(self, allowed, account, jti, expiry, request):
        # The registry lock is reentrant. No network I/O may occur inside.
        with self.registry.lock:
            if time.time() >= expiry:
                raise Denied
            snapshot = self.registry.snapshot(primary=True)
            now = time.monotonic()
            self.tickets = {k: v for k, v in self.tickets.items() if now < v[0]}
            candidates = {identity(row) for row in self.registry.eligibility(primary=True)["instances"]}
            targets = {}
            rows = {}
            for row in snapshot["instances"]:
                key = identity(row)
                if key in allowed:
                    rows[key] = row
                    actions = allowed[key] & possible(row, snapshot, self.registry, candidates)
                    targets[key] = {k: row[k] for k in ("service", "id", "state", "health", "weight", "instance_revision")}
                    targets[key]["actions"] = sorted(actions)
            result = {"schema_version": 1, **{k: snapshot[k] for k in ("environment", "deployment", "term")}}
            if request == {"action": "list"}:
                return dict(result, targets=list(targets.values()))
            if request.get("action") == "prepare":
                operation = request["operation"]
                key = identity(request)
                if key not in targets or operation not in allowed[key]:
                    raise Denied
                if (number(request["term"]) != snapshot["term"] or
                        number(request["instance_revision"]) != rows[key]["instance_revision"] or
                        operation not in targets[key]["actions"]):
                    raise Conflict
                event = {k: v for k, v in request.items() if k not in {"operation", "action"}}
                event.update(action=operation, boot_id=rows[key]["boot_id"])
                if len(self.tickets) >= 512:
                    raise Conflict
                ticket = secrets.token_urlsafe(32)
                self.tickets[ticket] = (now + TTL, account, jti, event)
                return dict(result, ticket=ticket, expires_in=TTL, proposal=request)
            if set(request) != {"action", "ticket"} or request["action"] != "confirm":
                raise Denied
            ticket = request["ticket"]
            record = self.tickets.get(ticket)
            if not record or record[1:3] != (account, jti):
                raise Conflict
            _, _, _, event = self.tickets.pop(ticket)
            key = identity(event)
            if key not in allowed or event["action"] not in allowed[key]:
                raise Denied
            if (event["action"] not in targets[key]["actions"] or event["term"] != snapshot["term"]
                    or event["instance_revision"] != rows[key]["instance_revision"] or event["boot_id"] != rows[key]["boot_id"]):
                raise Conflict
            changed = self.registry.event({"kind": "operator"}, event)
        # A slow audit sink must not block unrelated registry readers or probes.
        print(json.dumps({"mesh_control": event["action"], "account": account, "term": snapshot["term"],
                          **{k: changed[k] for k in ("service", "id", "instance_revision")}}), file=sys.stderr, flush=True)
        return dict(result, applied=event["action"], **{k: changed[k] for k in
                                                      ("service", "id", "state", "weight", "instance_revision")})


class ControlServer(BoundedHTTPServer):
    # Finish accepted work before releasing the process lock on the registry.
    daemon_threads = False


class ControlHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            pin = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
            require(not self.headers.get_all("Transfer-Encoding") and
                    single(self.headers, "Content-Type").split(";")[0].strip().lower() == "application/json")
            size = single(self.headers, "Content-Length")
            require(re.fullmatch("[1-9][0-9]{0,4}", size) and int(size) <= 16384)
            body = self.rfile.read(int(size))
            require(len(body) == int(size))
            if self.path != PATH:
                raise Denied
            request = command(body)
            require(len(body) <= MAX_BODY or request.get("op") == "upload")
            if not self.headers.get_all("Authorization"):
                raise Denied
            bearer = single(self.headers, "Authorization")
        except (ValueError, RecursionError):
            status, reply = 400, {"error": "invalid_request"}
        except Denied:
            status, reply = 403, {"error": "forbidden"}
        else:
            try:
                status, reply = 200, self.server.control.execute(pin, bearer, request)
            except dashboard.BadInput:
                status, reply = 400, {"error": "invalid_input"}
            except PermissionError:
                if request["action"] != "dashboard":
                    status, reply = 503, {"error": "control_unavailable"}
                else:
                    status, reply = 403, {"error": "forbidden"}
            except Denied:
                status, reply = 403, {"error": "forbidden"}
            except (Conflict, dashboard.Conflict):
                status, reply = 409, {"error": "refresh_required"}
            except UNAVAILABLE:
                status, reply = 503, {"error": "control_unavailable"}
        data = json.dumps(reply, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def serve_control(registry):
    path = os.environ.get("CELESTIA_MESH_CONTROL_FILE")
    if not path:
        yield None
        return
    require(registry is not None and os.path.isabs(path))
    config = private_json(path)
    control = Control(registry, path, config)
    listener = config["listener"]
    address = ipaddress.IPv4Address(listener["address"])
    require(address.is_private and not address.is_unspecified and not address.is_multicast)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(listener["cert"], listener["key"])
    tls.load_verify_locations(cafile=listener["ca_file"])
    tls.verify_mode = ssl.CERT_REQUIRED
    with ControlServer((str(address), number(listener.get("port", 19444), 0, 65535)), ControlHandler, tls) as server:
        server.control = control
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        server.worker = worker
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()
