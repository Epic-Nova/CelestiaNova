"""Storage source directory for the owner Primary.

Source references are logical names in the installed catalog. This module has
no filesystem browser, outbound network access, package reader or credentials.
"""
import os
import re
import secrets

from dashboard_ops import Conflict, digest
from server_registry import private_json, require, write_json

MAX_SOURCES = 64
KINDS = {"git": "Git", "package": "Package", "cdn": "CDN"}
SOURCE = re.compile(r"(?:(?:git|package):[a-z0-9][a-z0-9-]{0,62}|cdn:public)")
IDENTIFIER = re.compile(r"storage:[0-9a-f]{24}")


def approved_sources(catalog):
    if catalog.get("version") != 1:
        return {}
    sources = {}
    packages = catalog["packages"]
    require(isinstance(packages, dict) and len(packages) <= 256)
    for role, src in sorted(packages.items()):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", role) or not re.fullmatch(r"sha256:[a-f0-9]{64}", src["digest"]):
            continue
        sources["package:" + role] = {"Image ID": src["digest"]}
        if (role not in ("network-portal", "stalwart")
                and re.fullmatch(r"https://github\.com/[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+\.git", src.get("repository", ""))
                and re.fullmatch(r"[a-f0-9]{40}", src.get("ref", ""))
                and 0 < len(src.get("context", "")) <= 256
                and (src["context"] == "." or all(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", part)
                                                for part in src["context"].split("/")))):
            sources["git:" + role] = {"Git repository": src["repository"], "Commit": src["ref"], "Build context": src["context"]}
    policy = catalog.get("service_access", {}).get("cdn", {})
    if ("package:cdn" in sources and policy.get("tested") is True and policy.get("state") == "configured"
            and policy.get("public_urls") == ["https://cdn.epicnova.net"] and policy.get("delivery_access") == "public"):
        sources["cdn:public"] = {"Public URL": "https://cdn.epicnova.net"}
    return sources


def valid_name(value):
    return isinstance(value, str) and 1 <= len(value) <= 64 and value == value.strip() and value.isprintable()


def scope(registry):
    return {k: registry.config[k] for k in ("owner_account", "environment", "deployment")}


def load(registry, account, networks):
    if not account or registry.config.get("owner_account") != account or "internal" not in networks:
        raise PermissionError
    path = registry.directory / "storage-sources.json"
    if not os.path.lexists(path):
        return path, {}
    doc = private_json(path)
    require(doc["version"] == 1 and doc["scope"] == scope(registry))
    entries = doc["entries"]
    require(isinstance(entries, dict) and len(entries) <= MAX_SOURCES)
    for key, entry in entries.items():
        require(IDENTIFIER.fullmatch(key) and set(entry) == {"name", "source"} and valid_name(entry["name"])
                and SOURCE.fullmatch(entry["source"]))
    return path, entries


def view(registry, account, networks, *, catalog):
    _, entries = load(registry, account, networks)
    sources = approved_sources(catalog)
    options = sorted(set(sources) - {v["source"] for v in entries.values()})
    rows = []
    if options and len(entries) < MAX_SOURCES:
        fields = [dict(id="name", label="Source name", type="text", max=64, required=True),
                  dict(id="source", label="Approved source", type="select", options=options, required=True)]
        rows.append(dict(id="storage:new", name="Add source", section="storage", network="internal",
                         kind="Source catalog", detail="Save a shortcut to an approved source.", status="unknown",
                         attributes=[], actions=[dict(id="storage.add", label="Add source", fields=fields)]))
    for key, entry in sorted(entries.items(), key=lambda item: item[1]["name"].casefold()):
        ref = entry["source"]
        kind = KINDS[ref.partition(":")[0]]
        values = {"Name": entry["name"], "Source": ref, "Kind": kind, **sources.get(ref, {})}
        rows.append(dict(id=key, name=entry["name"], section="storage", network="internal",
                         kind=kind, status="unknown" if ref in sources else "degraded",
                         detail="Linked to the installed catalog." if ref in sources else "Source no longer installed.",
                         attributes=[dict(label=k, value=v) for k, v in values.items()],
                         actions=[dict(id="storage.remove", label="Remove source", danger=True, fields=[])]))
    return rows


def prepare(registry, account, networks, rid, command, fields, *, catalog):
    _, entries = load(registry, account, networks)
    source = None
    if command == "storage.add" and rid == "storage:new":
        require(set(fields) == {"name", "source"} and valid_name(fields["name"]) and SOURCE.fullmatch(fields["source"]))
        source = approved_sources(catalog).get(fields["source"])
        if (not source or len(entries) >= MAX_SOURCES or any(
                entry["name"].casefold() == fields["name"].casefold() or entry["source"] == fields["source"]
                for entry in entries.values())):
            raise Conflict
        preview = f"Link {fields['name']} to {fields['source']} in the Storage explorer. Access permissions stay unchanged."
    elif command == "storage.remove" and rid in entries and fields == {}:
        preview = f"Remove the shortcut {entries[rid]['name']} from Storage. Keep the original data."
    else:
        raise Conflict
    return preview, dict(rid=rid, command=command, fields=dict(fields), revision=digest([scope(registry), entries, source]))


def confirm(registry, account, networks, state, still_authorized, *, catalog):
    # The caller holds the registry lock and consumes the ticket exactly once.
    _, current = prepare(registry, account, networks, state["rid"], state["command"], state["fields"], catalog=catalog)
    if current != state:
        raise Conflict
    path, entries = load(registry, account, networks)
    if state["command"] == "storage.add":
        entries["storage:" + secrets.token_hex(12)] = state["fields"]
        message = "Source added."
    else:
        del entries[state["rid"]]
        message = "Source removed. Original data retained."
    still_authorized()
    write_json(path, dict(version=1, scope=scope(registry), entries=entries))
    return message
