"""Generate the local HAProxy bindings and supervise one private BIRD speaker.

A node never forwards to another public entry point. The probe must return
through the local listener, even if a different site still serves the VIP.
"""
import argparse
import asyncio
from dataclasses import dataclass
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time

HOST = "gateway.api.epicnova.net"
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
TTL = 6


def check(condition):
    if not condition:
        raise ValueError("Check the regional manifest, selected node and private paths")


def distinct(items):
    result = dict(items)
    check(len(result) == len(items))
    return result


def address(text, internal=False, *, frontend=False):
    check(isinstance(text, str))
    ip = ipaddress.ip_address(text) if frontend else ipaddress.IPv4Address(text)
    check(str(ip) == text and "%" not in text)
    check(not (ip.is_multicast or ip.is_unspecified or ip.is_reserved or ip.is_link_local
               or ip.is_loopback or ip in ipaddress.ip_network("0.0.0.0/8")))
    if internal:
        check(any(ip in subnet for subnet in PRIVATE))
    return text


@dataclass(frozen=True)
class Edge:
    node: str
    region: str
    address: str
    ingresses: tuple[str, str]
    ca: str
    vip: str | None
    bgp: dict

    def bindings(self):
        frontend = f"[{self.address}]:443" if ":" in self.address else f"{self.address}:443"
        if self.vip:
            frontend += f",{self.vip}:443"
        return dict(CELESTIA_L4_LISTEN=frontend, CELESTIA_L4_CA=self.ca,
                    CELESTIA_RUST_INGRESS_A=self.ingresses[0] + ":443",
                    CELESTIA_RUST_INGRESS_B=self.ingresses[1] + ":443")

    def bird_config(self, local_port=1179, peer_port=179):
        # Dedicated BIRD instance with no kernel protocol, no imported
        # routes and one exact export. The blackhole only lives in BIRD.
        check(self.vip)
        b = self.bgp
        return f"""router id {b['source']};
log stderr {{ warning, error, auth, fatal, bug }};
protocol device {{}}
protocol static vip {{
    ipv4;
    route {self.vip}/32 blackhole;
}}
protocol bgp upstream {{
    local {b['source']} port {local_port} as {b['asn']};
    neighbor {b['peer']} port {peer_port} as {b['peer_asn']};
    strict bind yes;
    multihop 2;
    graceful restart off;
    connect delay time 1;
    connect retry time 5;
    keepalive time 3;
    hold time 9;
    ipv4 {{
        import none;
        export filter {{
            if source = RTS_STATIC && net = {self.vip}/32 then accept;
            reject;
        }};
        next hop self;
    }};
}}
"""


def select(doc, node, anycast):
    check(isinstance(doc, dict) and set(doc) in ({"schema_version", "regions", "ca"},
                                                {"schema_version", "regions", "ca", "vip"}))
    check(type(doc["schema_version"]) is int and doc["schema_version"] == 1)
    ca = doc["ca"]
    check(isinstance(ca, str) and re.fullmatch(r"/[A-Za-z0-9_./-]+", ca) and ".." not in Path(ca).parts)
    vip = address(doc["vip"]) if "vip" in doc else None
    check(vip or not anycast)
    addresses = {vip}
    peers = set()
    nodes = {}
    check(isinstance(doc["regions"], dict) and 1 <= len(doc["regions"]) <= 32)
    for region, entry in doc["regions"].items():
        check(re.fullmatch(r"[a-z][a-z0-9-]{0,30}", region) and set(entry) == {"ingresses", "nodes"})
        check(isinstance(entry["ingresses"], list) and len(entry["ingresses"]) == 2)
        targets = tuple(address(text, internal=True) for text in entry["ingresses"])
        for ip in targets:
            check(ip not in addresses)
            addresses.add(ip)
        check(isinstance(entry["nodes"], dict) and len(entry["nodes"]) == 2)
        for name, cfg in entry["nodes"].items():
            check(re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name) and name not in nodes)
            check(set(cfg) == ({"address", "source", "peer", "asn", "peer_asn"} if vip else {"address"}))
            front = address(cfg["address"], frontend=True)
            check(front not in addresses)
            addresses.add(front)
            if vip:
                source = address(cfg["source"], internal=True)
                check(source not in addresses)
                addresses.add(source)
                peers.add(address(cfg["peer"], internal=True))
                for key in ("asn", "peer_asn"):
                    number = cfg[key]
                    check(type(number) is int and (64512 <= number <= 65534 or 4200000000 <= number <= 4294967294))
                check(cfg["asn"] != cfg["peer_asn"])
            nodes[name] = Edge(name, region, front, targets, ca, vip if anycast else None, cfg)
    check(node in nodes and not peers.intersection(addresses))
    return nodes[node]


