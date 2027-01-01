"""Private, metadata-only transfer service. The storage origin receives object bytes."""

import base64
import hashlib
import http.server
import json
from pathlib import Path
import re
import ssl
import sys
import time
from urllib.parse import urlsplit


def require(ok):
    if not ok:
        raise ValueError("Invalid transfer")


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,95}", value))
    return value


def policy(actor, data):
    identifier(actor["id"])
    space = [identifier(data[k]) for k in ("network", "environment", "deployment")]
    require(space in actor["destinations"])
    kind = data["kind"]
    require(kind in ("package", "cdn", "dashboard", "spds") and kind in actor["kinds"])
    digest = data["sha256"]
    require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest))
    require(
        type(data["size"]) is int
        and 0 < data["size"] <= (262144 if kind == "dashboard" else 2**31)
    )
    operation = data["operation"]
    require(
        operation in ("upload", "download", "verify", "approve")
        and operation in actor["operations"]
    )
    if kind == "dashboard":
        require(operation != "download")
        module = data["extension"]
        require(module["id"] in actor["modules"] and identifier(module["id"]))
        require(module["surface"] in ("dns", "vpn", "auth", "sites", "services"))
        require(re.fullmatch(r"\d+\.\d+\.\d+", module["version"]))
        require(isinstance(module["title"], str) and 0 < len(module["title"]) <= 56)
        require(
            isinstance(module["capabilities"], list)
            and set(module["capabilities"]) <= {"metric", "note", "focus", "bars"}
        )
        require(module["sha256"] == digest and module["schema"] == 2)
        require(
            set(module)
            == {"schema", "id", "surface", "title", "capabilities", "sha256", "version"}
        )
    production = space[1] == "production" or space[2] == "release"
    roles = set(actor["roles"])
    if kind in ("cdn", "dashboard") or operation == "approve":
        if production:
            require("release-manager" in roles)
        else:
            require(roles & {"trusted-developer", "release-manager"})
    elif kind == "package":
        require(roles & {"developer", "trusted-developer", "release-manager"})
    if operation == "approve":
        require(kind == "dashboard" and digest in actor["approved_digests"])
    if kind == "dashboard":
        return "dashboard/" + digest + ".js"
    if kind == "spds":
        require("spds-workload" in roles)
        space += [identifier(actor["application"]), identifier(actor["account"])]
    if kind == "package":
        space += [actor["id"]]
    return "/".join([kind, *space, digest])


def provider(config, kind):
    import boto3
    from botocore.config import Config

    options = dict(
        region_name=config["region"],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=3,
            read_timeout=5,
            retries={"max_attempts": 1},
        ),
    )
    if config["backend"] == "local":
        url = urlsplit(config["endpoint"])
        require(
            url.scheme == "https"
            and url.hostname
            and not url.username
            and not url.query
            and not url.fragment
        )
        options["endpoint_url"] = config["endpoint"]
    else:
        require(
            config["backend"] == "aws"
            and config.get("allow_aws_storage") is True
            and config.get("monthly_budget_cents", 0) > 0
        )
    return boto3.client("s3", **options), config["buckets"][kind]


def transfer(actor, data, store, bucket, sign=None):
    key = policy(actor, data)
    checksum = base64.b64encode(bytes.fromhex(data["sha256"])).decode()
    params = {"Bucket": bucket, "Key": key}
    headers = {}
    operation = data["operation"]
    if operation in ("verify", "approve"):
        head = store.head_object(**params, ChecksumMode="ENABLED")
        require(
            head.get("ChecksumSHA256") == checksum
            and head["ContentLength"] == data["size"]
        )
        if operation == "approve":
            require(sign is not None)
            manifest = dict(
                data["extension"],
                publisher=actor["id"],
                expires=int(time.time()) + 86400 * 30,
                network=data["network"],
                environment=data["environment"],
                deployment=data["deployment"],
            )
            raw = json.dumps(manifest, separators=(",", ":"), sort_keys=True)
            return {
                "manifest": raw,
                "signature": base64.b64encode(sign(raw.encode())).decode(),
            }
        return {"sha256": data["sha256"], "verified": True}
    if operation == "upload":
        params.update(
            ContentLength=data["size"], ChecksumSHA256=checksum, IfNoneMatch="*"
        )
        headers = {
            "Content-Length": str(data["size"]),
            "x-amz-checksum-sha256": checksum,
            "If-None-Match": "*",
        }
    url = store.generate_presigned_url(
        "put_object" if operation == "upload" else "get_object",
        Params=params,
        ExpiresIn=120,
    )
    require(urlsplit(url).scheme == "https")
    return {"url": url, "headers": headers, "expires_in": 120, "sha256": data["sha256"]}


class Metadata(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            require(
                self.path == "/storage/v1/transfers"
                and self.headers.get("Transfer-Encoding") is None
            )
            fingerprint = hashlib.sha256(
                self.connection.getpeercert(binary_form=True)
            ).hexdigest()
            config = self.server.config
            actor = config["clients"][fingerprint]
            size = int(self.headers["Content-Length"])
            require(0 < size <= 8192)
            data = json.loads(self.rfile.read(size))
            policy(actor, data)
            cfg = config["origin"]
            store, bucket = provider(cfg, data["kind"])
            signer = None
            if data["operation"] == "approve":
                from dashboard_signing import sign_release

                signer = lambda raw: sign_release(config["signing_socket"], raw)
            result = transfer(actor, data, store, bucket, signer)
            response = json.dumps(result).encode()
            status = 200
        except (ValueError, KeyError, TypeError, AttributeError):
            status, response = 403, b'{"error":"transfer_denied"}'
        except Exception:
            status, response = 503, b'{"error":"origin_unavailable"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(response)


if __name__ == "__main__":
    config = json.loads(Path(sys.argv[1]).read_text())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(config["cert"], config["key"])
    context.load_verify_locations(config["ca"])
    context.verify_mode = ssl.CERT_REQUIRED

    class PrivateAPI(http.server.ThreadingHTTPServer):
        def get_request(self):
            conn, peer = super().get_request()
            conn.settimeout(8)
            return context.wrap_socket(
                conn, server_side=True, do_handshake_on_connect=False
            ), peer

    server = PrivateAPI(
        (config.get("bind", "127.0.0.1"), int(config.get("port", 9448))), Metadata
    )
    server.config = config
    server.serve_forever()
