"""Private KeyForge adapter and isolated owner device provisioning client.

The Primary supplies the authenticated account and JTI. Never persist or log the
input dictionary, the step-up response or the returned bytes in dashboard state.
"""
import base64
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import struct
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
_FILE = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\.(conf|pem)")
_PEM = re.compile(rb"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\r?\n?")
_LIMIT = 32768
_ENV = {"PATH": "/usr/bin:/bin"}


def _require(ok):
    if not ok:
        raise ValueError("Invalid KeyForge configuration or response")


def _identifier(name):
    _require(isinstance(name, str) and _ID.fullmatch(name))
    return name


def _directory(value):
    path = Path(value)
    st = path.lstat()
    _require(path.is_absolute() and path.resolve(strict=True) == path and stat.S_ISDIR(st.st_mode)
             and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
    return path


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        _require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
                 and stat.S_IMODE(st.st_mode) == 0o600 and 0 < st.st_size <= _LIMIT)
        data = stream.read(_LIMIT + 1)
        _require(len(data) == st.st_size)
        return data


def _certificate(data, fingerprint=None):
    """No private key, trailing metadata, or unapproved trust anchor."""
    parts = _PEM.findall(data)
    _require(parts and b"".join(parts) == data)
    if fingerprint is not None:
        _require(len(parts) == 1)
        der = ssl.PEM_cert_to_DER_cert(data.decode("ascii"))
        _require(hashlib.sha256(der).hexdigest() == fingerprint)
    return data


def _item(account, context, name, kind, detail, attributes, ready):
    # Bind the opaque selection to the account, device and policy generation.
    # No filesystem name, envelope, peer key, issuer credential or JWT in views.
    raw = json.dumps([account, context], sort_keys=True, separators=(",", ":")).encode()
    identifier = "key:" + hashlib.sha256(raw).hexdigest()
    protected = context["kind"] != "root"
    vpn = context["kind"] == "wireguard"
    fields = [{"id": "otp", "label": "Two-factor code", "type": "secret", "required": True}] if protected else []
    action = {"id": "download", "label": "Download .conf" if vpn else "Download PEM",
              "fields": fields, "download": True}
    return dict(id=identifier, section="vpn" if vpn else "certificates", network=context["network"],
                name=name, kind=kind, status="healthy" if ready else "offline", detail=detail,
                attributes=[{"label": label, "value": str(value)} for label, value in attributes],
                actions=[action] if ready else []), context


def _catalog(config, account):
    from server_registry import private_json
    _identifier(account)
    if not config:
        return
    root = _directory(config["root"])
    policy = private_json(root / "policy.json")
    memberships = {}
    for network, members in policy["networks"].items():
        roles = members.get(account, [])
        _require(isinstance(roles, list))
        if roles:
            memberships[_identifier(network)] = {_identifier(role) for role in roles}
    for network, fingerprint in config.get("roots", {}).items():
        if network not in memberships:
            continue
        _require(re.fullmatch("[a-f0-9]{64}", fingerprint))
        context = dict(kind="root", network=network, fingerprint=fingerprint)
        try:
            _read_root(config, fingerprint)
            ready = True
        except (OSError, ValueError):
            ready = False
        yield _item(account, context, "Internal root CA", "Trust anchor", network,
                    [("SHA-256", fingerprint), ("Format", "Public PEM")], ready)
    if "step_up" not in config:
        return
    index = None
    for resource, item in policy["resources"].items():
        roles = memberships.get(item["network"])
        if not roles or item.get("enabled") is not True:
            continue
        revision = item["revision"]
        _require(type(revision) is int and revision > 0)
        context = dict(network=item["network"], resource=_identifier(resource), revision=revision, kind=item["kind"])
        if item["kind"] == "server-certificate" and "network-admin" in roles:
            target = item["target"]
            _require(re.fullmatch(r"(internal|public)/[a-zA-Z0-9.-]{1,253}", target))
            if index is None:
                index = private_json(_directory(config["pki"]) / "index.json")
            issuance = item["issuance"]
            ready = (index["active"].get(target) == issuance and issuance not in index["revoked"])
            yield _item(account, dict(context, role="network-admin", issuance=issuance),
                        target.split("/", 1)[1], "Server certificate", target,
                        [("Access", "Network administrator · 2FA"), ("Revision", revision)], ready)
        if item["kind"] != "wireguard":
            continue
        _require(isinstance(item["roles"], list))
        allowed = sorted(roles.intersection(item["roles"]))
        if not allowed:
            continue
        for device, profile in item["profiles"].get(account, {}).items():
            if profile.get("enabled") is not True:
                continue
            _identifier(device)
            _require(re.fullmatch("[A-Za-z0-9+/]{43}=", profile["clientPublicKey"]))
            # Same canonical metadata as ProtectedDownload.cpp. The CLI alone
            # opens the envelope, validates the profile and consumes the grant.
            aad = ["keyforge-download-v1", resource, item["network"], revision, account, device, profile]
            digest = hashlib.sha256(json.dumps(aad, separators=(",", ":"), sort_keys=True,
                                               ensure_ascii=False).encode()).hexdigest()
            ready = (root / "envelopes" / (digest + ".json")).is_file()
            yield _item(account, dict(context, device=device, role=allowed[0], clientPublicKey=profile["clientPublicKey"]),
                        resource + " · " + device, "WireGuard", profile["endpoint"],
                        [("Device", device), ("Address", profile["address"]), ("Revision", revision),
                         ("Access", "Personal · 2FA")], ready)


