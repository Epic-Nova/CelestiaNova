"""Fleet wire format. No shell, filesystem paths or arbitrary destinations on the wire."""
import hashlib
from contextlib import nullcontext
import http.client
import json
import os
import stat
from pathlib import Path
import re
import ssl
import time
from urllib.parse import urlsplit

WINDOWS = {"immediate": 0, "1m": 60, "5m": 300, "10m": 600, "30m": 1800, "1h": 3600}
ACTIONS = {"assign", "reconcile", "status", "retire"}
MAX_BATCH = 128
LIMIT = 1024 * 1024
SOURCES = ("PackageServer", "CDN", "GitHub")


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", value):
        raise ValueError("Invalid fleet identifier")
    return value


def check_job(job):
    action = job["action"]
    if action not in ACTIONS or job.get("priority", "immediate") not in WINDOWS:
        raise ValueError("Unknown action or priority")
    name(job["host"])
    name(job["role"])
    fields = {"action", "host", "role", "priority"}
    if action in ("assign", "reconcile"):
        fields.add("expectedTarget")
        if "expectedTarget" in job and not re.fullmatch("[0-9a-f]{64}", job["expectedTarget"]):
            raise ValueError("Invalid placement constraint")
    if action == "reconcile":
        fields.update(("DownloadType", "target"))
        if "target" in job and not re.fullmatch("[0-9a-f]{64}", job["target"]):
            raise ValueError("Invalid deployment target")
        if job.get("DownloadType", "PackageServer") not in SOURCES:
            raise ValueError("Invalid update source")
    if action == "retire":
        fields.add("old")
        if not re.fullmatch("[0-9a-f]{32}", job["old"]):
            raise ValueError("Invalid historical service instance")
    if set(job) - fields:
        raise ValueError("Unexpected action parameters")
    return job


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def secret(path):
    value = Path(path).read_text(encoding="utf-8").strip()
    if len(value) < 32 or not value.isprintable():
        raise ValueError("Invalid token file")
    return value


def call(cfg, origin, path, body=None, token=None, mutual=False, target=None, timeout=30,
         bearer=None, github=False, signed_redirect=False):
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or url.path not in ("", "/")):
        raise ValueError("Expected HTTPS origin")
    ctx = ssl.create_default_context(cafile=None if github or signed_redirect else cfg["ca_file"])
    if mutual:
        ctx.load_cert_chain(cfg.get("client_cert", cfg["cert"]), cfg.get("client_key", cfg["key"]))
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + secret(token)
    if bearer is not None:
        if not isinstance(bearer, str) or not bearer.isascii() or not bearer.isprintable() or not bearer:
            raise ValueError("Invalid download credential")
        headers["Authorization"] = "Bearer " + bearer
    if github:
        headers.update({"Accept": "application/octet-stream", "User-Agent": "CelestiaNova-Fleet/1"})
    conn = http.client.HTTPSConnection(url.hostname, url.port, context=ctx, timeout=timeout)
    try:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body).encode(), headers)
        res = conn.getresponse()
        if github and res.status == 302:
            redirect = urlsplit(res.getheader("Location", ""))
            if (redirect.scheme != "https" or redirect.hostname != "release-assets.githubusercontent.com"
                    or redirect.port not in (443, None) or redirect.username is not None or not redirect.query):
                raise ValueError("Unexpected release asset redirect")
            return call(cfg, "https://release-assets.githubusercontent.com", redirect.path + "?" + redirect.query,
                        target=target, timeout=timeout, signed_redirect=True)
        if res.status != 200:
            raise RuntimeError(f"Fleet request failed with HTTP {res.status}")
        if target:
            size = int(res.getheader("Content-Length", "0"))
            if not 0 < size <= 512 * LIMIT:
                raise ValueError("Invalid release length")
            with (target.open("xb") if isinstance(target, Path) else nullcontext(target)) as file:
                while size:
                    chunk = res.read(min(size, LIMIT))
                    if not chunk:
                        raise ValueError("Truncated release")
                    size -= file.write(chunk)
            return
        data = res.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Response too large")
        return json.loads(data)
    finally:
        conn.close()


def local_lease(path):
    if not Path(path).is_absolute():
        raise ValueError("Lease file must be absolute")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(fd)
        if (st.st_uid != os.geteuid() or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > 4096):
            raise PermissionError("Untrusted lease file")
        data = json.loads(source.read(4097))
    if type(data["expires_at"]) is not int:
        raise ValueError("Invalid lease expiry")
    return data


def elected(cfg):
    if "lease_file" in cfg:
        value = local_lease(cfg["lease_file"])
    else:
        from fleet_secrets import authorization
        value = call(cfg, cfg["auth_origin"], "/api/v1/celestia-instances/election",
                     timeout=8, **authorization(cfg, "election", "reader_bearer_file"))["election"]
    if (not value or type(value["term"]) is not int or value["term"] < 1
            or value["expires_at"] <= time.time() or value["primary"] not in cfg["primaries"]):
        raise RuntimeError("No current, enrolled primary")
    return value["primary"], value["term"]


def submit(cfg, jobs, chained=True):
    if not 1 <= len(jobs) <= MAX_BATCH:
        raise ValueError("Batch size out of bounds")
    primary, term = elected(cfg)
    return call(cfg, cfg["primaries"][primary], "/batch",
                {"term": term, "chained": chained, "jobs": [check_job(j) for j in jobs]},
                mutual=True, timeout=300)
