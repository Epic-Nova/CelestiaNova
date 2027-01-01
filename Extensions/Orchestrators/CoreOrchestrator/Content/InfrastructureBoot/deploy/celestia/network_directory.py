"""Read the current Primary's private roster. The caller never supplies a gateway."""
import os
from pathlib import Path
import re
import time

from server_registry import private_json, require

ADMIN = "com.epicnova.roles.network-administrator"
ID = re.compile("[a-z][a-z0-9-]{0,46}")
GATEWAY = re.compile(r"https://(?:auth\.api\.epicnova\.net|[a-z][a-z0-9-]{0,46}\.network\.epicnova\.net)")
CLAIM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,167}")
PUBLIC = ("id", "name", "party", "environment", "deployment", "shard", "gateway")


def validate(doc):
    require(set(doc) == {"schema", "local", "networks"} and doc["schema"] == 2)
    require(isinstance(doc["networks"], list) and 1 <= len(doc["networks"]) <= 48)
    gateways, rows = set(), {}
    for entry in doc["networks"]:
        require(isinstance(entry, dict) and set(entry) == set(PUBLIC) | {"permissions"})
        require(all(isinstance(entry[k], str) for k in PUBLIC))
        key, origin = entry["id"], entry["gateway"]
        require(ID.fullmatch(key) and key not in rows and GATEWAY.fullmatch(origin) and origin not in gateways)
        name = entry["name"]
        require(name.isprintable() and name == name.strip() and 1 <= len(name) <= 68)
        require(entry["party"] in ("internal", "first", "second", "third")
                and entry["environment"] in ("development", "staging", "production")
                and entry["deployment"] in ("testing", "alpha", "beta", "release")
                and re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,95}", entry["shard"]))
        permissions = entry["permissions"]
        require(isinstance(permissions, list) and len(permissions) <= 32
                and all(isinstance(p, str) and CLAIM.fullmatch(p) for p in permissions)
                and len(set(permissions)) == len(permissions))
        rows[key] = entry
        gateways.add(origin)
    require(isinstance(doc["local"], str) and doc["local"] in rows)
    return rows


def directory(config, registry, claims, probe):
    # The roster remains a read-only mount. A failed parse never broadens access.
    path = Path(config["listener"]["cert"]).with_name("network-directory.json")
    snapshot = registry.snapshot(primary=True)
    env, dep = snapshot["environment"], snapshot["deployment"]
    if os.path.lexists(path):
        doc = private_json(path, limit=65536)
    else:
        doc = dict(schema=2, local="owner", networks=[dict(id="owner", name="Epic Nova", party="first",
                   environment=env, deployment=dep, shard="infra.auth-api",
                   gateway="https://auth.api.epicnova.net", permissions=[])])
    rows = validate(doc)
    local = rows[doc["local"]]
    require((local["environment"], local["deployment"]) == (env, dep))
    roles, permissions = claims["Roles"], set(claims["Permissions"])

    def allowed(row):
        if ADMIN in roles:
            return True
        if row["id"] == doc["local"] and not probe:
            return True
        needed = {"com.epicnova.permissions.environments." + row["environment"],
                  "com.epicnova.permissions.deployments." + row["deployment"],
                  "com.epicnova.permissions.shards." + row["shard"]}
        # An empty remote policy is admin-only. No implicit access to a partner.
        return bool(row["permissions"]) and needed.union(row["permissions"]) <= permissions

    if time.time() >= claims["exp"]:
        raise PermissionError
    if probe:
        # Only the destination Primary may confirm a scoped session.
        if (not allowed(local) or not claims.get("parent_jti") or
                any(claims.get(k) != local[field] for k, field in (
                    ("Environment","environment"), ("Deployment","deployment"), ("Shard","shard"),
                    ("Network","id")))):
            raise PermissionError
        return dict(schema=2, active={k: local[k] for k in PUBLIC})
    if "parent_jti" in claims:
        raise PermissionError
    return dict(schema=2, local=doc["local"], networks=[
        {key: row[key] for key in PUBLIC} for row in rows.values() if allowed(row)])
