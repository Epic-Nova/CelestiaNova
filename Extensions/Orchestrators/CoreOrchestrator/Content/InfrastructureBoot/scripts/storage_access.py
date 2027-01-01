#!/usr/bin/env python3
"""Offline credential preparation, Compose policy checks and read-only peer verification."""
import argparse
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import time

STORAGE = "storage.api.epicnova.net"
CDN = "cdn.epicnova.net"
TUNNEL = "10.77.242.1"
ROOT = "/etc/celestia-owner/storage"
HELPER_DIGEST = "b87599c9d95dbbd735a8059c277e7b768f2e13ba997ad8fa15830a433fec90ca"
OLD_HELPERS = {"f69c42506cd39b1e0a0d926d8830fb0a85ce6d42b68e3f7e8c487d25221cf7c8",
               "5236d67c3b41003f13224b423ebd85588ff7c92cc52962c8bcc9355693202b7e",
               "2b5679f4b86042a3517bebb2a60f2fe3b27af7b9cd1f6f0d0fbf050544b61f8a",
               "92d558483ac75009d81a88e0498d2fbb250d2c8cce51f7ad8b14115093d545fd"}
OBJECT = r"^/v1/cdn/assets/[0-9a-f]{64}$"
METHODS = {
    "/storage/v1/objects/read": "POST",
    "/storage/v1/objects": "PUT",
    "/storage/v1/spds/grants": "POST",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def public_ip(value):
    address = ipaddress.IPv4Address(value)
    require(address.is_global and not address.is_multicast and not address.is_reserved,
            "Choose the owner's exact public IPv4 listener.")
    return str(address)


def server(address, host):
    return f"""server {{
    listen {address}:443 ssl;
    server_name {host};
    ssl_certificate {ROOT}/tls/{host}.crt;
    ssl_certificate_key {ROOT}/tls/{host}.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    if ($ssl_server_name != {host}) {{ return 421; }}
    if ($host != {host}) {{ return 421; }}
    if ($http_host = "") {{ return 421; }}
    access_log off;
    error_log /dev/null;
    client_max_body_size 128k;
    client_body_buffer_size 128k;
    client_body_timeout 10s;
    proxy_connect_timeout 3s;
    proxy_read_timeout 30s;
    proxy_http_version 1.1;
    proxy_pass_request_headers off;
    proxy_hide_header Set-Cookie;
    location / {{ return 404; }}
"""


def ingress(address):
    ip = public_ip(address)
    text = server(ip, STORAGE)
    for path, method in METHODS.items():
        text += f"""    location = {path} {{
        if ($request_uri != {path}) {{ return 404; }}
        if ($request_method != {method}) {{ return 405; }}
        if ($http_authorization = "") {{ return 401; }}
        if ($http_content_encoding != "") {{ return 415; }}
        proxy_set_header Host storage-api;
        proxy_set_header Content-Type $http_content_type;
        proxy_set_header Authorization $http_authorization;
        proxy_pass http://172.30.247.2:8075;
    }}
"""
    text += "}\n" + server(ip, CDN)
    # Anonymous native reads are limited to public assets. Pin the deployment
    # at this gateway even if the verified index also contains staging data.
    return text + f"""    location ~ "{OBJECT}" {{
        if ($request_uri !~ "{OBJECT}") {{ return 404; }}
        if ($request_method !~ ^(GET|HEAD)$) {{ return 405; }}
        proxy_pass_request_body off;
        proxy_set_header Host cdn;
        proxy_set_header Content-Length "";
        proxy_set_header Range $http_range;
        proxy_buffering off;
        proxy_intercept_errors on;
        error_page 401 403 =404 @missing;
        proxy_pass http://172.30.247.3:8091$uri?environment=production&deployment=release;
    }}
    location @missing {{ return 404; }}
}}
"""


def wg(command, key=None):
    value = subprocess.run(["wg", command], input=key, capture_output=True, check=True, timeout=5).stdout.strip()
    require(re.fullmatch(rb"[A-Za-z0-9+/]{43}=", value), "WireGuard key generation failed.")
    return value


def private(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(data)


def prepare(address, out):
    """Run on a trusted workstation. Only the server subdirectory is deployed."""
    config = ingress(address)
    server_key = wg("genkey")
    peer_key = wg("genkey")
    server_public = wg("pubkey", server_key)
    peer_public = wg("pubkey", peer_key)
    out.mkdir(mode=0o700)
    folder = out / "server"
    folder.mkdir(mode=0o700)
    private(folder / "storage-ingress.conf", config.encode())
    private(folder / "wg0.conf", b"[Interface]\nAddress = 10.77.242.1/24\nListenPort = 51822\nPrivateKey = "
            + server_key + b"\n\n[Peer]\nPublicKey = " + peer_public + b"\nAllowedIPs = 10.77.242.2/32\n")
    private(out / "storage.conf", b"[Interface]\nAddress = 10.77.242.2/32\nPrivateKey = " + peer_key
            + b"\n\n[Peer]\nPublicKey = " + server_public + b"\nAllowedIPs = 10.77.242.1/32\nEndpoint = "
            + address.encode() + b":51822\nPersistentKeepalive = 25\n")


def validate(config, address):
    """Reject unintended services or exposure in the effective Compose model."""
    services, networks = config["services"], config["networks"]
    require(set(services) == {"storage-api", "cdn", "storage-uplink", "storage-vpn", "storage-access"},
            "Use the dedicated owner storage project with exactly the two documented files.")
    require(set(networks) == {"storage-data", "storage-edge", "owner-app"}
            and networks["storage-data"].get("internal") is True
            and networks["storage-data"]["ipam"]["config"][0]["subnet"] == "172.30.247.0/28"
            and networks["owner-app"].get("external") is True and networks["owner-app"]["name"] == "cn-app",
            "Unexpected storage topology.")
    for name, service in services.items():
        require(service.get("read_only") is True and not service.get("privileged")
                and service.get("cap_drop") == ["ALL"]
                and service.get("cap_add", []) == {"storage-vpn": ["NET_ADMIN"],
                    "storage-api": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"]}.get(name, []),
                "Unexpected service privileges.")
        if name != "storage-vpn":
            require(not service.get("ports"), "Only the VPN UDP listener may be published.")
        if name == "storage-access":
            require(service.get("network_mode") == "service:storage-vpn" and not service.get("networks"),
                    "Management must share the tunnel namespace.")
            continue
        required = {"storage-data"}
        if name == "storage-uplink":
            required.add("owner-app")
        if name == "storage-vpn":
            required.add("storage-edge")
        offset = {"storage-api": 2, "cdn": 3, "storage-uplink": 4, "storage-vpn": 5}[name]
        require(not service.get("network_mode") and set(service["networks"]) == required
                and service["networks"]["storage-data"]["ipv4_address"] == f"172.30.247.{offset}",
                "Unexpected network attachment.")
    tunnel = services["storage-vpn"]
    ports = tunnel["ports"]
    require(len(ports) == 1 and ports[0]["protocol"] == "udp" and ports[0]["host_ip"] == public_ip(address)
            and ports[0]["target"] == 51822 and str(ports[0]["published"]) == "51822"
            and tunnel["networks"]["storage-edge"]["ipv4_address"] == "172.30.247.18"
            and all(str(tunnel["sysctls"].get(k)) == "0" for k in ("net.ipv4.ip_forward", "net.ipv6.conf.all.forwarding")),
            "Unexpected VPN listener or forwarding policy.")
    require(re.fullmatch("[0-9a-f]{64}", services["cdn"]["environment"]["CELESTIA_CDN_INDEX_SHA256"]),
            "Set an approved publication index SHA-256.")
    for name, listeners in {"storage-access": ["storage.address=10.77.242.1:8075", "cdn.address=10.77.242.1:8091",
                                              "packages.address=10.77.242.1:8443"],
                            "storage-uplink": ["verifier.address=172.30.247.4:8080", "packages.address=172.30.247.4:8443"]}.items():
        require(services[name]["command"] == ["--global.checknewversion=false", "--global.sendanonymoususage=false",
                *["--entrypoints." + listener for listener in listeners],
                "--providers.file.filename=/etc/traefik/routes.yml", "--providers.file.watch=false"],
                "Unexpected proxy listener or discovery backend.")


def bootstrap():
    source = Path(__file__).resolve().with_name("server-bootstrap") / "ubuntu22.sh"
    helper = source.read_text().split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0] + "\n"
    require(hashlib.sha256(helper.encode()).hexdigest() == HELPER_DIGEST, "Verify the reviewed bootstrap release.")
    boot = {"__name__": "bootstrap"}
    exec(compile(helper, "server-bootstrap", "exec"), boot)
    return helper, boot


def firewall(address, desired=None):
    """Revalidate the locked owner baseline before replacing just this nft table."""
    require(os.geteuid() == 0, "Run the firewall step via sudo in the owner SSH session.")
    helper, boot = bootstrap()
    try:
        return enrolled_firewall(helper, boot, address, desired)
    except boot["Refused"] as error:
        raise ValueError(str(error)) from None


def enrolled_firewall(helper, boot, address, desired):
    paths = [boot[k] for k in ("HELPER", "RULES", "STATE")]
    with (boot["BASE"] / "lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(all(p.resolve(strict=True) == p and p.is_file() and p.stat().st_uid == 0
                    and not p.stat().st_mode & 0o022 for p in paths), "Check the owner enrollment files.")
        old, rules, original = [p.read_text() for p in paths]
        require(old == helper or hashlib.sha256(old.encode()).hexdigest() in OLD_HELPERS,
                "Unrecognized enrollment helper. No firewall changes.")
        state = json.loads(original)
        config = state["config"]
        require(state["phase"] == "locked" and config["address"] == public_ip(address) and config["port"] != 51822,
                "Check enrollment, owner address and WireGuard port assignment.")
        boot["session"](config)
        boot["verify_control_plane"](state)
        enabled = config.get("storage_vpn") is True
        if desired is None or desired == enabled:
            return enabled
        if desired:
            config["storage_vpn"] = True
        else:
            config.pop("storage_vpn", None)
        updated = boot["firewall"](config, True)
        boot["run"]("nft", "-c", "-f", "-", data=updated)
        try:
            boot["run"]("nft", "-f", "-", data=updated)
            state["firewall"] = boot["verified_rules"]()
            for path, body in zip(paths, (helper, updated, json.dumps(state) + "\n")):
                boot["put"](path, body, 0o700 if path == boot["HELPER"] else 0o600)
            boot["verify_control_plane"](state)
        except BaseException:
            boot["run"]("nft", "-f", "-", data=rules)
            for path, body in zip(paths, (old, rules, original)):
                boot["put"](path, body, 0o700 if path == boot["HELPER"] else 0o600)
            boot["verify_control_plane"](json.loads(original))
            raise
        return desired


def probe(ip, port, host, path, status, *, context=None, method="GET", body=None, max_bytes=4096):
    connection = http.client.HTTPConnection(host, port, timeout=8)
    try:
        with socket.create_connection((ip, port), timeout=8) as sock:
            connection.sock = context.wrap_socket(sock, server_hostname=host) if context else sock
            connection.request(method, path, body=body, headers={"Content-Type": "application/json"} if body else {})
            response = connection.getresponse()
            require(response.status == status, f"Unexpected response at {host} port {port} ({response.status}).")
            data = response.read(max_bytes + 1)
            require(len(data) <= max_bytes, "Oversized verification response.")
            return data, response.getheader("ETag")
    finally:
        connection.close()


def authorities():
    # The authority value stays in its own container. Both Auth handlers
    # reject an unknown credential with 403 before validating the empty body.
    command = r"""
set -eu
value=$(cat "$1")
test "${#value}" = 43
case "$value" in *[!A-Za-z0-9_-]*) exit 1 ;; esac
printf 'X-Infra-Authority: %s\n' "$value" |
    curl -q --noproxy '*' -s --max-time 5 -o /dev/null -w '%{remote_ip}:%{http_code}' \
      -H @- -H 'Accept: application/json' -H 'Content-Type: application/json' \
      --data-binary '{}' "http://auth-api:8080/api/v1/internal/$2"
"""
    roles = {
        "storage-api": ("/run/celestia/workload-verifier", ("workload/verify",)),
        "cdn": ("/run/secrets/cdn-verifier", ("cdn/verify", "cdn/verify-batch")),
    }
    for role, (credential, paths) in roles.items():
        for path in paths:
            result = subprocess.run(["docker", "exec", "cn-storage-" + role + "-1",
                                     "/bin/sh", "-c", command, "probe", credential, path],
                                    check=True, capture_output=True, timeout=10)
            require(result.stdout == b"172.30.247.4:422", f"Check the {role} verifier route and credential.")


def check(args):
    """Read-only probes. Never send a workload credential or a successful write."""
    address = public_ip(args.public_ip)
    require(re.fullmatch("[a-f0-9]{64}", args.asset), "Use the exact ID of a known public CDN asset.")
    public = ssl.create_default_context()
    for path in ("/health", "/storage/v1/catalog/item-definition", "/api/v1/internal/workload/verify"):
        probe(address, 443, STORAGE, path, 404, context=public)
    probe(address, 443, STORAGE, "/storage/v1/objects/read", 401, context=public, method="POST", body=b"{}")
    for path in ("/v1/cdn/status", "/v1/cdn/resolve", "/v1/cdn/assets", "/v1/cdn/browse", "/v1/cdn/registry/ready"):
        probe(address, 443, CDN, path, 404, context=public)
    path = "/v1/cdn/assets/" + args.asset
    probe(address, 443, CDN, path, 200, context=public, method="HEAD")
    data, tag = probe(address, 443, CDN, path, 200, context=public, max_bytes=128*1024*1024)
    require(tag == '"' + hashlib.sha256(data).hexdigest() + '"', "Public CDN bytes do not match the CDN digest.")
    status = json.loads(probe(TUNNEL, 8075, TUNNEL, "/health", 200)[0])
    require(status["data"] == {"service": "nova-storage", "status": "ready"}, "Storage is not ready.")
    require(json.loads(probe(TUNNEL, 8091, TUNNEL, "/v1/cdn/status", 200)[0])["status"] == "ready", "CDN is not ready.")
    package = ssl.create_default_context(cafile=args.ca)
    package.minimum_version = ssl.TLSVersion.TLSv1_3
    package.load_cert_chain(args.cert, args.key)
    result = probe(TUNNEL, 8443, "package-service.internal", "/healthz", 200, context=package)
    require(json.loads(result[0]) == {"status": "ok"}, "Package service is not ready.")
    if args.receipt:
        record = {"version": 1, "public_ip": address, "checked_at": int(time.time())}
        private(args.receipt, json.dumps(record).encode() + b"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("authorities")
    for name in ("prepare", "validate", "check", "firewall"):
        sub = commands.add_parser(name)
        sub.add_argument("--public-ip", required=True)
        if name == "prepare":
            sub.add_argument("--output", type=Path, required=True)
        if name == "check":
            sub.add_argument("--receipt", type=Path)
            for key in ("asset", "ca", "cert", "key"):
                sub.add_argument("--" + key, required=True)
        if name == "firewall":
            flags = sub.add_mutually_exclusive_group()
            flags.add_argument("--apply", action="store_true")
            flags.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare(args.public_ip, args.output)
            print("Prepared the private storage profile. Deploy only the server subdirectory.")
        elif args.action == "authorities":
            authorities()
            print("Both private Auth verifier credentials were accepted.")
        elif args.action == "validate":
            validate(json.load(sys.stdin), args.public_ip)
            print("Validated the Compose network and listener policy.")
        elif args.action == "firewall":
            enabled = firewall(args.public_ip, True if args.apply else False if args.remove else None)
            print("Storage tunnel forwarding enabled." if enabled else "Storage tunnel forwarding disabled.")
        else:
            check(args)
            print("Verified public routes and private service responses. Workload grants require a separate authorized read.")
    except (OSError, KeyError, IndexError, TypeError, ValueError, subprocess.SubprocessError, http.client.HTTPException) as error:
        print(str(error) if type(error) is ValueError else "Storage access check failed. Review the inputs and service health.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
