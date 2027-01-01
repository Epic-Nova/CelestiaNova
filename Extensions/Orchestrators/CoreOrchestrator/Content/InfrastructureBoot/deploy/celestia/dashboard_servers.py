"""Private owner approvals and certificate proofs, separate from routable mesh slots."""
import hashlib
import hmac
import json
import os
import re
import ssl
import stat
import time

from dashboard_ops import Conflict
from server_registry import number, private_json, require, write_json

RINGS = ("internal", "first", "second", "third")
LIMIT = 128
FRESH = 300
HOST = re.compile(r"[a-z][a-z0-9-]{0,46}")
SITE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PIN = re.compile(r"[a-f0-9]{64}")
ROLE = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9._-]{1,127}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?")
RECIPE = {"ring", "role", "packageId", "version", "sha256", "target", "runtime"}
RESERVED = {"new", "owner", "auto", "local", "localhost", "celestia", "primary", "constructor", "prototype"}


def listener_config(secrets, address):
    paths = [secrets / ("server-enrollment" + suffix) for suffix in (".crt", ".key", "-ca.pem")]
    for path in paths:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_nlink == 1 and 0 < info.st_size <= 65536)
    cert, key, ca = paths
    authority = ca.read_bytes()
    require(authority.count(b"-----BEGIN CERTIFICATE-----") == 1
            and ssl.PEM_cert_to_DER_cert(authority.decode("ascii")) !=
            ssl.PEM_cert_to_DER_cert((secrets / "gateway-ca.pem").read_text("ascii")))
    return dict(address=address, port=19443, cert=str(cert), key=str(key), ca_file=str(ca),
                enrollment_ca=hashlib.sha256(authority).hexdigest(), peers={})


def selection(registry):
    return {key: registry.config[key] for key in ("owner_account", "environment", "deployment")}


def recipe_binding(host, row):
    proof = row["proof"]
    require(proof and row["fingerprint"])
    subject = [host, row["site"], row["fingerprint"], row["rings"], proof["authority"]]
    return hashlib.sha256(json.dumps(subject).encode()).hexdigest()


def check_recipe(host, row, fields):
    require(isinstance(fields, dict) and set(fields) == RECIPE and all(isinstance(v, str) for v in fields.values()))
    require(fields["ring"] in row["rings"] and fields["runtime"] in ("systemd", "docker")
            and ROLE.fullmatch(fields["role"]) and PACKAGE.fullmatch(fields["packageId"])
            and len(fields["version"]) <= 128 and VERSION.fullmatch(fields["version"])
            and PIN.fullmatch(fields["sha256"]) and PIN.fullmatch(fields["target"]))
    # Fleet's target folds in its channel. This catches transcription errors.
    # The worker must still check the actual assignment with the private Fleet API.
    def target(channel):
        parts = [host, fields["role"], fields["packageId"], channel, fields["version"], fields["sha256"]]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()
    for channel in ("stable", "beta", "canary"):
        if target(channel) == fields["target"]:
            return channel
    raise ValueError("Fleet target does not match the release.")


def check_host(host, row):
    require(isinstance(host, str) and HOST.fullmatch(host) and host not in RESERVED)
    require(isinstance(row, dict) and set(row) - {"recipe"} == {"site", "rings", "fingerprint", "proof"}
            and isinstance(row["site"], str) and SITE.fullmatch(row["site"]))
    rings = row["rings"]
    require(isinstance(rings, list) and rings and rings == [ring for ring in RINGS if ring in rings])
    pin = row["fingerprint"]
    require(isinstance(pin, str) and (pin == "" or PIN.fullmatch(pin)))
    proof = row["proof"]
    if proof is not None:
        require(pin and isinstance(proof, dict) and set(proof) == {"at", "until", "authority"}
                and number(proof["at"]) < number(proof["until"])
                and isinstance(proof["authority"], str) and PIN.fullmatch(proof["authority"]))
    if "recipe" in row:
        recipe = row["recipe"]
        require(isinstance(recipe, dict) and set(recipe) == {"fields", "binding", "revision", "reported_at"}
                and number(recipe["revision"]) and recipe["binding"] == recipe_binding(host, row))
        number(recipe["reported_at"], 0, proof["at"])
        check_recipe(host, row, recipe["fields"])


