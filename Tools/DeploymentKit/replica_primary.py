"""Dispatch private reconciliation only while this Celestia node is elected."""

import argparse
import ipaddress
import json
from pathlib import Path
import ssl
import subprocess
import sys
import time

from replica_runtime import ID, Unavailable, document, read_json, request, tls_origin, token


def send(worker, source, known_hosts, term):
    target = ipaddress.ip_address(worker["address"])
    account = worker["account"]
    if not ID.fullmatch(account) or type(worker["port"]) is not int or not 1 <= worker["port"] <= 65535:
        raise Unavailable("Invalid worker SSH configuration")
    private_key = str(Path(worker["identity_file"]).resolve(strict=True))
    result = subprocess.run(
        ["ssh", "-F", "/dev/null", "-T", "-b", str(source),
         "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ClearAllForwardings=yes",
         "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5",
         "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={known_hosts}",
         "-i", private_key, "-p", str(worker["port"]), f"{account}@{target}"],
        input=json.dumps({"term": term}).encode("utf-8"), check=True, timeout=180,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if len(result.stdout) > 1024:
        raise Unavailable("Unexpected worker receipt")
    receipt = json.loads(result.stdout)
    if receipt.get("slot") != worker["slot"] or receipt.get("result") not in {
        "idle", "ready", "stopped", "stopped-before-admission", "pin-changed", "retirement-cancelled",
    }:
        raise Unavailable("Unexpected worker receipt")
    return receipt


def reconcile(config, execute=send):
    node = config["instance"]
    if not ID.fullmatch(node):
        raise Unavailable("Invalid Mesh instance ID")
    vpn = ipaddress.ip_network(config["vpn_network"])
    source = ipaddress.ip_address(config["source_address"])
    workers = config["workers"]
    if (vpn.version != 4 or not vpn.is_private or vpn.is_loopback or vpn.is_link_local
            or source not in vpn or not isinstance(workers, list) or not 0 < len(workers) <= 16
            or any(ipaddress.ip_address(worker["address"]) not in vpn for worker in workers)
            or len({worker["slot"] for worker in workers}) != len(workers)
            or any(not ID.fullmatch(worker["slot"]) for worker in workers)):
        raise Unavailable("Replica workers must be unique and reachable over the configured private VPN")
    origin = tls_origin(config["auth_origin"])
    ca = ssl.create_default_context(cafile=config["ca_file"])
    known_hosts = Path(config["known_hosts"]).resolve(strict=True)
    receipts = []
    for worker in workers:
        with request(origin, "/api/v1/celestia-instances/election", ca, token(config["reader_bearer_file"])) as response:
            election = read_json(response)["election"]
        if (not election or election["primary"] != node or election["expires_at"] <= time.time()
                or type(election["term"]) is not int or election["term"] < 1):
            break
        try:
            receipts.append(execute(worker, source, known_hosts, election["term"]))
        except (Unavailable, OSError, ValueError, subprocess.SubprocessError):
            receipts.append({"slot": worker["slot"], "result": "unavailable"})
    return receipts


def main():
    options = argparse.ArgumentParser()
    options.add_argument("config")
    options.add_argument("--watch", action="store_true")
    args = options.parse_args()
    while True:
        try:
            print(json.dumps(reconcile(document(args.config))), flush=True)
        except (Unavailable, ValueError, OSError, KeyError, TypeError):
            print("Private replica reconciliation unavailable", file=sys.stderr, flush=True)
            if not args.watch:
                return 1
        if not args.watch:
            return 0
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
