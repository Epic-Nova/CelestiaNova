"""One action catalogue for the Developer Portal and the signed-in terminal.

All resource and command names are server projections. Input is never a CLI,
upstream URL, filesystem path or account selector.
"""
import base64
from functools import lru_cache
import hashlib
import json
from pathlib import Path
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


VPN_PREFIX = "key:vpn:"
MAIL_PREFIX = "managed:mail:"
MAIL_MESSAGES = {"mail.domain-create": "Created mail domain.", "mail.user-create": "Created mailbox.",
                 "mail.user-password": "Changed mailbox password."}
PARTIES = {"internal": "Internal", "first": "First party", "second": "Second party", "third": "Third party"}
ID = re.compile("[a-zA-Z0-9._:-]{1,160}")


@lru_cache(maxsize=1)
def menu_definitions():
    # Versioned release assets, loaded only when the optional dashboard is used.
    # A missing definition must never disable the independent mesh traffic API.
    document = json.loads(Path(__file__).with_name("dashboard-menus.json").read_text(encoding="utf-8"))
    require(document["schema_version"] == 1 and 0 < len(document["menus"]) <= 64)
    definitions = {}
    for menu in document["menus"]:
        key = menu["id"]
        require(ID.fullmatch(key) and key not in definitions)
        for field in ("label", "description", "empty", "unavailable"):
            require(menu[field].isprintable() and 0 < len(menu[field].encode()) <= 160)
        require(isinstance(menu["commands"], dict) and 0 < len(menu["commands"]) <= 64)
        if "owner_commands" in menu:
            require(key == "mail" and isinstance(menu["owner_commands"], dict)
                    and menu["owner_commands"].keys() <= MAIL_MESSAGES.keys())
        definitions[key] = menu
    return definitions


def declared(row, action):
    # A static menu can narrow the live grant, never add commands, defaults or
    # credentials. The same check applies to direct requests without a view.
    menu = menu_definitions()[row["section"]]
    commands = menu.get("owner_commands", {}) if row["id"].startswith(MAIL_PREFIX) else menu["commands"]
    spec = commands.get(action["id"])
    if not spec or row["id"].partition(":")[0] != spec["source"]:
        return False
    if (action.get("download", False) is not (spec.get("mode") == "download")
            or action.get("danger", False) is not spec.get("danger", False)):
        return False
    required = spec.get("fields", {})
    allowed = {**required, **spec.get("optional", {})}
    fields = {f["id"]: f for f in action["fields"]}
    if len(fields) != len(action["fields"]) or not required.keys() <= fields.keys() <= allowed.keys():
        return False
    for name, field in fields.items():
        if field["type"] != allowed[name]:
            return False
        if field["type"] == "secret":
            # Never forward a default, option list or other prefilled secret.
            if field.get("required") is not True or set(field) != {"id", "label", "type", "required"}:
                return False
    if row["section"] == "certificates" and row["kind"] != "Trust anchor" and "otp" not in fields:
        return False
    return True


def package_attributes(image):
    # Docker --iidfile returns a local image ID. Registry pins use manifest digests.
    match = isinstance(image, str) and re.fullmatch(r"(?:([a-zA-Z0-9._:/-]{1,255})@)?(sha256:[0-9a-f]{64})", image)
    require(match)
    repository, digest = match.groups()
    if repository is None:
        return [dict(label="Source", value="Built on server"), dict(label="Image ID", value=digest)]
    return [dict(label="Image", value=repository), dict(label="Digest", value=digest)]


# A target layout is not evidence that the tunnel or an ingress listener
# exists. Keep references to planned routes separate from navigable endpoints.
STORAGE_PLAN = {
    "storage-api": ("Storage API", "public", "none", ["https://storage.api.epicnova.net"]),
    "package-service": ("Package registry", "vpn", "none", []),
    "cdn": ("CDN", "vpn", "public", ["https://cdn.epicnova.net"]),
}
ACCESS_FIELDS = {"Reachability", "API access", "Delivery access", "Public port",
                 "Public URL", "VPN URL", "VPN IP", "VPN profile", "VPN scope"}


def storage_access(role, installed=None):
    """Only an operator-tested, pinned policy can be labelled configured."""
    _, api, delivery, public = STORAGE_PLAN[role]
    target = dict(api_access=api, delivery_access=delivery, public_urls=public,
                  vpn_profile="storage", vpn_scope="Shared", vpn_ip="10.77.242.1")
    configured = (isinstance(installed, dict) and installed.get("state") == "configured"
                  and installed.get("tested") is True
                  and all(installed.get(k) == v for k, v in target.items()))
    private = installed.get("vpn_urls", []) if configured else []
    # Only advertise HTTPS on the named tunnel. Do not copy upstream URLs,
    # credentials, or arbitrary fields from an operator file into the page.
    if not (isinstance(private, list) and len(private) <= 8 and all(
            isinstance(url, str) and (match := re.fullmatch(r"https://10\.77\.242\.1(?::([1-9][0-9]{0,4}))?/?", url))
            and int(match[1] or "443") <= 65535 for url in private)):
        configured, private = False, []
    prefix = "" if configured else "Planned "
    modes = {"public": "Public", "vpn": "VPN only", "none": "None"}
    values = [("Reachability", "Public and VPN" if public else "VPN only"),
              ("API access", modes[api]), ("Delivery access", modes[delivery]),
              ("VPN profile", target["vpn_profile"]), ("VPN scope", target["vpn_scope"]),
              ("VPN IP", target["vpn_ip"])]
    if public:
        values.append(("Public port", "443/TCP"))
        values.extend(("Public URL", url) for url in public)
    values.extend(("VPN URL", url) for url in private)
    return [dict(label="Access state", value="Configured" if configured else "Planned"),
            *[dict(label=prefix + field, value=value) for field, value in values]]


