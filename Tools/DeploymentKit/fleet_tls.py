"""Private transport for the update broker. No public DNS or plaintext fallback."""
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess

CIPHER = "TLS_AES_256_GCM_SHA384"
VPN_RANGES = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


def ip_json(*args):
    return json.loads(subprocess.check_output(["ip", "-j", *args], timeout=5))


def vpn_endpoint(broker):
    """Pin the IP independently of the DNS identity used for TLS verification."""
    address = ipaddress.ip_address(broker["vpn_ip"])
    dev = broker["interface"]
    if (not any(address in network for network in VPN_RANGES)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}", dev)):
        raise ValueError("Invalid WireGuard endpoint")
    link, = ip_json("-details", "link", "show", "dev", dev)
    route, = ip_json("route", "get", str(address))
    if (link.get("linkinfo", {}).get("info_kind") != "wireguard"
            or "UP" not in link.get("flags", ()) or route.get("dev") != dev):
        raise PermissionError("Update broker requires an active WireGuard route")
    return str(address), dev


class BrokerSocket(ssl.SSLSocket):
    def do_handshake(self, *args, **kwargs):
        super().do_handshake(*args, **kwargs)
        # Python before 3.15 cannot restrict TLS 1.3 suites via set_ciphers.
        # Reject a different selection before Pika can send an AMQP login.
        if self.version() != "TLSv1.3" or self.cipher()[0] != CIPHER:
            raise ssl.SSLError("Unexpected update transport")


class BrokerContext(ssl.SSLContext):
    sslsocket_class = BrokerSocket

    def wrap_socket(self, sock, *args, **kwargs):
        # Keep the connection bound to the tunnel even if routes change.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, self.interface.encode() + b"\0")
        return super().wrap_socket(sock, *args, **kwargs)


def transport(broker):
    address, dev = vpn_endpoint(broker)
    hostname = broker["host"]
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{0,62}", hostname):
        raise ValueError("Expected an internal broker DNS name")
    if Path(broker["key"]).stat().st_mode & 0o077:
        raise PermissionError("Client key must be owner-only")
    ctx = BrokerContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.interface = dev
    ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.hostname_checks_common_name = False
    if hasattr(ctx, "set_ciphersuites"):
        ctx.set_ciphersuites(CIPHER)
    ctx.load_verify_locations(cafile=broker["ca_file"])
    ctx.load_cert_chain(broker["cert"], broker["key"])
    return address, ctx
