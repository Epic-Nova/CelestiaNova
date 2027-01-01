"""Private DNS broker client. The Primary never loads provider credentials."""
import json
import re
import socket
import struct
import time

from dashboard_ops import Conflict, checked_projection

SOCKET = "/run/secrets/dns.sock"
LIMIT = 5 * 1024 * 1024


def rpc(operations, account, **command):
    networks = operations.get("dns")
    if not isinstance(networks, list) or not networks:
        raise PermissionError
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(4)
        connection.connect(SOCKET)
        _, uid, _ = struct.unpack("iII", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != 0:  # systemd creates the listening socket
            raise PermissionError
        packet = json.dumps(dict(account=account, networks=networks, **command)).encode()
        connection.sendall(packet + b"\n")
        with connection.makefile("rb") as stream:
            raw = stream.readline(LIMIT + 1)
        if len(raw) > LIMIT or not raw.endswith(b"\n"):
            raise OSError("DNS service unavailable")
        result = json.loads(raw)
    if "ok" in result:
        return result["ok"]
    if result.get("error") == "conflict":
        raise Conflict
    if result.get("error") == "denied":
        raise PermissionError
    if result.get("error") == "invalid":
        raise ValueError("Invalid DNS record")
    raise OSError("DNS service unavailable")


def view(operations, account):
    if not operations.get("dns"):
        return []
    rows = rpc(operations, account, op="view")
    if not isinstance(rows, list) or len(rows) > 1024:
        raise ValueError
    for row in rows:
        if (row["network"] not in operations["dns"] or row["section"] != "dns" or
                not re.fullmatch("dns:[a-f0-9]{64}", row["id"])):
            raise PermissionError
        checked_projection(row)
    return rows


def prepare(operations, account, rid, command, fields):
    data = rpc(operations, account, op="prepare", id=rid, command=command, fields=fields)
    return data["preview"], data["ticket"]


def confirm(operations, account, state, expiry):
    if time.time() >= expiry:
        raise PermissionError
    return rpc(operations, account, op="confirm", ticket=state, until=min(expiry, time.time() + 3.75))