def deployment_rows(cfg, access, networks, site_networks):
    # Approved release inventory, independent of the live package worker's
    # connectivity. Never project image credentials or the deployment inputs.
    if "internal" in networks and access.get("packages") is True:
        catalog = cfg.get("catalog", {})
        sources = catalog.get("packages", {}) if catalog.get("version") == 1 else {}
        owner = access.get("owner_routes") is True
        policies = catalog.get("service_access", {})
        for role, image in sorted(cfg.get("packages", {}).items()):
            attrs = package_attributes(image)
            source = sources.get(role, {})
            pin = image.rsplit("@", 1)[-1]
            approved = source.get("digest") == pin
            website = None
            if approved and catalog.get("containers", {}).get(role) == "cn-owner-" + role:
                attrs.append(dict(label="Container name", value="cn-owner-" + role))
            if role in STORAGE_PLAN:
                if (owner and approved and role in ("storage-api","cdn")
                        and catalog.get("containers", {}).get(role) == "cn-storage-" + role + "-1"):
                    attrs.append(dict(label="Container name", value="cn-storage-" + role + "-1"))
                if owner:
                    policy = policies.get(role) if approved and isinstance(policies, dict) else None
                    attrs.extend(storage_access(role, policy))
            elif (approved and role not in ("network-portal", "stalwart")
                    and re.fullmatch(r"https://github\.com/[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.git",
                                     source.get("repository", ""))
                    and re.fullmatch("[a-f0-9]{40}", source.get("ref", ""))
                    and sites.DOMAIN.fullmatch(source.get("domain", ""))
                    and (source.get("context") == "." or all(re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part)
                        for part in source.get("context", "").split("/")))):
                attrs.extend(dict(label=label, value=source[key]) for label, key in [
                    ("Git repository", "repository"), ("Commit", "ref"), ("Build context", "context")])
                # Legacy catalogs already contain the pinned public hostname.
                route = dict(domain=source["domain"], digest=pin, access="public")
                if "routes" not in catalog or catalog["routes"].get(role) == route:
                    website = sites.plan_site(cfg.get("sites", {"zones": {}}), site_networks, role, source["domain"], pin, owner)
            elif approved and owner and role == "network-portal":
                route = catalog.get("routes", {}).get(role, {})
                if route.get("access") == "vpn" and route.get("digest") == pin:
                    website = sites.plan_site(cfg["sites"], site_networks, role, route["domain"], pin, owner)
            elif approved and owner and role == "stalwart" and catalog.get("mail_admin") is True:
                website = sites.plan_site(cfg["sites"], site_networks, role, "mlsrv1.epicnova.net", pin, owner)
            if website:
                attrs.extend(a for a in website["attributes"] if a["label"] not in ("Service", "Deployment", "Pinned revision"))
                yield website
            yield dict(id="package:" + role, network="internal", section="fleet", kind="Pinned package",
                       name=role, status="healthy", detail="Pinned by Plan • runtime health reported separately",
                       attributes=attrs,
                       actions=[])
        # Legacy owners may only have package-service. Never invent package
        # pins, healthy instances, application keys or actions for missing roles.
        if owner and "package-service" in cfg.get("packages", {}):
            for role, (name, *_) in STORAGE_PLAN.items():
                if role not in cfg["packages"]:
                    yield dict(id="service:" + role, network="internal", section="fleet",
                               kind="Planned service", name=name, status="unknown",
                               detail="Planned access only · no installed package",
                               attributes=storage_access(role), actions=[])
        # Owner inventory is useful even before the mesh sends a heartbeat.
        # These entries carry no commands or inferred health.
        for role, section, label in (("gateway", "gateways", "Rust gateway"),
                                     ("fleet-registry", "fleet", "Fleet Registry")):
            if role in cfg.get("packages", {}) and section in access.get("menus", []):
                yield dict(id="service:" + role, network="internal", section=section,
                           kind="Installed service", name=label, status="unknown",
                           detail="Installed by Plan · live observations reported separately",
                           attributes=package_attributes(cfg["packages"][role]), actions=[])
        if "gateways" in access.get("menus", []) and access.get("ingress") is True:
            from dashboard_traefik import observations
            yield from observations()
        if "stalwart" in cfg.get("packages", {}) and ("stalwart" in sources or "mail" in access.get("menus", [])):
            available = catalog.get("mail_admin") is True and access.get("owner_routes") is True
            yield dict(id="service:stalwart", network="internal", section="mail", kind="Mail server",
                       name="Stalwart", status="unknown", detail="Private administration · VPN required",
                       attributes=[dict(label="Admin access", value="VPN only" if available else "Setup required"),
                                   dict(label="Mail host", value="mlsrv1.epicnova.net"),
                                   dict(label="SMTP submission", value="465 / 587"),
                                   dict(label="IMAP over TLS", value="993")], actions=[])
    if not site_networks or not cfg.get("delegation"):
        return
    try:
        observation = private_json(cfg["delegation"])
        observed = observation["nameservers"] if 0 <= time.time() - observation["timestamp"] <= 120 else {}
    except (OSError, ValueError, KeyError):
        observed = {}
    for zone, rule in sorted(sites.delegations(cfg["sites"]).items()):
        if rule["network"] not in site_networks or rule["network"] == "internal":
            continue
        spec = sites.authorized(cfg["sites"], site_networks, zone)
        ns = observed.get(zone, [])
        matched = ns == spec["nameservers"]
        attrs = [("Zone", zone), ("Nameservers", ", ".join(spec["nameservers"])),
                 ("Addresses", ", ".join(spec["addresses"])), ("Observed NS", ", ".join(ns) or "Unknown"),
                 ("Delegation", "matched" if matched else "pending")]
        if ns and observation.get("soa", {}).get(zone):
            attrs.append(("Observed SOA", observation["soa"][zone]))
        yield dict(id="delegation:" + zone, network=rule["network"], section="dns", kind="Nameservers",
                   name=zone, status="healthy" if matched else "degraded",
                   detail="Resolver sees expected NS" if matched else "Awaiting delegation or propagation",
                   attributes=[dict(label=k, value=v) for k, v in attrs], actions=[])