def _read_root(config, fingerprint):
    authority = _directory(_directory(config["pki"]) / "authority")
    return _certificate(_read(authority / "ca.pem"), fingerprint)


def view(config, account):
    try:
        if config and "socket" in config:
            return _rpc(config, {"account": account})["items"]
        return [item for item, _ in _catalog(config, account)]
    except (OSError, KeyError, TypeError, AttributeError, RecursionError, ValueError):
        raise ValueError("KeyForge catalog unavailable") from None


def _issue(settings, request):
    """Isolated process, pinned service address, no redirects and no TLS downgrade."""
    url = urlsplit(settings["url"])
    _require(url.scheme == "https" and url.hostname and not url.username and not url.password
             and not url.query and not url.fragment and url.path.startswith("/"))
    tls = ssl.create_default_context(cafile=settings["ca"])
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(settings["cert"], settings["key"], password=lambda: b"")
    conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=0.8, context=tls)
    try:
        conn.request("POST", url.path, json.dumps(request).encode(), {"Content-Type": "application/json",
                                                                   "Cache-Control": "no-store"})
        response = conn.getresponse()
        if response.status in (400, 401, 403, 409, 429):
            raise PermissionError
        _require(response.status == 200 and response.headers.get_content_type() == "application/json")
        raw = response.read(8193)
        _require(len(raw) <= 8192)
        grant = json.loads(raw)["grant"]
        _require(isinstance(grant, str) and len(grant) <= 7000
                 and re.fullmatch(r"[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+", grant))
        return grant
    finally:
        conn.close()


