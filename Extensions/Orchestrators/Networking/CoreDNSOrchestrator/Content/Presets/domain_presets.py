"""Generate a loopback-only CoreDNS specification for one reviewed DNS view."""
import argparse
import base64
import ipaddress
import json
from pathlib import Path
import re
import subprocess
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


def label(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", value),
            "expected one canonical DNS label")
    return value


def service_records(root, zones, entries, lab, *, private=False):
    require(isinstance(entries, list) and len(entries) <= 256, "invalid service inventory")
    for entry in entries:
        fields = ("server_id", "environment", "host_id", "deployment")
        keys(entry, {*fields, "addresses"})
        owner = ".".join(label(entry[k]) for k in fields)
        require(entry["deployment"] + "." + ROOT not in zones and len(owner + "." + ROOT) <= 253
                and not any(rr["name"] == owner for rr in root["records"]),
                "duplicate service, delegated deployment name or oversized name")
        host(root, owner, addresses(entry["addresses"], private=private, lab=lab))


def dkim(entry):
    keys(entry, {"algorithm", "public_key"})
    algorithm = entry["algorithm"]
    value = entry["public_key"]
    require(algorithm in ("rsa", "ed25519") and isinstance(value, str) and 1 <= len(value) <= 1024,
            "invalid DKIM public key")
    data = base64.b64decode(value, validate=True)
    require(base64.b64encode(data).decode() == value and any(data), "invalid DKIM encoding")
    if algorithm == "ed25519":
        require(len(data) == 32, "expected a 32-byte Ed25519 public key")
    else:
        # Require canonical public DER SubjectPublicKeyInfo. Reject private keys.
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        try:
            key = serialization.load_der_public_key(data)
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise ValueError("invalid DKIM public key") from exc
        require(isinstance(key, rsa.RSAPublicKey) and 2048 <= key.key_size <= 4096 and
                key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == data,
                "expected a 2048 to 4096 bit RSA public key")
    return f"v=DKIM1; k={algorithm}; p={value}"


def mail_records(zones, policies, mail):
    require(isinstance(policies, dict) and (not policies or 1 <= len(mail) <= 10),
            "SPF mx requires one to ten mail hosts")
    ports = {"imaps": 993, "submission": 587, "submissions": 465, "jmap": 443}
    for domain, policy in policies.items():
        require(domain in {ROOT, EMPLOYEE, *PARTIES["second_party"], *PARTIES["third_party"], MIRROR},
                "unmanaged mail domain")
        keys(policy, {"dmarc", "dkim", "services"})
        selectors, protocols = policy["dkim"], policy["services"]
        require(isinstance(selectors, dict) and 1 <= len(selectors) <= 8 and
                policy["dmarc"] in ("none", "quarantine", "reject") and isinstance(protocols, list)
                and len(protocols) == len(set(protocols)) and set(protocols) <= ports.keys(), "invalid mail policy")
        if domain not in zones:
            continue
        spec = zones[domain]
        record(spec, "@", "TXT", "v=spf1 mx -all")
        record(spec, "_dmarc", "TXT", "v=DMARC1; p=" + policy["dmarc"])
        for selector, key in sorted(selectors.items()):
            record(spec, label(selector) + "._domainkey", "TXT", dkim(key))
        for node in sorted(mail, key=lambda x: int(x[5:])):
            priority = int(node[5:]) * 10
            if domain != ROOT:
                record(spec, "@", "MX", f"{priority} {node}.{ROOT}")
            for protocol in sorted(protocols):
                record(spec, "_" + protocol + "._tcp", "SRV", f"{priority} 0 {ports[protocol]} {node}.{ROOT}")


def generate(config, view):
    require(view in ("public", "internal"), "expected public or internal")
    require(isinstance(config, dict) and set(config) <= {"version", "public", "internal", "lab"}
            and type(config["version"]) is int and config["version"] == 1, "expected version 1")
    lab = config.get("lab", False)
    require(type(lab) is bool, "lab must be a boolean")
    public = config["public"]
    optional = {"services", "api_aliases", "mail_policy"}
    keys(public, {"nameservers", "mail", "children", *PARTIES} | (set(public) & optional))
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
    all_mail_ips = [ip for ips in mail.values() for ip in ips]
    require(len(all_mail_ips) == len(set(all_mail_ips)), "each mail IP needs one canonical PTR target")

    internal = view == "internal"
    hosts = {}
    if internal:
        private = config["internal"]
        keys(private, {"nameservers", "hosts"} | (set(private) & {"services"}))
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
    aliases = public.get("api_aliases", [])
    require(isinstance(aliases, list) and len(aliases) <= 128 and len(set(aliases)) == len(aliases),
            "invalid API aliases")
    for alias in aliases:
        require(free_label(alias) and alias not in public_ns, "reserved API alias")
        record(api, alias, "CNAME", GATEWAY)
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
    service_records(root, zones, public.get("services", []), lab)
    if internal:
        service_records(root, zones, private.get("services", []), lab, private=True)
    mail_records(zones, public.get("mail_policy", {}), mail)
    require(len(zones) <= 32 and sum(len(z["records"]) for z in zones.values()) <= 4096,
            "result exceeds CoreDNS plan limits")
    return {"schema_version": 1, "bindAddress": "127.0.0.1",
            "listenPort": 10554 if internal else 10553, "zones": list(zones.values())}