def management(account, **payload):
    import socket
    import struct
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect('/run/secrets/manage.sock')
        _, uid, _ = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        require(uid == 0)
        sock.sendall(json.dumps(dict(account=account, **payload)).encode() + b'\n')
        line = sock.makefile('rb').readline(65537)
        require(len(line) <= 65536 and line.endswith(b'\n'))
        response = json.loads(line)
        if response is None:
            raise Conflict
        return response


def mailbox_name(name):
    return (isinstance(name, str) and re.fullmatch(r"[a-z0-9._-]{1,64}", name)
            and name != "admin" and name[0] != "." and name[-1] != "." and ".." not in name)


def mail_rows(account, mailboxes):
    domains = management(account, mail="view")
    require(isinstance(domains, dict) and len(domains) <= 64)
    for domain, data in sorted(domains.items()):
        require(len(domain) <= 144 and sites.DOMAIN.fullmatch(domain))
        present, users, revision = data["present"], data["users"], data["revision"]
        require(type(present) is bool and isinstance(users, list) and (present or not users)
                and len(users) == len(set(users)) <= 250 and all(map(mailbox_name, users))
                and re.fullmatch("[a-f0-9]{64}", revision))
        mailboxes[domain] = (revision, users)
        if not present:
            actions = [dict(id="mail.domain-create", label="Create mail domain", fields=[])]
        else:
            actions = [dict(id="mail.user-create", label="Create mailbox", fields=[
                dict(id="name", label="Mailbox name", type="text", min=1, max=64, required=True)])]
            if users:
                actions.append(dict(id="mail.user-password", label="Change mailbox password", danger=True,
                                    fields=[dict(id="user", label="Mailbox", type="select", required=True,
                                                 options=sorted(users))]))
        yield dict(id=MAIL_PREFIX + domain, section="mail", network="internal", kind="Stalwart domain",
                   name=domain, status="healthy" if present else "unknown",
                   detail="Mail domain configured" if present else "Available for mail setup",
                   attributes=[dict(label="Domain", value=domain), dict(label="Provisioned", value="Yes" if present else "No"),
                               dict(label="Mailboxes", value=str(len(users)))], actions=actions)


def mail_result(command, result):
    # Keep secrets out of generic status messages, audit records and tickets.
    message = MAIL_MESSAGES[command]
    expected = {"message"} if command == "mail.domain-create" else {"message", "credential"}
    if not isinstance(result, dict) or set(result) != expected or result.get("message") != message:
        raise Conflict
    if command == "mail.domain-create":
        return dict(message=message)
    credential = result.get("credential")
    if not isinstance(credential, str) or not re.fullmatch("[A-Za-z0-9_-]{43}", credential):
        raise Conflict
    return dict(message=message, credential=credential)


