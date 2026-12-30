"""Private, read-only export of a single ingress sample to a pinned controller."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
from pathlib import Path
import re
import ssl
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from autoscale import MAX_SAMPLE_AGE, OBSERVER_API, SCOPE
from server_registry import BoundedHTTPServer, MAX_BYTES, UNAVAILABLE, number, private_json, require


class LoadHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        pin = hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
        if self.path != OBSERVER_API or pin != self.server.peer:
            self.send_error(403)
            return
        try:
            snap = private_json(self.server.filename)
            require(number(snap["schema_version"]) == 1
                    and 0 <= time.time() - number(snap["observed"]) < MAX_SAMPLE_AGE)
            # Never forward a future token or a debug field added to the local file.
            keys = (*SCOPE, "id", "eligible", "workload_eligible", "workload_ready",
                    "active", "limit", "forecast_active", "pressure_percent")
            data = {k: snap[k] for k in ("schema_version", "observed", "region")}
            data["targets"] = [{k: row[k] for k in keys} for row in snap["targets"]]
            body = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
            require(len(body) <= MAX_BYTES)
        except UNAVAILABLE:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LoadServer(BoundedHTTPServer):
    def __init__(self, config):
        address = ipaddress.IPv4Address(config["address"])
        require(address.is_loopback or any(address in ipaddress.ip_network(cidr)
                                           for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
        self.filename = Path(config["telemetry_dir"]) / "ingress.json"
        self.peer = config["peer_sha256"]
        require(self.filename.is_absolute() and re.fullmatch("[0-9a-f]{64}", self.peer))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_3
        tls.load_cert_chain(config["cert"], config["key"])
        tls.load_verify_locations(cafile=config["ca_file"])
        tls.verify_mode = ssl.CERT_REQUIRED
        super().__init__((str(address), number(config["port"], 0, 65535)), LoadHandler, tls)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    with LoadServer(private_json(parser.parse_args().config)) as server:
        server.serve_forever()