def _step_up(settings, request):
    # Bound DNS, TLS and slow response bodies together. Neither OTP nor signed
    # grant is passed as a process argument, environment setting or filename.
    child = subprocess.run([sys.executable, "-IB", str(Path(__file__).resolve()), "--issuer"],
                           input=json.dumps([settings, request]).encode(), env=_ENV, timeout=1.0,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if child.returncode == 2:
        raise PermissionError
    _require(child.returncode == 0 and child.stdout)
    return child.stdout.decode("ascii")


def _release(config, root, outbox, claim, vpn, deadline):
    runtime = Path(config["runtime"])
    _require(runtime.is_absolute() and runtime.resolve(strict=True) == runtime)
    with tempfile.TemporaryDirectory(dir=root, prefix=".request-") as work:
        request = Path(work) / "redeem.json"
        with open(request, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as dst:
            dst.write(json.dumps(claim).encode())
        env = dict(_ENV, HOME=work, CELESTIA_LOG_DIRECTORY=work + "/logs", CELESTIA_RUNTIME_ROOT=work + "/content",
                   LD_LIBRARY_PATH=f"{runtime}/Binaries:{runtime}/lib", KEYFORGE_DOWNLOAD_ROOT=str(root),
                   KEYFORGE_PKI_ROOT=str(_directory(config["pki"])), CREDENTIALS_DIRECTORY=config["credentials"])
        proc = subprocess.run([runtime / "bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
                               "--status-file", work + "/result", "--keyforge-download", request], cwd=runtime,
                              env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=deadline - time.monotonic(), umask=0o077)
        if proc.returncode:
            raise PermissionError
        result, = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith(b"{")]
        ext = ".conf" if vpn else ".pem"
        _require(result["status"] == "released" and _FILE.fullmatch(result["file"])
                 and result["file"].endswith(ext))
        name = result["downloadName"]
        _require(re.fullmatch(r"vpn-[0-9a-f]{10}\.conf", name) if vpn else name == "server.pem")
        raw = _read(outbox / result["file"])
        if vpn:
            _require(raw.lstrip(b"\r\n").startswith(b"[Interface]") and len(raw) <= 16384)
            return name, raw
        return name, _certificate(raw)


def download(config, account, id, command, inputs, jti):
    """Only call after rechecking the operator and target-network authorization."""
    deadline = time.monotonic() + 2.85
    try:
        _identifier(jti)
        if "socket" in config:
            request = dict(account=account, id=id, command=command, inputs=inputs, jti=jti)
            result = _rpc(config, request)
            return result["filename"], base64.b64decode(result["data"], validate=True)
        selection = next(((item, context) for item, context in _catalog(config, account) if item["id"] == id), None)
        if not selection or command != "download" or not selection[0]["actions"] or not isinstance(inputs, dict):
            raise PermissionError
        context = selection[1]
        if context["kind"] == "root":
            if inputs:
                raise PermissionError
            return "root-ca.pem", _read_root(config, context["fingerprint"])
        if set(inputs) != {"otp"} or not isinstance(inputs["otp"], str) or not re.fullmatch("[0-9]{6}", inputs["otp"]):
            raise PermissionError
        root = _directory(config["root"])
        # One dedicated issuer/outbox per network. Reject concurrent transfers
        # before consuming a code, including across worker processes.
        with open(root / ".dashboard.lock", "ab", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW, 0o600)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (root / "outbox").mkdir(mode=0o700, exist_ok=True)
            outbox = _directory(root / "outbox")
            _require(not any(outbox.iterdir()))
            grant = _step_up(config["step_up"], dict(context, account=account, session=jti, otp=inputs["otp"]))
            claim = dict(account=account, session=jti, resource=context["resource"], grant=grant)
            if "device" in context:
                claim["device"] = context["device"]
            try:
                name, data = _release(config, root, outbox, claim, "device" in context, deadline)
                # KeyForge names identify the service, not the assigned device.
                # wg-quick derives an interface name with a 15-character limit.
                suffix = id.removeprefix("key:")[:11]
                return ("vpn-" + suffix + ".conf" if name.endswith(".conf") else "server-" + suffix + ".pem"), data
            finally:
                # A child killed after writing but before responding can leave
                # an unclaimed file. This private outbox must have a sole writer.
                for path in outbox.iterdir():
                    if _FILE.fullmatch(path.name) or re.fullmatch(r"\.write-[A-Za-z0-9]{6}", path.name):
                        path.unlink(missing_ok=True)
    except PermissionError:
        raise PermissionError("KeyForge download denied") from None
    except (OSError, KeyError, TypeError, AttributeError, RecursionError, ValueError, subprocess.SubprocessError):
        raise ValueError("KeyForge release unavailable") from None


def _peer(connection):
    creds = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
    return struct.unpack("iII", creds)[1]


VPN_SOCKET = "/run/secrets/vpn.sock"
VPN_PREFIX = "key:vpn:"


def _vpn_request(account, **fields):
    # A separate, systemd-owned socket. Never accept a path, UID or routing
    # policy from an operator request. Keep the KeyForge worker UID non-root.
    return _rpc(dict(socket=VPN_SOCKET, uid=0), dict(account=_identifier(account), **fields), vpn=True)


def vpn_view(account):
    result = _vpn_request(account)
    rows = []
    for item in result["devices"]:
        device = _identifier(item["device"])
        _require(re.fullmatch("[a-f0-9]{64}", item["id"]))
        target = item.get("target")
        attrs = [dict(label="Account", value="My account"), dict(label="Account ID", value=account)]
        if target is not None:
            _require(set(target) == {"id", "name", "email"}
                     and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", target["id"])
                     and target["email"].isprintable() and 0 < len(target["email"].encode()) <= 254
                     and target["name"].isprintable() and len(target["name"].encode()) <= 96)
            attrs = [dict(label="Account", value=target["name"] or "Nova ID"),
                     dict(label="Email", value=target["email"]), dict(label="Account ID", value=target["id"])]
        pending = item.get("pending") is True
        personal = target is None or target["id"] == account
        actions = [dict(id="vpn.revoke", label="Cancel profile" if pending else "Revoke device", danger=True, fields=[])]
        if pending and personal:
            actions.insert(0, dict(id="vpn.collect", label="Download .conf", download=True, fields=[
                dict(id="otp", label="Fresh Nova ID authenticator code", type="secret", required=True)]))
        delivery = "Issued once · revoke to replace"
        if pending:
            delivery = "Ready here or in NovaVerse" if personal else "Ready in the recipient’s NovaVerse Team Dashboard"
        rows.append(dict(id=VPN_PREFIX + item["id"], section="vpn", network="internal",
                         name=device, kind="WireGuard", status="healthy",
                         detail="Awaiting pickup · no active tunnel" if pending else "Dashboard HTTPS and VPN DNS",
                         attributes=[*attrs, dict(label="Address", value=item["address"]),
                                     dict(label="Delivery", value="Pending" if pending else "Issued"),
                                     dict(label="Download", value=delivery)], actions=actions))
    if result["available"] is True:
        action = dict(id="vpn.create", label="Create and download .conf", download=True, fields=[
            dict(id="device", label="Device name (letters, digits, - or _)", type="text", required=True, max=32),
            dict(id="otp", label="Fresh Nova ID authenticator code", type="secret", required=True)])
        if result.get("assignment") is True:
            action["fields"].insert(1, dict(id="target", label="Account email or UUID (blank for yourself)",
                                             type="text", required=False, max=254))
        actions = [action]
        if result.get("reservation") is True:
            actions.append(dict(id="vpn.reserve", label="Create profile", fields=[f.copy() for f in action["fields"]]))
        rows.insert(0, dict(id=VPN_PREFIX + "new", section="vpn", network="internal", status="healthy",
                            kind="WireGuard", name="New VPN profile",
                            detail="One download per device.",
                            attributes=[dict(label="Access", value="Dashboard HTTPS and VPN DNS")], actions=actions))
    return rows


def vpn_inputs(inputs):
    if (set(inputs) - {"target"} != {"device", "otp"} or not re.fullmatch("[a-zA-Z0-9_-]{1,32}", inputs["device"])
            or not re.fullmatch("[0-9]{6}", inputs["otp"])):
        raise PermissionError
    target = inputs.get("target", "")
    if not isinstance(target, str) or not target.isprintable() or len(target.encode()) > 254 or re.search(r"\s", target):
        raise PermissionError
    fields = dict(device=inputs["device"], otp=inputs["otp"])
    if target:
        fields["target"] = target
    return fields


def vpn_reserve(account, jti, fields):
    reply = _vpn_request(account, jti=_identifier(jti), command="vpn.reserve", **vpn_inputs(fields))
    _require(reply == {"reserved": True})
    return ("Profile created. The recipient can download it in NovaVerse → Team Dashboard → Network access."
            if fields.get("target") else "Profile created. Choose Download .conf here or get the profile in NovaVerse.")


def vpn_create(account, jti, inputs):
    return vpn_file(_vpn_request(account, jti=_identifier(jti), command="vpn.create", **vpn_inputs(inputs)))


def vpn_collect(account, jti, rid, inputs):
    _require(rid.startswith(VPN_PREFIX) and re.fullmatch("[a-f0-9]{64}", rid[len(VPN_PREFIX):])
             and set(inputs) == {"otp"} and re.fullmatch("[0-9]{6}", inputs["otp"]))
    return vpn_file(_vpn_request(account, jti=_identifier(jti), command="vpn.collect",
                                 id=rid[len(VPN_PREFIX):], otp=inputs["otp"]))


def vpn_file(reply):
    _require(re.fullmatch(r"vpn-[0-9a-f]{11}\.conf", reply["filename"]))
    data = base64.b64decode(reply["data"], validate=True)
    _require(data.startswith(b"[Interface]") and 0 < len(data) <= 1024)
    return reply["filename"], data


def vpn_revoke(account, jti, rid):
    _require(rid.startswith(VPN_PREFIX) and re.fullmatch("[a-f0-9]{64}", rid[len(VPN_PREFIX):]))
    reply = _vpn_request(account, jti=_identifier(jti), command="vpn.revoke", id=rid[len(VPN_PREFIX):])
    _require(reply["revoked"] is True)
    return "Device revoked"


def _rpc(config, request, *, vpn=False):
    """Authenticated Linux IPC. No signing material or wrapping keys on the Primary."""
    _require(set(config) == {"socket", "uid"} and os.path.isabs(config["socket"])
             and type(config["uid"]) is int and (config == dict(socket=VPN_SOCKET, uid=0) if vpn else config["uid"] > 0))
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
        conn.settimeout(2.95)
        conn.connect(config["socket"])
        _require(_peer(conn) == config["uid"])
        packet = json.dumps(dict(request, before=time.monotonic() + 0.1), ensure_ascii=not vpn).encode()
        _require(len(packet) <= 2048 and conn.send(packet) == len(packet))
        raw = conn.recv(65537)
        _require(0 < len(raw) <= 65536)
    reply = json.loads(raw)
    if "denied" in reply:
        raise PermissionError
    return reply


def _respond(settings, client):
    client.settimeout(0.5)
    _require(_peer(client) == settings["primary_uid"])
    packet = client.recv(2049)
    _require(0 < len(packet) <= 2048)
    request = json.loads(packet)
    config = settings["keys"]
    _require(time.monotonic() < request.pop("before"))
    if set(request) == {"account"}:
        data = {"items": view(config, request["account"])}
    else:
        _require(set(request) == {"account", "id", "command", "inputs", "jti"})
        try:
            name, blob = download(config, **request)
            data = {"filename": name, "data": base64.b64encode(blob).decode("ascii")}
        except PermissionError:
            data = {"denied": True}
    response = json.dumps(data, separators=(",", ":")).encode()
    _require(len(response) <= 65536 and client.send(response) == len(response))


def serve(path):
    """Run separately under the KeyForge download UID, with a restricted socket group."""
    from server_registry import private_json
    settings = private_json(path)
    _require(set(settings) == {"socket", "primary_uid", "keys"} and "socket" not in settings["keys"])
    _require(type(settings["primary_uid"]) is int and settings["primary_uid"] > 0)
    endpoint = Path(settings["socket"])
    directory = endpoint.parent
    info = directory.lstat()
    _require(endpoint.is_absolute() and directory.resolve(strict=True) == directory and stat.S_ISDIR(info.st_mode)
             and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) in (0o700, 0o750))
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(endpoint))
        try:
            endpoint.chmod(0o660)
            listener.listen(4)
            while True:
                conn, _ = listener.accept()
                with conn:
                    try:
                        _respond(settings, conn)
                    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, OSError):
                        # Disconnect instead of reflecting an exception or secret.
                        continue
        finally:
            endpoint.unlink(missing_ok=True)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--serve":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    serve(sys.argv[2])
elif __name__ == "__main__" and sys.argv[1:] == ["--issuer"]:
    try:
        sys.stdout.write(_issue(*json.load(sys.stdin)))
    except PermissionError:
        sys.exit(2)
    except Exception:
        sys.exit(1)