def managed_rows(cfg, account, revisions):
    for role, data in management(account).items():
        if role not in cfg["packages"] or not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', role):
            continue
        revisions[role] = data['revision']
        weight = str(data['weight'] or 1024)
        restart = data['restart']
        state = data['status']
        status = ('offline' if state != 'running' else
                  {'unhealthy':'degraded', 'healthy':'healthy', 'starting':'degraded'}.get(data['health'], 'unknown'))
        attrs = [dict(label='Container', value=state), dict(label='Restart policy', value=restart),
                 dict(label='Container name', value='cn-owner-' + role), dict(label='Package role', value=role),
                 dict(label='Plan depth', value=data.get('depth','auto').capitalize()),
                 dict(label='CPU shares', value=weight if data.get('supports_weight') else 'Unsupported on host', depth='intermediate')]
        if re.fullmatch('sha256:[a-f0-9]{64}', data.get('image_id', '')):
            attrs.append(dict(label='Image ID', value=data['image_id']))
        row = dict(id='managed:'+role, section='instances', name=role, kind='Container', network='internal',
                   detail=state.capitalize()+' · '+('No health probe' if data['health']=='unknown' else data['health']),
                   status=status, attributes=attrs, actions=[])
        if restart in ('unless-stopped', 'always') and 128 <= int(weight) <= 8192:
            row['actions'].append(dict(id='service.resources', label='Tune container', depth='intermediate',
                fields=[dict(id='weight', label='CPU shares (relative priority)', type='number',
                             value=weight, min=128, max=8192, required=True),
                        dict(id='restart', label='Restart policy', type='select', required=True,
                             value=restart, options=['unless-stopped', 'always'])]))
            if not data.get('supports_weight'):
                row['actions'][0]['fields'].pop(0)
        if data.get('invalid_binding'):
            attrs.append(dict(label='APP_KEY', value='Check vault permissions or version metadata', depth='advanced'))
        if 'versions' in data:
            versions, candidate = data['versions'], data['candidate']
            current = versions.get('current')
            attrs.append(dict(label='APP_KEY', value='keyforge://'+role+'/APP_KEY' if current else 'Runtime only',
                              depth='advanced'))
            if candidate:
                attrs.append(dict(label='Staged version', value=candidate, depth='advanced'))
            actions = []
            if not current:
                actions.append(dict(id='forge.adopt', label='Save running key in KeyForge', fields=[]))
            if len(versions.keys()-{'current'}) < 24:
                actions.append(dict(id='forge.create', label='Create key version', fields=[
                    dict(id='alias', type='text', label='Version name', required=True, min=1, max=31)]))
            if current and len(versions) > 1:
                actions.append(dict(id='forge.assign', label='Assign version', danger=True, fields=[
                    dict(id='alias', type='select', label='APP_KEY version', required=True,
                         value=candidate or 'current', options=['current', *sorted(versions.keys()-{'current'})])]))
            rotation = []
            if role == 'auth-api':
                job = data.get('rotation')
                if not job:
                    rotation.append(dict(label='Rotation', value='Install the rotation worker first', depth='advanced'))
                else:
                    rotation.append(dict(label='Rotation', value=job['status'], depth='advanced'))
                    if job.get('count') is not None:
                        rotation.append(dict(label='Encrypted records', value=str(job['count']), depth='advanced'))
                    if job['busy']:
                        actions.clear()
                        row['actions'].clear()
                    elif current:
                        actions.append(dict(id='rotation.policy', label='Rotation settings', depth='advanced', fields=[
                            dict(id='enabled', label='Enable Auth key rotation', type='select', required=True,
                                 value='On' if job['enabled'] else 'Off', options=['Off','On'])]))
                        if job['enabled'] and candidate and versions[candidate]!=current:
                            actions.append(dict(id='rotation.inspect', label='Check encrypted records', depth='advanced', fields=[]))
                            if job['ready']:
                                actions.append(dict(id='rotation.run', label='Rotate Auth key', depth='advanced', danger=True,
                                    fields=[dict(id='backup', label='I verified a restorable database and key backup',
                                                 type='select', required=True, value='Off', options=['Off','On'])]))
            yield dict(id='managed:key:'+role, section='keyforge', name=role, network='internal',
                       kind='Laravel · APP_KEY', status='healthy' if current else 'unknown',
                       detail='Rotation staged' if candidate else 'In KeyForge' if current else 'Runtime only',
                       attributes=[dict(label='Purpose', value='Laravel · 256-bit application key'),
                                   dict(label='Assigned to', value=role), dict(label='Export', value='Disabled'),
                                   dict(label='Staged version', value=candidate or 'None'),
                                   *rotation, *[dict(label=a, value=v) for a, v in versions.items()]], actions=actions)
        yield row