def inventory(registry):
    # The registry daemon owns this directory under its process lock. All
    # callers additionally hold registry.lock, including certificate reports.
    path = registry.directory / "servers.json"
    scope = selection(registry)
    if not os.path.lexists(path):
        return dict(schema_version=1, **scope, revision=0, servers={})
    data = private_json(path)
    require(set(data) == {"schema_version", *scope, "revision", "servers"} and number(data["schema_version"]) == 1
            and all(data[k] == v for k, v in scope.items()) and number(data["revision"])
            and isinstance(data["servers"], dict) and len(data["servers"]) <= LIMIT)
    pins = set()
    for host, row in data["servers"].items():
        check_host(host, row)
        if "recipe" in row:
            require(row["recipe"]["revision"] <= data["revision"])
        if row["fingerprint"]:
            require(row["fingerprint"] not in pins)
            pins.add(row["fingerprint"])
    return data


def save(registry, data, term, *, changed=True):
    if changed:
        data["revision"] = number(data["revision"] + 1)
    if registry.snapshot(primary=True)["term"] != term:
        raise PermissionError
    write_json(registry.directory / "servers.json", data)


def verified(registry, row):
    proof = row["proof"]
    now = registry.now()
    return (proof is not None and 0 <= now - proof["at"] < FRESH and now < proof["until"]
            and proof["authority"] == registry.config.get("listener", {}).get("enrollment_ca"))


def approved(registry, host, site, ring):
    registry.snapshot(primary=True)
    row = inventory(registry)["servers"].get(host)
    return bool(row and row["site"] == site and ring in row["rings"] and verified(registry, row))


def enroll(registry, fingerprint, until, body):
    """Authenticated TLS leaf proves possession. Nothing in the request creates a peer."""
    def strict(pairs):
        values = dict(pairs)
        require(len(values) == len(pairs))
        return values

    request = json.loads(body.decode("utf-8"), object_pairs_hook=strict)
    require(isinstance(request, dict) and set(request) - {"applied"} == {"environment", "deployment", "host", "site"}
            and all(isinstance(value, str) for value in request.values()))
    applied = request.pop("applied", None)
    require(applied is None or PIN.fullmatch(applied))
    with registry.lock:
        snapshot = registry.snapshot(primary=True)
        data = inventory(registry)
        row = data["servers"].get(request["host"])
        authority = registry.config.get("listener", {}).get("enrollment_ca")
        now = registry.now()
        if (not authority or not row or not row["fingerprint"] or not hmac.compare_digest(row["fingerprint"], fingerprint)
                or row["site"] != request["site"] or now >= until
                or any(data[key] != request[key] for key in ("environment", "deployment"))):
            raise PermissionError
        # A routine heartbeat must not invalidate every outstanding review on
        # a busy fleet. Changes to enrollment status still invalidate tickets.
        fresh = verified(registry, row)
        if row["proof"] and row["proof"]["authority"] != authority:
            row.pop("recipe", None)
        recipe = row.get("recipe")
        # A guard request before a package check is not a health report.
        # Never refresh health from proof alone, or from a superseded target.
        matching = recipe and applied == recipe["fields"]["target"]
        report_due = matching and (not recipe["reported_at"] or now - recipe["reported_at"] >= 30)
        if not fresh or report_due or now - row["proof"]["at"] >= 30:
            row["proof"] = dict(at=now, until=until, authority=authority)
            if matching:
                recipe["reported_at"] = now
            elif recipe and not fresh:
                recipe["reported_at"] = 0
            save(registry, data, snapshot["term"], changed=not fresh)
        response = dict(status="verified", valid_until=min(row["proof"]["at"] + FRESH, until))
        if "recipe" in row:
            recipe = row["recipe"]
            require(verified(registry, row) and registry.snapshot(primary=True)["term"] == snapshot["term"])
            response["recipe"] = dict(**request, **recipe["fields"], term=snapshot["term"], revision=recipe["revision"])
        return response


def allowed(registry, account, networks):
    if (registry.config.get("owner_account") != account or "internal" not in networks
            or networks["internal"]["party"] != "internal"):
        raise PermissionError
    return [ring for ring in RINGS if ring in networks and networks[ring]["party"] == ring]


