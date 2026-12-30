"""Generate a loopback-only CoreDNS specification for one reviewed DNS view."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import sys

ROOT = "epicnova.net"
API = "api." + ROOT
NETWORK = "network." + ROOT
EMPLOYEE = "employee." + ROOT
GATEWAY = "gateway." + API
PORTAL = "portal." + ROOT
SHARED = "slow-motion-dogs.de"
MIRROR = "floetztalspitze.de"
PARTIES = {
    "first_party": (ROOT, EMPLOYEE, GATEWAY, PORTAL),
    "second_party": ("simsalabim.studio", "auroradreams.studio"),
    "third_party": ("frafdochtom.de", SHARED),
}
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
EXAMPLES = tuple(map(ipaddress.ip_network, ("192.0.2.0/24", "198.51.100.0/24",
                                             "203.0.113.0/24", "2001:db8::/32")))
FIXED = {"database", "redis", "rabbitmq", "vpn"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def distinct(entries):
    data = dict(entries)
    require(len(entries) == len(data), "duplicate configuration key")
    return data


def keys(obj, names):
    require(isinstance(obj, dict) and set(obj) == set(names),
            "expected exactly " + ", ".join(sorted(names)))


def service(label):
    return re.fullmatch(r"(?:gtw|mlsrv)[1-9][0-9]{0,2}", label)


def free_label(label):
    return (re.fullmatch(r"[a-z][a-z0-9-]{0,30}[a-z0-9]|[a-z]", label)
            and label not in FIXED | {"network", "employee", "api", "portal", "www", "gateway",
                                       "auth", "dns", "dns2"}
            and not service(label))


def addresses(values, *, private=False, lab=False):
    require(isinstance(values, list) and 1 <= len(values) <= 16,
            "supply between 1 and 16 operator addresses per host")
    result = []
    for value in values:
        require(isinstance(value, str) and "%" not in value, "address must be an unscoped IP")
        ip = ipaddress.ip_address(value)
        require(str(ip) == value and value not in result and not ip.is_multicast and not ip.is_reserved
                and not getattr(ip, "ipv4_mapped", None), "invalid or repeated IP")
        if private:
            require(any(ip in network for network in PRIVATE), "internal addresses must be RFC1918 or ULA")
        elif lab:
            require(any(ip in network for network in EXAMPLES), "use only documentation addresses in lab mode")
        else:
            require(ip.is_global and not ip.is_loopback and not ip.is_link_local
                    and not any(ip in network for network in EXAMPLES), "public address required")
        result.append(value)
    return result


def servers(config, private, lab):
    raw = config["nameservers"]
    require(isinstance(raw, dict) and len(raw) == 2, "two distinct nameservers required")
    if private:
        keys(raw, {"dns", "dns2"})
        primary = "dns"
    else:
        require("mirai" in raw and all(map(free_label, raw)), "expected mirai and one other NS label")
        primary = "mirai"
    first, second = sorted(raw, key=lambda n: n != primary)
    ns = {n: addresses(raw[n], private=private, lab=lab) for n in (first, second)}
    require(set(ns[first]).isdisjoint(ns[second]), "nameservers must have distinct addresses")
    return ns


def record(zone, name, kind, value):
    zone["records"].append({"name": name, "type": kind, "value": value})


def host(zone, name, ips):
    for ip in ips:
        record(zone, name, "AAAA" if ":" in ip else "A", ip)


def zone(domain, ns, *, parent=None):
    """The C++ plan already emits the first apex NS and SOA."""
    authority = domain if domain == ROOT or parent else ROOT
    spec = {"name": domain, "primaryNameServer": next(iter(ns)) + "." + authority,
            "responsibleMailbox": "hostmaster." + ROOT, "ttl": 300, "records": []}
    for number, (label, ips) in enumerate(ns.items()):
        fqdn = label + "." + authority
        if number:
            record(spec, "@", "NS", fqdn)
        if domain == authority:
            host(spec, label, ips)
        if parent:
            child = domain.split(".", 1)[0]
            record(parent, child, "NS", fqdn)
            host(parent, label + "." + child, ips)
    return spec


def website(spec, ips):
    host(spec, "@", ips)
    record(spec, "www", "CNAME", spec["name"])


def generate(config, view):
    require(view in ("public", "internal"), "expected public or internal")
    require(isinstance(config, dict) and set(config) <= {"version", "public", "internal", "lab"}
            and type(config["version"]) is int and config["version"] == 1, "expected version 1")
    lab = config.get("lab", False)
    require(type(lab) is bool, "lab must be a boolean")
    public = config["public"]
    keys(public, {"nameservers", "mail", "children", *PARTIES})
    ns = public_ns = servers(public, False, lab)
    sites = {}
    for key, domains in PARTIES.items():
        keys(public[key], domains)
        for domain in domains:
            sites[domain] = addresses(public[key][domain], lab=lab)
    sites[MIRROR] = sites[SHARED]
    mail = public["mail"]
    require(isinstance(mail, dict) and len(mail) <= 64, "invalid mail map")
    for label, ips in mail.items():
        require(re.fullmatch(r"mlsrv[1-9][0-9]{0,2}", label), "expected numbered mlsrv label")
        addresses(ips, lab=lab)

    internal = view == "internal"
    hosts = {}
    if internal:
        private = config["internal"]
        keys(private, {"nameservers", "hosts"})
        ns = servers(private, True, lab)
        hosts = private["hosts"]
        require(isinstance(hosts, dict) and len(hosts) <= 64
                and FIXED | {"gtw1", "mlsrv1"} <= hosts.keys()
                and all(k in FIXED or service(k) for k in hosts), "invalid internal service names")
        for ips in hosts.values():
            addresses(ips, private=True)

    root = zone(ROOT, ns)
    website(root, sites[ROOT])
    host(root, "portal", sites[PORTAL])
    for label in sorted(mail, key=lambda x: int(x[5:])):
        if label not in hosts:
            host(root, label, mail[label])
        record(root, "@", "MX", f"{int(label[5:])*10} {label}.{ROOT}")
    api = zone(API, ns, parent=root)
    host(api, "gateway", sites[GATEWAY])
    record(api, "auth", "CNAME", GATEWAY)
    employee = zone(EMPLOYEE, ns, parent=root)
    website(employee, sites[EMPLOYEE])
    zones = {ROOT: root, API: api, EMPLOYEE: employee}
    if internal:
        # Preserve the publicly registered NS names inside the private parent.
        for label, ips in public_ns.items():
            host(root, label, ips)
        network = zone(NETWORK, ns, parent=root)
        zones[NETWORK] = network
        for label, ips in sorted(hosts.items()):
            # Direct A/AAAA also works for MX targets and avoids a cross-zone CNAME chase.
            host(network, label, ips)
            host(root, label, ips)
    else:
        for domain in (*PARTIES["second_party"], *PARTIES["third_party"], MIRROR):
            zones[domain] = zone(domain, ns)
            website(zones[domain], sites[domain])

    children = public["children"]
    require(isinstance(children, dict) and len(children) <= 24, "too many delegated child domains")
    for child, ips in sorted(children.items()):
        label, sep, parent = child.partition(".")
        require(sep and free_label(label) and label not in public_ns and parent in (
            ROOT, *PARTIES["second_party"], *PARTIES["third_party"], MIRROR),
            "invalid, reserved or unsupported delegation")
        addresses(ips, lab=lab)
        if parent in zones:
            zones[child] = zone(child, ns, parent=zones[parent])
            website(zones[child], ips)
    require(len(zones) <= 32 and sum(len(z["records"]) for z in zones.values()) <= 4096,
            "result exceeds CoreDNS plan limits")
    return {"schema_version": 1, "bindAddress": "127.0.0.1",
            "listenPort": 10554 if internal else 10553, "zones": list(zones.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--view", choices=["public", "internal"], required=True)
    args = parser.parse_args()
    try:
        if str(args.config) == "-":
            data = sys.stdin.buffer.read(65537)
        else:
            with args.config.open("rb") as f:
                data = f.read(65537)
        require(len(data) <= 65536, "configuration too large")
        plan = generate(json.loads(data, object_pairs_hook=distinct), args.view)
    except (ValueError, KeyError, TypeError, RecursionError, OSError) as exc:
        print("Invalid domain inventory:", str(exc) if type(exc) is ValueError else "check template fields",
              file=sys.stderr)
        return 2
    print(json.dumps(plan, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
