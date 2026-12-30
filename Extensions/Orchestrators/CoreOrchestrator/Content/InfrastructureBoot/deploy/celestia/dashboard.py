"""One action catalogue for the Developer Portal and the signed-in terminal.

All resource and command names are server projections. Input is never a CLI,
upstream URL, filesystem path or account selector.
"""
import base64
import hashlib
import json
import re
import secrets
import sys
import threading
import time

import dashboard_keys as keys
import dashboard_ops as ops
import dashboard_sites as sites
from server_registry import private_json, require, identity


class BadInput(Exception):
    pass


class Conflict(Exception):
    pass


SECTIONS = dict(instances="Services", gateways="Gateways", sites="Websites", dns="DNS",
                mail="Mail", vpn="VPN profiles", certificates="Certificates", fleet="Fleet & packages",
                backups="Backups & staging", storage="Storage")
PARTIES = {"internal": "Internal", "first": "First party", "second": "Second party", "third": "Third party"}
ID = re.compile("[a-zA-Z0-9._:-]{1,160}")


def validate(msg):
    op = msg.get("op")
    base = {"action", "op"}
    if op == "view":
        require(set(msg) <= base | {"cursor"} and type(msg.get("cursor", 0)) is int and
                0 <= msg.get("cursor", 0) <= 2048)
    elif op == "confirm":
        require(set(msg) == base | {"ticket"} and isinstance(msg["ticket"], str)
                and re.fullmatch("[a-zA-Z0-9_-]{43}", msg["ticket"]))
    elif op == "upload":
        require(set(msg) == base | {"id", "data", "offset", "total", "format"} and
                isinstance(msg["id"], str) and msg["id"].startswith("site:") and ID.fullmatch(msg["id"])
                and isinstance(msg["data"], str))
    else:
        require(op in ("prepare", "download") and set(msg) == base | {"command", "inputs", "id"}
                and all(isinstance(msg[k], str) and ID.fullmatch(msg[k]) for k in ("id", "command"))
                and isinstance(msg["inputs"], dict) and len(msg["inputs"]) <= 32
                and all(ID.fullmatch(k) and isinstance(v, str) for k, v in msg["inputs"].items()))


def identifiers(values):
    # A string in a misconfigured ACL would turn exact membership into a
    # substring check. Reject the grant before projecting any resources.
    if not isinstance(values, list) or not all(isinstance(v, str) and ID.fullmatch(v) for v in values):
        raise PermissionError
    return set(values)


def traffic_items(targets, snapshot, networks):
    authorized = {identity(t): t for t in targets}
    for row in snapshot["instances"]:
        if row["network"] not in networks or identity(row) not in authorized:
            continue
        service, name = identity(row)
        labels = {"offline": "Take offline", "restore": "Restore", "weight": "Edit weight"}
        actions = []
        for kind in sorted(authorized[identity(row)]["actions"]):
            fields = [] if kind != "weight" else [
                dict(id="weight", label="Routing weight", type="number", min=1, max=100, required=True,
                     value=str(row["weight"]))]
            actions.append(dict(id=kind, label=labels[kind], fields=fields, danger=kind == "offline"))
        status = "offline" if row["state"] in ("offline", "retired") else (
            "healthy" if row["state"] == "ready" and row["health"] == "healthy" else "degraded")
        attributes = [dict(label=label, value=str(row.get(key) if row.get(key) is not None else "—"))
                      for label, key in [("Service", "service"), ("Host", "host_id"), ("Site", "site"),
                                         ("State", "state"), ("Health", "health"), ("Version", "version"),
                                         ("Weight", "weight"), ("Revision", "instance_revision")]]
        yield dict(id="mesh:" + service + ":" + name, name=name, kind=service, network=row["network"],
                   section="gateways" if "gateway" in service else "instances",
                   status=status, detail=row["host_id"] + " · " + row["site"], attributes=attributes, actions=actions)


def allowed_inputs(action, values):
    if set(values) != {f["id"] for f in action["fields"]}:
        raise BadInput
    for field in action["fields"]:
        value = values[field["id"]]
        if not value:
            if field.get("required"):
                raise BadInput
            continue
        size = len(value)
        if field["type"] == "select" and value not in field["options"]:
            raise BadInput
        if field["type"] == "number":
            if not re.fullmatch(r"-?[0-9]{1,16}", value):
                raise BadInput
            size = int(value)
        if not field.get("min", 0) <= size <= field.get("max", 2048):
            raise BadInput


def audit(account, command, resource, result):
    print(json.dumps(dict(dashboard=command, account=account, target=resource, result=result,
                          at=int(time.time()))), file=sys.stderr, flush=True)


def page(snapshot, networks, resources, offset, warnings):
    require(len(resources) <= 2048 and len({r["id"] for r in resources}) == len(resources))
    if offset and offset >= len(resources):
        raise Conflict
    enabled = {r["section"] for r in resources}
    payload = dict(schema_version=1, sections=[dict(id=k, label=v) for k, v in SECTIONS.items() if k in enabled],
                   networks=networks, resources=[], warnings=warnings,
                   **{k: snapshot[k] for k in ("environment", "deployment", "term", "revision")})
    used = len(json.dumps(payload))
    for item in resources[offset:]:
        amount = len(json.dumps(item)) + 2
        if used + amount > 64512 or len(payload["resources"]) >= 512:
            require(payload["resources"])
            payload["next_cursor"] = offset + len(payload["resources"])
            break
        used += amount
        payload["resources"].append(item)
    return payload


def primary_snapshot(control):
    try:
        return control.registry.snapshot(primary=True)
    except PermissionError:
        # A stale node is unavailable; this is not an operator denial.
        raise OSError("No active primary lease") from None


