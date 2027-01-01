"""Private, single-host bootstrap for the owner Plan. Never elect a distributed primary here."""
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import ipaddress
import os
from pathlib import Path
import ssl
import subprocess
import sys
import threading
import time

from dashboard import PARTIES, package_attributes
from dashboard_ops import private_directory
from dashboard_sites import authorized, delegations, DOMAIN, lookup, Conflict
from server_registry import LABEL, private_json, require, write_json

FILES = {"CELESTIA_DASHBOARD_FILE": "dashboard.json",
         "CELESTIA_SERVER_REGISTRY_CONFIG": "registry.json",
         "CELESTIA_MESH_CONTROL_FILE": "control.json"}


def observed(rules, path, stop):
    rows, authority = {}, {}
    for zone, policy in rules.items():
        if stop.is_set():
            return
        if policy["network"] == "internal":
            continue
        try:
            ns = sorted({n.lower() for n in lookup(zone, "NS")})
            if len(ns) <= 16 and all(DOMAIN.fullmatch(n) and len(n) <= 253 for n in ns):
                rows[zone] = ns
                # Resolver output is informational. It never sets write grants or delegation policy.
                if ns and all(n.endswith(".ns.cloudflare.com") for n in ns):
                    answers = lookup(zone, "SOA")
                    if len(answers) == 1:
                        parts = next(iter(answers)).split()
                        if (len(parts) == 7 and parts[0].lower().rstrip(".") in ns
                                and all(DOMAIN.fullmatch(x.lower().rstrip(".")) and len(x) <= 254 for x in parts[:2])
                                and all(x.isascii() and x.isdigit() and len(x) <= 10
                                        and int(x) <= 4294967295 for x in parts[2:])):
                            authority[zone] = " ".join(parts)
        except (OSError, ValueError, Conflict, subprocess.TimeoutExpired):
            pass
    write_json(path, dict(timestamp=int(time.time()), nameservers=rows, soa=authority))


