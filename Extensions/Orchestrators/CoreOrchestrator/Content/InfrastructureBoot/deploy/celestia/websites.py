"""Operator-owned website declarations for the Celestia service inventory."""

import json
import pathlib
import re
from urllib.parse import urlsplit

SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PATH = re.compile(r"/[A-Za-z0-9._/-]{0,127}")
SCOPES = {"production": {"release", "beta", "alpha"}, "staging": {"release", "beta", "alpha", "testing"},
          "development": {"release", "beta", "alpha", "testing"}}
LIMIT = 64 * 1024


def read_document(path):
    with pathlib.Path(path).open("rb") as source:
        data = source.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Website inventory exceeds the size limit")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Expected an inventory object")
    return result


def origin(value, *, local=False, private=False):
    if not isinstance(value, str) or len(value) > 240 or not re.fullmatch(r"https?://[a-z0-9.-]+(?::[0-9]{1,5})?", value):
        raise ValueError("Invalid website origin")
    url = urlsplit(value)
    labels = url.hostname.split(".")
    if not all(SLUG.fullmatch(label) for label in labels) or url.port == 0:
        raise ValueError("Invalid website host or port")
    if url.scheme == "http" and not (local and url.hostname == "127.0.0.1" and url.port
                                     or private and len(labels) == 1 and url.hostname != "localhost" and url.port):
        raise ValueError("Website endpoints require HTTPS outside local development")
    if url.scheme == "https" and len(labels) < 2:
        raise ValueError("Website HTTPS endpoints need a fully qualified host")
    return url


def website(entry):
    fields = {"service", "id", "name", "host_id", "probe", "environment", "deployment",
              "public_origin", "health_origin", "health_path", "dependencies"}
    if not isinstance(entry, dict) or set(entry) != fields or entry["probe"] != "website":
        raise ValueError("Invalid website declaration")
    if any(not isinstance(entry[key], str) or not SLUG.fullmatch(entry[key]) for key in ("service", "id", "host_id")):
        raise ValueError("Invalid website identifier")
    if not entry["service"].startswith("website-") or entry["service"] == "website-":
        raise ValueError("Website services use the website- namespace")
    name = entry["name"]
    if not isinstance(name, str) or not 0 < len(name.encode("utf-8")) <= 96 or any(ord(c) < 32 or ord(c) == 127 for c in name) or "://" in name:
        raise ValueError("Invalid website display name")
    env, deployment = entry["environment"], entry["deployment"]
    if not isinstance(env, str) or env not in SCOPES or not isinstance(deployment, str) or deployment not in SCOPES[env]:
        raise ValueError("Invalid website environment or deployment")
    public = origin(entry["public_origin"], local=env == "development")
    target = origin(entry["health_origin"], private=env == "development")
    path = entry["health_path"]
    if not isinstance(path, str) or not PATH.fullmatch(path) or "//" in path or any(part in {".", ".."} for part in path.split("/")):
        raise ValueError("Invalid website health path")
    depends = entry["dependencies"]
    if not isinstance(depends, list) or len(depends) > 16 or any(not isinstance(dep, str) or not SLUG.fullmatch(dep) for dep in depends):
        raise ValueError("Invalid website dependencies")
    if entry["service"] in depends or len(depends) != len(set(depends)):
        raise ValueError("Duplicate or self-referencing website dependency")
    return public, target, path