def service_links(resources):
    """Join only authorized rows. Never copy actions, secrets or host controls."""
    packages = {r["id"][8:]: r for r in resources if r["id"].startswith("package:")}
    registered = {(r["detail"], a["value"]) for r in resources if r["id"].startswith("site:")
                  for a in r["attributes"] if a["label"] == "Service"}
    # A registered project takes over the same endpoint. Keep a distinct ID
    # for unregistered sites so existing onboarding and assignment keep working.
    resources[:] = [r for r in resources if not (r["id"].startswith("plan-site:")
                    and (r["detail"], r["id"].split(":", 1)[1]) in registered)]
    # The optional device tunnel routes dashboard HTTPS only. The worker
    # returned these peers for this issuer and uses their opaque IDs as file
    # names. No device addresses, recipient details or keys cross into sites.
    portal = packages.get("network-portal")
    if portal and any(a["label"] == "VPN URL" for a in portal["attributes"]):
        portal["attributes"].extend(
            dict(label="VPN profile", value="vpn-" + r["id"].split(":")[-1][:11] + ".conf")
            for r in resources if r["section"] == "vpn" and re.fullmatch("key:vpn:[a-f0-9]{64}", r["id"]))
    for row in resources:
        if not row["id"].startswith(("package:", "plan-site:", "site:")):
            continue
        labels = {a["label"] for a in row["attributes"]}
        if "Access state" not in labels and labels & {"Public URL", "VPN URL"}:
            mode = "Public" if "Public URL" in labels else "VPN only"
            if {"Public URL", "VPN URL"} <= labels:
                mode = "Public and VPN"
            row["attributes"].extend([dict(label="Access state", value="Configured"),
                                      dict(label="Reachability", value=mode)])
    # A Plan digest and the observed running image are independent facts.
    access = ACCESS_FIELDS | {"Planned " + field for field in ACCESS_FIELDS} | {"Access state"}
    for row in resources:
        kind, _, role = row["id"].partition(":")
        if kind == "mesh":
            role = next((a["value"] for a in row["attributes"] if a["label"] == "Package role"), None)
            linked = access
        elif kind == "managed":
            linked = access | {"Domain", "Zone", "Git repository", "Build context", "Commit"}
        else:
            continue
        if role in packages and row["network"] == packages[role]["network"]:
            row["attributes"].extend(attr for attr in packages[role]["attributes"] if attr["label"] in linked)


def menu_sections(resources, requested, unavailable):
    # Compute once over the entire authorized result so pagination cannot
    # change the navigation order or leak counts for other accounts.
    grouped = {}
    for row in resources:
        grouped.setdefault(row["section"], []).append(row)
    result = []
    for key, menu in menu_definitions().items():
        if key not in grouped and key not in requested:
            continue
        rows = [r for r in grouped.get(key, ()) if not r["id"].startswith("onboarding:")]
        if key in unavailable or (rows and all(not r["id"].startswith(("service:", "plan-site:")) and r["status"] in ("unknown", "offline") and
                                                not r["actions"] for r in rows)):
            state = "unavailable"
        else:
            state = "ready" if rows else "empty"
        result.append(dict(id=key, label=menu["label"], description=menu["description"], state=state,
                           empty=menu["unavailable"] if state == "unavailable" else menu["empty"]))
    return result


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


def traffic_items(targets, snapshot, networks, packages=()):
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
        if row.get("role") in packages:
            attributes.append(dict(label="Package role", value=row["role"]))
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


