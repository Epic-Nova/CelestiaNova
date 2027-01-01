"""Dedicated KeyForge dashboard signer. The socket never returns private key material."""

import base64
import json
import os
from pathlib import Path
import socket
import socketserver
import stat
import struct
import sys
import time


def sign_release(path, raw):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(path)
        sock.sendall(raw + b"\n")
        result = sock.makefile("rb").readline(128)
        signature = base64.b64decode(result.strip(), validate=True)
        if len(signature) != 64:
            raise PermissionError("Approval declined")
        return signature


def authorize(config, raw):
    doc = json.loads(raw)
    if (
        set(doc)
        != {
            "schema",
            "id",
            "surface",
            "version",
            "publisher",
            "network",
            "environment",
            "deployment",
            "title",
            "sha256",
            "expires",
            "capabilities",
        }
        or doc["schema"] != 2
    ):
        raise PermissionError("Invalid release contract")
    if (
        type(doc["expires"]) is not int
        or not time.time() < doc["expires"] <= time.time() + 31 * 86400
    ):
        raise PermissionError("Invalid release window")
    if {k: v for k, v in doc.items() if k != "expires"} not in config["releases"]:
        raise PermissionError("Unapproved release")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(3)
            _, uid, _ = struct.unpack(
                "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            if uid != self.server.uid:
                return
            line = self.rfile.readline(4097)
            if not line.endswith(b"\n") or len(line) > 4096:
                return
            raw = line[:-1]
            authorize(json.loads(self.server.approvals.read_text()), raw)
            self.wfile.write(base64.b64encode(self.server.signer.sign(raw)) + b"\n")
        except (ValueError, TypeError, OSError, KeyError):
            return


def serve(cfg):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    os.umask(0o077)
    path = Path(cfg["key"])
    if cfg.get("initialize") is True and not path.exists():
        key = Ed25519PrivateKey.generate()
        with path.open("xb") as target:
            target.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError("Use a private signer-owned key")
    signer = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(signer, Ed25519PrivateKey):
        raise ValueError("Expected dedicated Ed25519 key")
    print(
        signer.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode(),
        flush=True,
    )
    with socketserver.UnixStreamServer(cfg["socket"], Handler) as server:
        server.signer = signer
        server.uid = cfg["storage_uid"]
        server.approvals = Path(cfg["approvals"])
        os.chown(cfg["socket"], -1, cfg["storage_gid"])
        os.chmod(cfg["socket"], 0o660)
        try:
            server.serve_forever()
        finally:
            Path(cfg["socket"]).unlink(missing_ok=True)


if __name__ == "__main__":
    serve(json.loads(Path(sys.argv[1]).read_text()))
