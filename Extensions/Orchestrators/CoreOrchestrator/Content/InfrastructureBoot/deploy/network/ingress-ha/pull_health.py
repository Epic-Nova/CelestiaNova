"""Receive public, short-lived edge readiness over pinned SSH on WireGuard."""
import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

from regional_edge import TTL, address, check, distinct, replace, select


def lease(edge, payload, now):
    doc = json.loads(payload, object_pairs_hook=distinct)
    check(isinstance(doc, dict) and set(doc) == {
        "schema_version", "region", "node", "address", "healthy", "checked_at", "expires_at"})
    check(all(type(doc[field]) is int for field in ("schema_version", "checked_at", "expires_at")))
    check(doc["schema_version"] == 1 and type(doc["healthy"]) is bool)
    check((doc["region"], doc["node"], doc["address"]) == (edge.region, edge.node, edge.address))
    check(doc["checked_at"] <= now < doc["expires_at"] == doc["checked_at"] + TTL)
    return json.dumps(doc) + "\n"


async def capture(*argv):
    child = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                 stdout=asyncio.subprocess.PIPE, limit=4096)
    try:
        try:
            await child.stdout.readexactly(4097)
        except asyncio.IncompleteReadError as response:
            check(await child.wait() == 0)
            return response.partial
        raise ValueError("Oversized response")
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            await child.stdout.read()
            await child.wait()


async def collect(edge, peer, interface):
    # Check routing separately. OpenSSH's BindInterface chooses a source address.
    links = json.loads(await capture("ip", "-j", "-d", "link", "show", "dev", interface))
    check(len(links) == 1 and links[0].get("linkinfo", {}).get("info_kind") == "wireguard"
          and "UP" in links[0].get("flags", ()))
    routes = json.loads(await capture("ip", "-j", "route", "get", peer))
    check(len(routes) == 1 and routes[0].get("dev") == interface)
    return await capture(
        "ssh", "-4", "-F", "/dev/null", "-T", "-B", interface, "-l", "celestia-edge",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile=/etc/celestia-dns-edge/known_hosts",
        "-o", "HostKeyAlias=celestia-edge-" + edge.node, "-o", "IdentityAgent=none",
        "-i", "/etc/celestia-dns-edge/ssh_client", peer, "/usr/bin/cat", "/run/celestia-edge/" + edge.node + ".json")


async def monitor(edge, peer, interface, directory):
    online = None
    while True:
        try:
            data = await asyncio.wait_for(collect(edge, peer, interface), 2)
            replace(directory / (edge.node + ".json"), lease(edge, data, int(time.time())), 0o640)
            success = True
        except (OSError, ValueError, RecursionError, asyncio.TimeoutError):
            # Never extend a previous lease on transport or validation failure.
            success = False
        if online != success:
            print(edge.node, "lease verified" if success else "lease unavailable", file=sys.stderr)
        online = success
        await asyncio.sleep(1)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("peers", type=Path)
    parser.add_argument("--interface", default="wg-edge")
    parser.add_argument("--runtime", type=Path, default=Path("/run/celestia-dns-edge"))
    args = parser.parse_args()
    doc = json.loads(args.config.read_text(), object_pairs_hook=distinct)
    peers = json.loads(args.peers.read_text(), object_pairs_hook=distinct)
    check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,14}", args.interface))
    check(isinstance(peers, dict) and 1 <= len(peers) <= 64 and len(set(peers.values())) == len(peers))
    nodes = [(select(doc, name, False), address(peer, internal=True)) for name, peer in peers.items()]
    directory = args.runtime
    info = directory.stat()
    check(directory.resolve() == directory and info.st_uid == os.geteuid()
          and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o750)
    with (directory / "pull.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        await asyncio.gather(*(monitor(edge, peer, args.interface, directory) for edge, peer in nodes))


if __name__ == "__main__":
    os.umask(0o077)
    asyncio.run(main())