def view(registry, account, networks):
    options = allowed(registry, account, networks)
    snapshot = registry.snapshot(primary=True)
    rows = inventory(registry)["servers"]

    def rings(selection):
        return dict(id="rings", type="text", label="Allowed rings", required=True, max=32,
                    widget="checklist", options=options, value=",".join(selection))

    def fingerprint(required):
        return dict(id="fingerprint", label="Client certificate SHA256 (64 lowercase hex characters)",
                    type="text", min=64, max=64, required=required)

    def resource(host, name, status, detail, attrs, actions):
        return dict(id="server:" + host, section="servers", network="internal", kind="Server", name=name,
                    status=status, detail=detail, attributes=[dict(label=k, value=str(v)) for k, v in attrs],
                    actions=actions)

    if len(rows) < LIMIT:
        yield resource("new", "Add server", "unknown", "Reserve an identity. Private verification follows separately.",
                       [], [dict(id="server.add", label="Add server", fields=[
                           dict(id="host", type="text", label="Host ID", required=True, max=47),
                           dict(id="site", type="text", label="Site", required=True, max=63),
                           fingerprint(False), rings(["internal"])])])
    for host, row in [("owner", dict(site="local", rings=options)), *sorted(rows.items())]:
        if not set(row["rings"]) <= set(options):
            continue
        local = host == "owner"
        state = "Local" if local else "Verified" if verified(registry, row) else "Pending"
        count = sum(1 for item in snapshot["instances"] if item["host_id"] == host
                    and item["network"] in row["rings"] and item["site"] == row["site"])
        attrs = [("Host", host), ("Site", row["site"]), ("Enrollment", state),
                 ("Allowed rings", ",".join(row["rings"])), ("Environment", snapshot["environment"]),
                 ("Deployment", snapshot["deployment"]), ("Instances", count)]
        actions = []
        detail = "Owner Primary"
        if not local:
            if row["fingerprint"]:
                attrs.append(("Certificate SHA256", row["fingerprint"]))
            if row["proof"]:
                attrs.append(("Last contact", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["proof"]["at"]))))
            detail = ("Verified private identity" if state == "Verified" else
                      "Set the certificate fingerprint" if not row["fingerprint"] else
                      "Enable private enrollment on the Primary" if not registry.config.get("listener", {}).get("enrollment_ca")
                      else "Waiting for a fresh certificate proof")
            actions = [dict(id="server.rings", label="Edit allowed rings", fields=[rings(row["rings"])], danger=True),
                       dict(id="server.pin", label="Set certificate fingerprint", fields=[fingerprint(True)], danger=True),
                       dict(id="server.remove", label="Remove server approval", fields=[], danger=True)]
            current = row.get("recipe", {})
            if current:
                attrs.extend((label, current["fields"][key]) for label, key in
                             (("Recipe role", "role"), ("Recipe ring", "ring"), ("Package ID", "packageId"),
                              ("Version", "version"), ("SHA256", "sha256"), ("Fleet target", "target"),
                              ("Runtime", "runtime")))
                attrs.append(("Channel", check_recipe(host, row, current["fields"])))
                attrs.append(("Recipe revision", current["revision"]))
                healthy = (state == "Verified" and current["reported_at"]
                           and 0 <= registry.now() - current["reported_at"] < FRESH)
                attrs.append(("Recipe status", "Reported healthy" if healthy else "Awaiting worker"))
            if state == "Verified":
                fields = [dict(id="ring", label="Deployment ring", type="select", required=True, options=row["rings"])]
                for key, label, size in (("role", "Fleet role", 63), ("packageId", "Package ID", 128),
                                         ("version", "Exact version", 128), ("sha256", "Package SHA256", 64),
                                         ("target", "Fleet target", 64)):
                    fields.append(dict(id=key, label=label, type="text", required=True, max=size))
                fields.append(dict(id="runtime", label="Runtime", type="select", required=True, options=["systemd", "docker"]))
                if current:
                    for field in fields:
                        field["value"] = current["fields"][field["id"]]
                actions.append(dict(id="server.recipe", label="Approve recipe", fields=fields, danger=True))
                if current:
                    actions.append(dict(id="server.clear", label="Clear recipe", fields=[], danger=True))
        yield resource(host, "Owner host" if local else host, "unknown" if state == "Pending" else "healthy",
                       detail, attrs, actions)