def configure(file, root):
    cfg = private_json(file)
    secrets = file.parent
    account, address = cfg["account"], cfg["address"]
    require(ipaddress.IPv4Address(address).is_private)
    client = ssl.PEM_cert_to_DER_cert((secrets / "gateway-client.pem").read_text("ascii"))
    pin = hashlib.sha256(client).hexdigest()
    selector = dict(environment=os.environ.get("CELESTIA_CATALOG_ENVIRONMENT", "production"),
                    deployment=os.environ.get("CELESTIA_CATALOG_DEPLOYMENT", "release"))
    listener = dict(address=address, port=19444, cert=str(secrets / "primary.crt"),
                    key=str(secrets / "primary.key"), ca_file=str(secrets / "gateway-ca.pem"))
    write_json(root / "control.json", dict(**selector, schema_version=1, gateway_fingerprints=[pin],
               listener=listener, auth_origin=cfg["auth_origin"], auth_ca_file=None, operators={account: []}))
    for subdir in ("registry", "sites"):
        (root / subdir).mkdir(mode=0o700, exist_ok=True)
        private_directory(dict(directory=root / subdir))
    registry = dict(**selector, node="celestia", state_dir=str(root / "registry"),
                    lease_file=str(root / "lease.json"), bootstrap_term=1, owner_account=account)
    # A host inventory alone never enables a new listener or a peer privilege.
    # The optional dedicated client CA is deliberately separate from the gateway.
    enrollment = secrets / "server-enrollment.json"
    if os.path.lexists(enrollment):
        approval = private_json(enrollment)
        require(set(approval) == {"enabled"} and type(approval["enabled"]) is bool)
        if approval["enabled"]:
            from dashboard_servers import listener_config
            registry["listener"] = listener_config(secrets, address)
    write_json(root / "registry.json", registry)
    networks = {key: dict(party=key, label=label) for key, label in PARTIES.items()}
    sites = dict(root=str(root / "sites"), zones=cfg["zones"])
    rules = delegations(sites)
    require(len(rules) <= 32)
    for name in rules:
        authorized(sites, networks, name)
    packages = cfg["packages"]
    require(len(packages) <= 256)
    for role, image in packages.items():
        require(LABEL.fullmatch(role))
        package_attributes(image)
    advanced = secrets / "dashboard-workers.json"
    workers = private_json(advanced) if advanced.exists() else {}
    profiles = workers.get("profiles", {})
    require(set(workers) <= {"profiles", "keys", "integrations", "vpn"} and len(profiles) <= 32)
    require(type(workers.get("vpn", False)) is bool)
    if "keys" in workers:
        require(set(workers["keys"]) == {"socket", "uid"})
    if "integrations" in workers:
        sites["integrations"] = workers["integrations"]
    for key, profile in profiles.items():
        require(LABEL.fullmatch(key) and profile["network"] in networks)
        private_directory(profile)
    if os.environ.get("DNS_PGHOST"):
        for zone, rule in rules.items():
            if rule["network"] == "internal":
                continue  # never mix private records into the public owner catalog
            key = "dns-" + hashlib.sha256(zone.encode()).hexdigest()[:16]
            require(key not in profiles)
            folder = root / key
            folder.mkdir(mode=0o700, exist_ok=True)
            private_directory(dict(directory=folder))
            profiles[key] = dict(kind="dns", label=zone, zone=zone, network=rule["network"],
                                 directory=str(folder), backend="owner-postgresql",
                                 nameserver=rule["nameservers"][0].lower().rstrip("."),
                                 commands=["dns.zone", "dns.add", "dns.edit", "dns.remove", "dns.website"])
    access = dict(networks=list(networks), sites=sorted({rule["network"] for rule in rules.values()}),
                  menus=["instances", "gateways", "sites", "dns", "mail", "vpn", "certificates",
                         "fleet", "backups", "servers", "storage"], packages=True, owner_routes=True, ingress=True,
                  servers=True, storage=True,
                  keys="keys" in workers, vpn=workers.get("vpn", False), profiles={k: p["commands"] for k, p in profiles.items()})
    if (secrets / "dns.sock").is_socket():
        access.update(dns=access["sites"])
    if (secrets / "manage.sock").is_socket():
        access.update(management=True)
        if cfg.get("mail_controls") is True and "stalwart" in packages:
            access["mail"] = True
        access["menus"].extend(["keyforge", "services"])
    write_json(root / "dashboard.json", dict(schema_version=1, networks=networks, operators={account: access},
               sites=sites, operations=dict(profiles=profiles), keys=workers.get("keys"), packages=packages, catalog=cfg.get("catalog", {}),
               delegation=str(root / "delegation.json")))
    # The static origin only mounts this subdirectory read-only, without
    # access to the primary's operator ACL, credentials or command inboxes.
    write_json(root / "sites" / "origin.json", dict(sites=sites))
    return rules, profiles


def terminate(worker):
    if worker.poll() is None:
        worker.terminate()
        try:
            worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()


@contextmanager
def enabled(root=Path("/state/dashboard")):
    config = os.environ.get("CELESTIA_OWNER_DASHBOARD")
    if not config:
        yield
        return
    require(not any(os.environ.get(k) for k in (*FILES, "CELESTIA_MESH_SYNC_CONFIG")))
    require(Path(config).is_absolute())
    root.mkdir(mode=0o700, exist_ok=True)
    private_directory(dict(directory=root))
    with ExitStack() as stack:
        lock = os.open(root, os.O_DIRECTORY)
        stack.callback(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rules, profiles = configure(Path(config), root)
        for key, name in FILES.items():
            os.environ[key] = str(root / name)
            stack.callback(os.environ.pop, key, None)
        stop = threading.Event()

        def renew():
            write_json(root / "lease.json", dict(primary="celestia", term=1, expires_at=int(time.time()) + 15))

        def maintain():
            while not stop.wait(4):
                renew()

        def observe():
            while not stop.is_set():
                observed(rules, root / "delegation.json", stop)
                stop.wait(45)

        renew()
        stack.callback((root / "lease.json").unlink, missing_ok=True)
        for fn in (maintain, observe):
            thread = threading.Thread(target=fn, daemon=True)
            thread.start()
            stack.callback(thread.join)
        stack.callback(stop.set)
        for key in profiles:
            worker = subprocess.Popen([sys.executable, str(Path(__file__).with_name("dashboard_ops_worker.py")), key])
            stack.callback(terminate, worker)
        yield