def page(snapshot, networks, resources, offset, warnings, requested=(), unavailable=()):
    require(len(resources) <= 2048 and len({r["id"] for r in resources}) == len(resources))
    if offset and offset >= len(resources):
        raise Conflict
    payload = dict(schema_version=1, sections=menu_sections(resources, requested, unavailable),
                   networks=networks, resources=[], warnings=warnings,
                   **{k: snapshot[k] for k in ("environment", "deployment", "term", "revision")})
    used = len(json.dumps(payload))
    require(used <= 64512)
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
        # Optional menu IDs pin an empty navigation entry. They are never used
        # for resource selection, action checks or KeyForge authorization.
        requested = identifiers(access.get("menus", [])) if networks else set()
        require(requested <= menu_definitions().keys())
        unavailable = set()
        site_networks = set(networks).intersection(identifiers(access.get("sites", [])))
        profiles = {}
        for name, commands in access.get("profiles", {}).items():
            spec = cfg["operations"]["profiles"][name]
            if spec["network"] in networks:
                enabled = identifiers(spec["commands"])
                profiles[name] = dict(spec, commands=sorted(identifiers(commands) & enabled))
        operations = dict(profiles=profiles, sites=sorted(site_networks),
                          dns=sorted(site_networks.intersection(identifiers(access.get('dns', [])))))
        snapshot = primary_snapshot(control)
        binding = (account, jti, snapshot["term"], ops.digest(cfg))
        # Keep the original file digest for reauthorization after the DNS lookup.
        if cfg.get("catalog", {}).get("version") == 1 and site_networks:
            installed = cfg["catalog"]["packages"]
            require(all(item["digest"] == cfg["packages"][role].rsplit("@", 1)[-1]
                        for role, item in installed.items()))
            cfg = dict(cfg, sites=dict(cfg["sites"], installed=installed,
                                       browse="internal" in networks and access.get("packages") is True))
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

        manages = ("internal" in networks and access.get("management") is True
                   and access.get("packages") is True)
        manages_mail = manages and access.get("mail") is True and "stalwart" in cfg.get("packages", {})
        # These are private state on the stock, single-owner Primary. Menu
        # presence, mesh traffic grants and management sockets confer no access.
        inventories = {}
        if ("internal" in networks and access.get("packages") is True
                and (access.get("servers") is True or access.get("storage") is True)
                and control.registry.config.get("owner_account") == account):
            if access.get("servers") is True:
                import dashboard_servers
                inventories["server"] = ("servers", dashboard_servers, {})
            if access.get("storage") is True:
                import dashboard_storage
                inventories["storage"] = ("storage", dashboard_storage, dict(catalog=cfg.get("catalog", {})))
        if op == "confirm":
            with self.lock:
                record = self.pending.get(msg["ticket"])
                if not record or record[1] != binding or time.monotonic() >= record[0]:
                    raise Conflict
                deadline, _, rid, command, state = self.pending.pop(msg["ticket"])
            audit(account, command, rid, "requested")
            try:
                if rid.startswith("mesh:"):
                    result = traffic(dict(action="confirm", ticket=state))
                    message = result["id"] + " · " + result["state"] + " · weight " + str(result["weight"])
                elif rid.startswith(("server:", "storage:")):
                    prefix = rid.partition(":")[0]
                    if prefix not in inventories or not command.startswith(prefix + "."):
                        raise PermissionError
                    _, module, options = inventories[prefix]
                    def check_owner():
                        if (time.monotonic() >= deadline or time.time() >= expiry
                                or control.registry.config.get("owner_account") != account
                                or primary_snapshot(control)["term"] != binding[2]
                                or ops.digest(private_json(self.path)) != binding[3]):
                            raise Conflict
                    with control.registry.lock:
                        check_owner()
                        message = module.confirm(control.registry, account, networks, state, check_owner, **options)
                elif rid.startswith(VPN_PREFIX):
                    if access.get("vpn") is not True or "internal" not in networks:
                        raise PermissionError
                    if command == "vpn.reserve" and rid == VPN_PREFIX + "new":
                        message = keys.vpn_reserve(account, jti, state)
                    elif command == "vpn.revoke":
                        message = keys.vpn_revoke(account, jti, rid)
                    else:
                        raise PermissionError
                elif rid.startswith("dns:"):
                    import dashboard_dns as dns
                    message = dns.confirm(operations, account, state, expiry)
                elif rid.startswith("build:"):
                    if not manages or time.time() >= expiry:
                        raise PermissionError
                    message = management(account, **state)
                elif rid.startswith(MAIL_PREFIX):
                    if not manages_mail or time.time() >= min(state["until"], expiry):
                        raise PermissionError
                    reply = mail_result(command, management(account, **state))
                    if (time.time() >= expiry or primary_snapshot(control)["term"] != binding[2]
                            or ops.digest(private_json(self.path)) != binding[3]):
                        raise Conflict
                    audit(account, command, rid, "accepted")
                    return reply
                elif rid.startswith("managed:"):
                    if not manages or time.time() >= expiry:
                        raise PermissionError
                    message = management(account, **state)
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
        vpn_issue = None
        resources = list(deployment_rows(cfg, access, networks, site_networks)) if op == "view" else []
        if "vpn" in requested and access.get("keys") is False:
            unavailable.add("certificates")
            if access.get("vpn") is not True or "internal" not in networks:
                unavailable.add("vpn")
                if "internal" in networks and access.get("packages") is True and not Path(keys.VPN_SOCKET).is_socket():
                    vpn_issue = "VPN setup required. Run python3 enable_vpn.py --check on the owner workstation."
                else:
                    vpn_issue = "This account has no VPN provisioning grant. Contact the network owner."
        rid = msg.get("id", "")
        for prefix, (section, module, options) in inventories.items():
            if rid and not rid.startswith(prefix + ":"):
                continue
            requested.add(section)
            try:
                with control.registry.lock:
                    inventory = list(module.view(control.registry, account, networks, **options))
                    require(len(inventory) <= 256 and all(item["section"] == section
                            and item["network"] == "internal" and item["id"].startswith(prefix + ":")
                            and ID.fullmatch(item["id"]) for item in inventory))
                    resources.extend(inventory)
            except (OSError, ValueError, KeyError, TypeError, ops.Conflict):
                if rid:
                    raise Conflict
                unavailable.add(section)
        if (not rid or rid.startswith(VPN_PREFIX)) and access.get("vpn") is True and "internal" in networks:
            requested.add("vpn")
            try:
                resources.extend(keys.vpn_view(account))
            except PermissionError:
                if rid:
                    raise
                unavailable.add("vpn")
                vpn_issue = "VPN access denied. Check the issuing account in the owner host policy."
            except (OSError, ValueError, KeyError, TypeError):
                if rid:
                    raise
                unavailable.add("vpn")
                warnings.append("WireGuard device management is unavailable.")
        if operations['dns'] and (not rid or rid.startswith('dns:')):
            import dashboard_dns as dns
            try:
                resources.extend(dns.view(operations,account))
            except (OSError,ValueError,TypeError,KeyError,PermissionError,ops.Conflict):
                if rid:
                    raise Conflict
                warnings.append("External DNS records unavailable. Check zone access and the DNS worker.")
        if manages and (not rid or rid.startswith("build:")):
            requested.add("services")
            try:
                builds=management(account,services='view')
                require(isinstance(builds,list) and len(builds)<=64)
                for build in builds:
                    require(build["section"]=="services" and ID.fullmatch(build["id"]) and build["id"].startswith("build:")
                            and build["network"] in networks)
                    ops.checked_projection(build)
                resources.extend(builds)
            except (OSError,ValueError,KeyError,TypeError,Conflict):
                if rid:
                    raise Conflict
                unavailable.add("services")
        mailboxes = {}
        if manages_mail and (not rid or rid.startswith(MAIL_PREFIX)):
            try:
                resources.extend(list(mail_rows(account, mailboxes)))
            except (OSError, ValueError, KeyError, TypeError, Conflict):
                if rid:
                    raise Conflict
                warnings.append("Mail controls unavailable. Check the owner worker and Stalwart connection.")
        revisions = {}
        if manages and not rid.startswith(MAIL_PREFIX) and (not rid or rid.startswith("managed:")):
            try:
                resources.extend(list(managed_rows(cfg, account, revisions)))
            except (OSError, ValueError, KeyError, Conflict):
                if rid:
                    raise Conflict
                warnings.append("Service controls unavailable. Check the owner management socket.")
        if not rid or rid.startswith("mesh:"):
            with control.registry.lock:
                snapshot = primary_snapshot(control)
                if snapshot["term"] != binding[2]:
                    raise Conflict
                visible = cfg.get("packages", {}) if "internal" in networks and access.get("packages") is True else {}
                resources.extend(traffic_items(traffic({"action": "list"})["targets"], snapshot, networks, visible))
        if not rid or rid.startswith("ops:"):
            resources.extend(ops.view(operations, account))
        if (not rid or rid.startswith("site:") or rid.startswith("onboarding:")) and site_networks:
            requested.add("sites")
            try:
                resources.extend(sites.view(cfg["sites"], site_networks))
            except (OSError, ValueError, KeyError):
                if rid:
                    raise
                unavailable.add("sites")
                warnings.append("The release store is unavailable.")
        if (not rid or rid.startswith("key:") and not rid.startswith(VPN_PREFIX)) and networks and access.get("keys") is True:
            requested.add("vpn")
            try:
                require(cfg["keys"])
                personal = [r for r in keys.view(cfg["keys"], account) if r["network"] in networks]
                if personal:
                    requested.add("certificates")
                resources.extend(personal)
            except (OSError, ValueError, KeyError):
                if rid:
                    raise
                unavailable.update(("vpn", "certificates"))
                warnings.append("KeyForge is unavailable.")
        if any(r["section"] == "vpn" and r["actions"] for r in resources):
            unavailable.discard("vpn")
        for row in resources:
            row["actions"] = [action for action in row["actions"] if declared(row, action)]
        if op == "view":
            service_links(resources)
            # Depth is presentational. Always authorize against the original
            # command and revalidate the complete submission on the Primary.
            for row in resources:
                for action in row["actions"]:
                    if action["id"]=="build.image":
                        action.update(depth='auto',steps=[
                            dict(label='Runtime', hint='Choose the service name and executable.',fields=['name','binary']),
                            dict(label='Content', hint='Mount approved packages. Include the package that supplies your binary.',fields=['packages','args']),
                            dict(label='Environment', hint='Only references are accepted. KeyForge secrets stay outside image layers.',fields=['env'])])
                        attrs={item['label']:item['value'] for item in row['attributes']}
                        fields={item['id']:item for item in action['fields']}
                        fields['args'].update(widget='arguments')
                        fields['packages'].update(widget='checklist',options=[s for s in attrs['Packages'].split(',') if s!='none'])
                        fields['env'].update(widget='references',bindings=json.loads(attrs['KeyForge']))
                    if row["id"].startswith(MAIL_PREFIX) and action["id"] in MAIL_MESSAGES:
                        action["depth"] = "auto"
                    if action["id"].startswith("dns.record.") and not action.get('danger'):
                        action["depth"]='auto'
                    if action["id"] in {"dns.zone", "gateway.propose", "fleet.assign"}:
                        action["depth"] = "intermediate"
                    elif action["id"] in {"dns.edit", "mail.user-quota", "site.publish", "backup.watch"}:
                        action["depth"] = "normal"
                    if action["id"].startswith("dns."):
                        for field in action["fields"]:
                            if field["id"] in {"ttl", "refresh", "retry", "expire", "minimum"} and field.get("value"):
                                field["depth"] = "advanced" if field["id"] != "ttl" else "intermediate"
            result = page(snapshot, exposed, resources, msg.get("cursor", 0), warnings, requested, unavailable)
            if vpn_issue:
                for section in result["sections"]:
                    if section["id"] == "vpn" and section["state"] == "unavailable":
                        section["empty"] = vpn_issue
            return result
        row = next((r for r in resources if r["id"] == rid), None)
        if row is None:
            raise Conflict
        command, fields = msg["command"], msg["inputs"]
        action = next((a for a in row["actions"] if a["id"] == command), None)
        if not action or bool(action.get("download")) != (op == "download"):
            raise PermissionError
        if (rid == VPN_PREFIX + "new" and command == "vpn.create" and "target" not in fields
                and any(f["id"] == "target" and not f["required"] for f in action["fields"])):
            fields = dict(fields, target="")  # Personal request from a pre-assignment portal.
        if rid == "server:new" and command == "server.add" and "fingerprint" not in fields:
            fields = dict(fields, fingerprint="")
        allowed_inputs(action, fields)
        if op == "download":
            if not rid.startswith("key:"):
                raise PermissionError
            audit(account, command, rid, "requested")
            if rid == VPN_PREFIX + "new" and command == "vpn.create":
                name, content = keys.vpn_create(account, jti, fields)
            elif rid.startswith(VPN_PREFIX) and command == "vpn.collect":
                name, content = keys.vpn_collect(account, jti, rid, fields)
            else:
                name, content = keys.download(cfg["keys"], account, rid, command, fields, jti)
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,112}\.(conf|pem)", name)
                    and 0 < len(content) <= 48000)
            audit(account, command, rid, "released")
            return dict(filename=name, data=base64.b64encode(content).decode())
        try:
            if rid.startswith(("server:", "storage:")):
                prefix = rid.partition(":")[0]
                if prefix not in inventories or not command.startswith(prefix + "."):
                    raise PermissionError
                _, module, options = inventories[prefix]
                with control.registry.lock:
                    preview, state = module.prepare(control.registry, account, networks, rid, command, fields, **options)
            elif rid.startswith("mesh:"):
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
            elif rid == VPN_PREFIX + "new" and command == "vpn.reserve":
                state = keys.vpn_inputs(fields)
                preview = ("Reserve " + state["device"] + " for " + state.get("target", "your account")
                           + ". The VPN is activated on pickup.")
            elif rid.startswith(VPN_PREFIX) and command == "vpn.revoke":
                owner = " · ".join(a["value"] for a in row["attributes"] if a["label"] in ("Account", "Email", "Account ID"))
                preview, state = "Revoke WireGuard profile " + row["name"] + " for " + owner, None
            elif rid.startswith("dns:"):
                import dashboard_dns as dns
                preview, state = dns.prepare(operations, account, rid, command, fields)
            elif rid.startswith("build:"):
                placement = rid.startswith("build:place:")
                if not manages or command != ("placement.apply" if placement else "build.image"):
                    raise PermissionError
                if placement:
                    cfg = {item["label"]: item["value"] for item in row["attributes"]}
                    destination = row["detail"] if fields["host"] == "auto" else fields["host"] + " · fleet"
                    preview = (row["name"] + " · " + row["network"] + " / " + cfg["environment"] + " / " +
                               cfg["deployment"] + " · " + cfg["package"] + " " + cfg["version"] +
                               " · SHA256 " + cfg["sha256"] + " · " + destination)
                else:
                    preview = "Build "+fields["name"]+" with "+row["name"]+" on "+networks[row["network"]]["label"]+"."
                state = dict(rid=rid,action=command,fields=fields,until=min(time.time()+30,expiry))
            elif rid.startswith(MAIL_PREFIX):
                domain = rid[len(MAIL_PREFIX):]
                revision, users = mailboxes[domain]
                target = domain
                if fields:
                    name = fields.get("name", fields.get("user"))
                    if not mailbox_name(name) or (command == "mail.user-create" and name in users):
                        raise BadInput
                    target = name + "@" + domain
                preview = action["label"] + " · " + target
                state = dict(mail="apply", domain=domain, revision=revision, action=command,
                             fields=dict(fields), until=min(time.time()+30, expiry))
            elif rid.startswith("managed:"):
                role = rid.split(":")[-1]
                if command.startswith("forge.") and "alias" in fields and not re.fullmatch("[a-z][a-z0-9-]{0,30}",fields["alias"]):
                    raise BadInput
                preview = action["label"] + " · " + role
                for field in action["fields"]:
                    preview += " · " + field["label"] + " " + fields[field["id"]]
                if command.startswith("forge."):
                    preview += " · Running APP_KEY stays unchanged."
                if command == 'rotation.run':
                    if fields.get('backup') != 'On':
                        raise BadInput
                    preview = 'Pause Auth, re-encrypt stored records and activate ' + next(a['value'] for a in row['attributes'] if a['label']=='Staged version') + '. Users may need to sign in again.'
                state = dict(role=role, action=command, fields=fields,
                             revision=revisions[role], until=min(time.time()+30, expiry))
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