async def local_status(ip, context, port, *, local_only=True):
    # SO_BINDTODEVICE prevents a withdrawn address from routing the health
    # check to another site, which would otherwise mask a failed listener.
    raw = socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM)
    try:
        raw.setblocking(False)
        if local_only:
            raw.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"lo\0")
        await asyncio.get_running_loop().sock_connect(raw, (ip, port))
        reader, writer = await asyncio.open_connection(sock=raw, ssl=context, server_hostname=HOST,
                                                        limit=16384)
    except BaseException:
        raw.close()
        raise
    # asyncio now owns the socket.
    try:
        writer.write(f"GET /gateway/v1/status HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        headers = (await reader.readuntil(b"\r\n\r\n")).lower().split(b"\r\n")
        if not headers[0].startswith(b"http/1.1 200 "):
            return False
        # The Rust status handler sends a bounded, fixed-size JSON body.
        lengths = [x.partition(b":")[2].strip() for x in headers if x.startswith(b"content-length:")]
        if (len(lengths) != 1 or not lengths[0].isdigit() or int(lengths[0]) > 16384
                or any(x.startswith(b"transfer-encoding:") for x in headers)):
            return False
        doc = json.loads(await reader.readexactly(int(lengths[0])), object_pairs_hook=distinct)
        return (isinstance(doc, dict) and type(doc.get("schema_version")) is int
                and doc["schema_version"] == 1 and doc.get("status") == "ready")
    finally:
        writer.close()


async def probe(edge, context, port=443):
    async def verify(ip):
        try:
            return await asyncio.wait_for(local_status(ip, context, port), timeout=1.5)
        except (OSError, ValueError, RecursionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return False

    addresses = (edge.address, edge.vip) if edge.vip else (edge.address,)
    return all(await asyncio.gather(*(verify(ip) for ip in addresses)))


def replace(path, text, mode=0o600):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
            os.fchmod(fd, mode)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


class Speaker:
    def __init__(self, directory, config):
        self.child = None
        self.directory = directory
        self.path = directory / "bird.conf"
        replace(self.path, config)
        subprocess.run(["bird", "-p", "-c", self.path], check=True, timeout=3)

    def set_active(self, healthy):
        if self.child and self.child.poll() is not None:
            self.child = None
            raise RuntimeError("The local BIRD instance exited")
        if healthy and not self.child:
            # Even an unclean supervisor exit should close the BGP session.
            self.child = subprocess.Popen([
                "setpriv", "--pdeathsig", "KILL", "bird", "-f", "-c", self.path,
                "-s", self.directory / "bird.ctl", "-P", self.directory / "bird.pid"])
        if not healthy and self.child:
            self.child.terminate()
            try:
                self.child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
            self.child = None


def notify(message):
    path = os.environ.get("NOTIFY_SOCKET")
    if path:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.25)
            sock.sendto(message, "\0" + path[1:] if path.startswith("@") else path)


class Gate:
    def __init__(self, edge, directory, speaker=None):
        self.edge, self.directory, self.speaker = edge, directory, speaker
        self.successes = self.failures = self.last_success = 0
        self.active = False

    def write(self, checked, healthy):
        record = dict(schema_version=1, region=self.edge.region, node=self.edge.node,
                      address=self.edge.address, healthy=healthy, checked_at=checked, expires_at=checked + TTL)
        replace(self.directory / (self.edge.node + ".json"), json.dumps(record) + "\n")

    def update(self, ready, now):
        if now < self.last_success or now >= self.last_success + TTL:
            self.active = False
            self.successes = 0
        if ready:
            self.successes += 1
            self.failures = 0
            self.last_success = now
            self.active |= self.successes >= 3
        else:
            self.successes = 0
            self.failures += 1
            self.active &= self.failures < 2
        if self.speaker:
            self.speaker.set_active(self.active)
        self.write(self.last_success if self.active else now, self.active)

    def close(self):
        try:
            if self.speaker:
                self.speaker.set_active(False)
        finally:
            self.write(int(time.time()), False)


async def watch(gate, context):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    gate.write(int(time.time()), False)
    notify(b"READY=1")
    try:
        while not stop.is_set():
            ready = await probe(gate.edge, context)
            if stop.is_set():
                break
            gate.update(ready, int(time.time()))
            notify(b"WATCHDOG=1")
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except asyncio.TimeoutError:
                pass
    finally:
        gate.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["env", "check", "watch"])
    parser.add_argument("config", type=Path)
    parser.add_argument("node")
    parser.add_argument("--anycast", action="store_true", help="Bind the VIP and enable BGP in watch mode")
    parser.add_argument("--runtime", type=Path, default=Path("/run/celestia-edge"))
    args = parser.parse_args()
    edge = select(json.loads(args.config.read_text(), object_pairs_hook=distinct), args.node, args.anycast)
    if args.command == "env":
        for key, value in edge.bindings().items():
            print(f"{key}={value}")
        return
    context = ssl.create_default_context(cafile=edge.ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    if args.command == "check":
        sys.exit(0 if asyncio.run(probe(edge, context)) else 1)
    directory = args.runtime
    info = directory.stat()
    check(directory.resolve() == directory and info.st_uid == os.geteuid()
          and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700)
    with (directory / "edge.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        speaker = Speaker(directory, edge.bird_config()) if edge.vip else None
        asyncio.run(watch(Gate(edge, directory, speaker), context))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Regional edge unavailable: {exc}")