def prepare(registry, account, networks, rid, command, fields):
    options = allowed(registry, account, networks)
    data = inventory(registry)
    servers = data["servers"]
    host = fields["host"] if command == "server.add" else rid.removeprefix("server:")
    if command == "server.add":
        require(rid == "server:new" and len(servers) < LIMIT and host not in servers)
        row = dict(site=fields["site"], fingerprint=fields.get("fingerprint", ""), proof=None)
    else:
        if host not in servers or not set(servers[host]["rings"]) <= set(options):
            raise Conflict
        row = servers[host]
    if command in ("server.add", "server.rings"):
        requested = fields["rings"].split(",")
        require(len(requested) == len(set(requested)) and set(requested) <= set(options))
        if set(row.get("rings", [])) != set(requested):
            row.pop("recipe", None)
        row["rings"] = [ring for ring in options if ring in requested]
    elif command == "server.pin":
        require(fields["fingerprint"] and fields["fingerprint"] != row["fingerprint"])
        row.pop("recipe", None)
        row.update(fingerprint=fields["fingerprint"], proof=None)
    elif command in ("server.recipe", "server.clear"):
        if not verified(registry, row):
            raise Conflict
        if command == "server.recipe":
            channel = check_recipe(host, row, fields)
            row["recipe"] = dict(binding=recipe_binding(host, row), fields=dict(fields), reported_at=0,
                                 revision=number(data["revision"] + 1))
        else:
            require("recipe" in row and not fields)
            row.pop("recipe")
    elif command != "server.remove":
        raise PermissionError
    check_host(host, row)
    require(not row["fingerprint"] or all(other == host or item["fingerprint"] != row["fingerprint"]
                                          for other, item in servers.items()))
    preview = {"server.add": "Add pending server", "server.rings": "Change allowed rings",
               "server.pin": "Replace certificate pin and require a new proof",
               "server.recipe": "Approve deployment recipe", "server.clear": "Clear recipe. Running services are unchanged.",
               "server.remove": "Remove approval only. Running services are unchanged."}[command]
    preview += " · " + host + " / " + row["site"] + " · " + ", ".join(row["rings"])
    if row["fingerprint"]:
        preview += " · SHA256 " + row["fingerprint"]
    if command == "server.recipe":
        preview += (f' · {data["environment"]}/{data["deployment"]} · {fields["ring"]} · {fields["runtime"]}'
                    f' · {fields["role"]} · {fields["packageId"]} {fields["version"]} ({channel})'
                    f' · Package SHA256 {fields["sha256"]} · Fleet target {fields["target"]}')
    elif command in ("server.pin", "server.rings"):
        preview += " · Changing the pin or rings clears any approved recipe."
    return preview, dict(host=host, command=command, row=None if command == "server.remove" else row, revision=data["revision"])


def confirm(registry, account, networks, state, still_authorized):
    options = allowed(registry, account, networks)
    data = inventory(registry)
    if data["revision"] != state["revision"]:
        raise Conflict
    host, row = state["host"], state["row"]
    if row is None:
        del data["servers"][host]
        message = "Removed server approval. Running services are unchanged."
    else:
        check_host(host, row)
        require(set(row["rings"]) <= set(options))
        existing = data["servers"].get(host)
        if state["command"] in ("server.recipe", "server.clear") and (
                not existing or not verified(registry, existing)
                or recipe_binding(host, existing) != recipe_binding(host, row)):
            raise Conflict
        if existing and existing["fingerprint"] == row["fingerprint"]:
            # A matching leaf may have renewed the proof during review.
            row["proof"] = existing["proof"]
            if "recipe" in row and state["command"] != "server.recipe":
                row["recipe"] = existing["recipe"]
        data["servers"][host] = row
        message = "Saved server approval. Service placement requires separate authorization."
        if state["command"] == "server.recipe":
            message = "Recipe approved. The worker must verify its Fleet assignment."
        elif state["command"] == "server.clear":
            message = "Cleared recipe. Running services are unchanged."
    term = registry.snapshot(primary=True)["term"]
    still_authorized()
    save(registry, data, term)
    return message