class Dashboard:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.pending = {}

    def execute(self, control, allowed, account, jti, expiry, msg):
        if not self.path or time.time() >= expiry:
            raise PermissionError
        cfg = private_json(self.path)
        require(cfg["schema_version"] == 1)
        access = cfg["operators"].get(account)
        if not isinstance(access, dict) or not isinstance(access.get("profiles", {}), dict):
            raise PermissionError
        granted = identifiers(access.get("networks"))
        networks = {k: v for k, v in cfg["networks"].items() if k in granted}
        require(all(ID.fullmatch(k) and n["party"] in PARTIES for k, n in networks.items()))
        exposed = [dict(id=k, label=n["label"], party=n["party"], owner=n.get("owner", ""))
                   for k, n in networks.items()]
        site_networks = set(networks).intersection(identifiers(access.get("sites", [])))
        profiles = {}
        for name, commands in access.get("profiles", {}).items():
            spec = cfg["operations"]["profiles"][name]
            if spec["network"] in networks:
                enabled = identifiers(spec["commands"])
                profiles[name] = dict(spec, commands=sorted(identifiers(commands) & enabled))
        operations = dict(profiles=profiles, sites=sorted(site_networks))
        snapshot = primary_snapshot(control)
        binding = (account, jti, snapshot["term"], ops.digest(cfg))
        op = msg["op"]

        def traffic(request):
            return control.traffic(allowed, account, jti, expiry, request)

        if op == "upload":
            if not site_networks:
                raise PermissionError
            try:
                return sites.upload(cfg["sites"], site_networks, account, msg)
            except sites.Conflict as exc:
                raise Conflict from exc
            except ValueError as exc:
                raise BadInput from exc

        if op == "confirm":
            with self.lock:
                record = self.pending.get(msg["ticket"])
                if not record or record[1] != binding or time.monotonic() >= record[0]:
                    raise Conflict
                _, _, rid, command, state = self.pending.pop(msg["ticket"])
            audit(account, command, rid, "requested")
            try:
                if rid.startswith("mesh:"):
                    result = traffic(dict(action="confirm", ticket=state))
                    message = result["id"] + " · " + result["state"] + " · weight " + str(result["weight"])
                elif rid.startswith("ops:"):
                    message = ops.confirm(operations, account, state)
                else:
                    def still_authorized():
                        # DNS lookups and extraction may outlive the original lease.
                        if (time.time() >= expiry or primary_snapshot(control)["term"] != binding[2]
                                or ops.digest(private_json(self.path)) != binding[3]):
                            raise Conflict
                    message = sites.confirm(cfg["sites"], site_networks, account, state, still_authorized)
            except (ops.Conflict, sites.Conflict) as exc:
                raise Conflict from exc
            except ValueError as exc:
                raise BadInput from exc
            audit(account, command, rid, "accepted")
            return dict(message=message)

        warnings = []
        resources = []
        rid = msg.get("id", "")
        if not rid or rid.startswith("mesh:"):
            with control.registry.lock:
                snapshot = primary_snapshot(control)
                if snapshot["term"] != binding[2]:
                    raise Conflict
                resources.extend(traffic_items(traffic({"action": "list"})["targets"], snapshot, networks))
        if not rid or rid.startswith("ops:"):
            resources.extend(ops.view(operations, account))
        if (not rid or rid.startswith("site:") or rid.startswith("onboarding:")) and site_networks:
            resources.extend(sites.view(cfg["sites"], site_networks))
        if (not rid or rid.startswith("key:")) and access.get("keys") is True:
            try:
                resources.extend(r for r in keys.view(cfg["keys"], account) if r["network"] in networks)
            except (OSError, ValueError):
                if rid:
                    raise
                warnings.append("KeyForge is unavailable.")
        if op == "view":
            return page(snapshot, exposed, resources, msg.get("cursor", 0), warnings)
        row = next((r for r in resources if r["id"] == rid), None)
        if row is None:
            raise Conflict
        command, fields = msg["command"], msg["inputs"]
        action = next((a for a in row["actions"] if a["id"] == command), None)
        if not action or bool(action.get("download")) != (op == "download"):
            raise PermissionError
        allowed_inputs(action, fields)
        if op == "download":
            if not rid.startswith("key:"):
                raise PermissionError
            audit(account, command, rid, "requested")
            name, content = keys.download(cfg["keys"], account, rid, command, fields, jti)
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,112}\.(conf|pem)", name)
                    and 0 < len(content) <= 48000)
            audit(account, command, rid, "released")
            return dict(filename=name, data=base64.b64encode(content).decode())
        try:
            if rid.startswith("mesh:"):
                _, service, instance = rid.split(":")
                target = next(r for r in snapshot["instances"] if identity(r) == (service, instance))
                change = dict(action="prepare", operation=command, service=service, id=instance,
                              term=snapshot["term"], instance_revision=target["instance_revision"])
                if command == "weight":
                    change["weight"] = int(fields["weight"])
                state = traffic(change)["ticket"]
                preview = action["label"] + " · " + service + " / " + instance
                if command == "weight":
                    preview += " · " + str(target["weight"]) + " → " + fields["weight"]
            elif rid.startswith("ops:"):
                preview, state = ops.prepare(operations, account, rid, command, fields)
            else:
                preview, state = sites.prepare(cfg["sites"], site_networks, account, rid, command, fields)
        except (ops.Conflict, sites.Conflict) as exc:
            raise Conflict from exc
        except ValueError as exc:
            raise BadInput from exc
        with self.lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if now < v[0]}
            if len(self.pending) >= 512:
                raise Conflict
            ticket = secrets.token_urlsafe(32)
            self.pending[ticket] = (now + 30, binding, rid, command, state)
        return dict(ticket=ticket, expires_in=30, preview=preview)