def external(config):
    """Nameserver delegations at registrars and reverse records at address providers."""
    zones = generate(config, "public")["zones"]
    public = config["public"]
    ns = {key + "." + ROOT: ips for key, ips in public["nameservers"].items()}
    delegates = {z["name"]: {"NS": sorted(ns), "glue": ns if z["name"] == ROOT else {}}
                 for z in zones if z["name"].count(".") == 1}
    ptr = {ipaddress.ip_address(ip).reverse_pointer: node + "." + ROOT
           for node, ips in public["mail"].items() for ip in ips}
    return {"registrar": delegates, "address_provider": ptr}


def verify(config, servers, *, dig="dig"):
    expected = external(config)
    keys(servers, {"parents", "resolver", "port"})
    keys(servers["parents"], expected["registrar"])
    port = servers["port"]
    require(type(port) is int and 1 <= port <= 65535, "invalid DNS port")

    def ask(address, name, kind, recursive=False):
        ip = ipaddress.ip_address(address)
        require(str(ip) == address and "%" not in address and not ip.is_unspecified and not ip.is_multicast
                and (not config.get("lab") or ip.is_loopback), "expected an explicit DNS server IP")
        answer = subprocess.run([dig, "-r", "@" + address, "-p", str(port), "+tcp", "+tries=1", "+time=3",
                                 "+recurse" if recursive else "+norecurse", "+noall", "+comments", "+answer",
                                 "+authority", "+additional", name + ".", kind], check=True,
                                capture_output=True, timeout=6, text=True).stdout
        require("status: NOERROR," in answer, "DNS lookup failed")
        if not recursive:
            require(";; AUTHORITY SECTION:" in answer, "parent delegation referral required")
            answer = answer.split(";; AUTHORITY SECTION:", 1)[1]
        records = {}
        for line in answer.splitlines():
            fields = line.lower().split()
            if not line.startswith(";") and len(fields) == 5 and fields[2] == "in":
                records.setdefault((fields[0].rstrip("."), fields[3].upper()), set()).add(fields[4].rstrip("."))
        return records

    for domain, values in expected["registrar"].items():
        referral = ask(servers["parents"][domain], domain, "NS")
        require(referral.get((domain, "NS")) == set(values["NS"]), "unexpected delegation for " + domain)
        for name, ips in values["glue"].items():
            actual = referral.get((name, "A"), set()) | referral.get((name, "AAAA"), set())
            require(actual == set(ips), "missing or unexpected registrar glue for " + name)
    for reverse, hostname in expected["address_provider"].items():
        answers = ask(servers["resolver"], reverse, "PTR", True)
        require(answers.get((reverse, "PTR")) == {hostname}, "unexpected PTR for " + reverse)
        for ip in config["public"]["mail"][hostname.split(".")[0]]:
            address = ipaddress.ip_address(ip)
            if address.reverse_pointer == reverse:
                kind = "A" if address.version == 4 else "AAAA"
                require(ip in ask(servers["resolver"], hostname, kind, True).get((hostname, kind), set()),
                        "forward DNS mismatch for " + hostname)
    return {"delegations": len(expected["registrar"]), "ptr": len(expected["address_provider"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--view", choices=["public", "internal"])
    mode.add_argument("--external", action="store_true")
    mode.add_argument("--verify", type=Path)
    args = parser.parse_args()
    try:
        if str(args.config) == "-":
            data = sys.stdin.buffer.read(65537)
        else:
            with args.config.open("rb") as f:
                data = f.read(65537)
        require(len(data) <= 65536, "configuration too large")
        config = json.loads(data, object_pairs_hook=distinct)
        if args.verify:
            plan = verify(config, json.loads(args.verify.read_text(), object_pairs_hook=distinct))
        else:
            plan = external(config) if args.external else generate(config, args.view)
    except (ValueError, KeyError, TypeError, RecursionError, OSError, subprocess.SubprocessError, ImportError) as exc:
        print("Invalid domain inventory:", str(exc) if type(exc) is ValueError else "check template fields",
              file=sys.stderr)
        return 2
    print(json.dumps(plan, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
