"""Probe the locally bound Fleet/Package listener with mTLS, without DNS or proxies."""
import http.client
import json
import os
import socket
import ssl
import sys


def healthy(filename):
    with open(filename, encoding="utf-8") as file:
        cfg = json.load(file)
    name = os.environ.get("CELESTIA_HEALTH_HOST") or cfg["bind"]
    tls = ssl.create_default_context(cafile=cfg["ca_file"])
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(cfg.get("client_cert", cfg["cert"]), cfg.get("client_key", cfg["key"]))
    connection = http.client.HTTPConnection(name, cfg["port"], timeout=2)
    try:
        with socket.create_connection((cfg["bind"], cfg["port"]), timeout=2) as raw:
            connection.sock = tls.wrap_socket(raw, server_hostname=name)
            connection.request("GET", "/healthz")
            response = connection.getresponse()
            return response.status == 200 and json.loads(response.read(1024)) == {"status": "ok"}
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        sys.exit(0 if healthy(sys.argv[1]) else 1)
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        sys.exit(1)
