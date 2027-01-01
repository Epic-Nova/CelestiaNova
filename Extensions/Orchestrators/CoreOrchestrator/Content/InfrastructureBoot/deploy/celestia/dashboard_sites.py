"""Static release manager. Only predelegated zones can become project names."""
import base64
import concurrent.futures
import dashboard_inject
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import fcntl
from contextlib import contextmanager, suppress
import time
import zipfile

from server_registry import private_json, write_json

LIMIT = 16 * 1024 * 1024
BLOCK = 10752
DIGEST = re.compile(r"[0-9a-f]{64}")
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .@+-]{0,126}")

@contextmanager
def locked(path):
    # Bound waiting and serialize independent Primary processes using one root.
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Conflict from exc
        yield
    finally:
        os.close(fd)


MAX_SITES = 128
MAX_RELEASES = 6


class Conflict(Exception):
    pass


def check(ok):
    if not ok:
        raise ValueError("Invalid site or artifact")


def directory(cfg):
    root = Path(cfg["root"])
    mode = root.lstat()
    check(root.is_absolute() and root.resolve(strict=True) == root
          and stat.S_ISDIR(mode.st_mode) and mode.st_uid == os.geteuid()
          and stat.S_IMODE(mode.st_mode) == 0o700)
    return root


def delegations(cfg):
    # A mixed-case or absolute child zone must still block inherited grants
    # from its parent. Reject ambiguous duplicate declarations.
    rules = {}
    for raw, policy in cfg["zones"].items():
        zone = raw.lower().removesuffix(".")
        check(raw.isascii() and len(zone) <= 144 and DOMAIN.fullmatch(zone) and zone not in rules)
        check(re.fullmatch(r"[a-zA-Z0-9._:-]{1,149}", policy["network"]))
        rules[zone] = policy
    return rules


def authorized(cfg, networks, domain):
    return _authorized(delegations(cfg), networks, domain)


def _authorized(zones, networks, domain):
    check(len(domain) <= 144 and DOMAIN.fullmatch(domain))
    zone = domain
    while zone not in zones:
        if "." not in zone:
            raise PermissionError
        zone = zone.split(".", 1)[1]
    policy = zones[zone]
    if policy["network"] not in networks or not (domain == zone or policy.get("subdomains") is True):
        raise PermissionError
    names, ips = policy["nameservers"], policy["addresses"]
    check(isinstance(names, list) and 1 <= len(names) <= 16 and
          all(isinstance(n, str) and n.isascii() for n in names))
    names = sorted({n.lower().removesuffix(".") for n in names})
    check(all(len(n) <= 253 and DOMAIN.fullmatch(n) for n in names))
    # Keep the staged CoreDNS SOA independent of the current public delegation.
    if "cloudflare_nameservers" in policy:
        pair = policy["cloudflare_nameservers"]
        check(policy["network"] != "internal" and isinstance(pair, list) and len(pair) == 2
              and all(isinstance(n, str) and DOMAIN.fullmatch(n) and n.endswith(".ns.cloudflare.com")
                      and n.count(".") == 3 for n in pair) and pair[0] != pair[1])
        names = sorted(pair)
    # Match the DNS worker's address limit. Scoped addresses aren't DNS data.
    check(isinstance(ips, list) and 1 <= len(ips) <= 16 and
          all(isinstance(i, str) and "%" not in i for i in ips))
    ips = {ipaddress.ip_address(i) for i in ips}
    check(all(not i.is_unspecified and not i.is_multicast for i in ips))
    return dict(zone=zone, network=policy["network"], nameservers=names, addresses=sorted(map(str, ips)))


def zone_summary(zones):
    # A single schema attribute is bounded in both clients. Never split a name.
    text = ", ".join(zones)
    if len(text) <= 8192:
        return text
    shown = []
    used = 0
    for name in zones:
        if used + len(name) + 2 + len(" (+%d more)" % len(zones)) > 8192:
            break
        shown.append(name)
        used += len(name) + 2
    return ", ".join(shown) + " (+%d more)" % (len(zones) - len(shown))


def profile(cfg, networks, rid):
    return _profile(directory(cfg), delegations(cfg), networks, rid)


def _profile(root, zones, networks, rid):
    kind, domain = rid.split(":", 1)
    check(kind == "site")
    spec = _authorized(zones, networks, domain)
    path = root / domain
    if not path.is_dir() or path.is_symlink():
        raise PermissionError
    mode = path.stat()
    if mode.st_uid != os.geteuid() or mode.st_mode & 0o022:
        raise PermissionError
    doc = private_json(path / "site.json")
    if doc["network"] != spec["network"]:
        # Reassigning DNS does not transfer the previous tenant's releases.
        raise PermissionError
    return path, doc, spec


def lookup(name, record):
    # The configured recursive resolver is the trust boundary for public DNS.
    result = subprocess.run(["dig", "+short", "+tries=1", "+time=1", "+nosearch", name + ".", record],
                            capture_output=True, timeout=1.6, check=False, env={"PATH": "/usr/bin:/bin"})
    if result.returncode:
        raise Conflict
    return {s.strip('"').rstrip(".") for s in result.stdout.decode("ascii").splitlines() if s}


def verify(domain, doc, spec):
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        ns, a, aaaa, txt = [pool.submit(lookup, name, record) for name, record in
                            [(spec["zone"], "NS"), (domain, "A"), (domain, "AAAA"), ("_celestia." + domain, "TXT")]]
        if (set(spec["nameservers"]) != {x.lower() for x in ns.result()}
                or set(spec["addresses"]) != a.result() | aaaa.result()
                or doc["challenge"] not in txt.result()):
            raise Conflict


def action(key, label, fields=None, danger=False):
    return dict(id="site." + key, label=label, fields=fields or [], danger=danger)


def live(path, doc):
    digest = doc.get("active", "")
    check(not digest or (DIGEST.fullmatch(digest) and digest in doc["releases"] and digest in doc["published"]))
    return digest


def installed_sources(cfg, domain):
    # A Plan route is fixed at provisioning. Never turn user input into a Git fetch
    # or redirect one tenant's hostname to another tenant's private container.
    result = {}
    for role, item in cfg.get("installed", {}).items():
        if item.get("domain") != domain:
            continue
        if not cfg.get("browse") or role not in ("novaverse", "document-center", "portfolio-web", "studio-web"):
            raise PermissionError
        check(not result and re.fullmatch(r"sha256:[0-9a-f]{64}", item["digest"]))
        result["package:" + role] = item["digest"]
        if item.get("repository") and re.fullmatch("[0-9a-f]{40}", item.get("ref", "")):
            result["git:" + role] = item["ref"]
    return result


def plan_site(cfg, networks, role, domain, pin, owner):
    """Expose the installed listener without conferring release or DNS rights."""
    private = role in ("network-portal", "stalwart")
    if private and not owner or len(domain) > 253 or not DOMAIN.fullmatch(domain):
        return None
    rules = delegations(cfg)
    attrs = [("Domain", domain), ("Service", role), ("Deployment", "Plan-managed container"),
             ("Pinned revision", pin)]
    network = "internal"
    if any(domain == zone or domain.endswith("." + zone) for zone in rules):
        # A child delegation or restricted subdomain must also hide the Plan
        # route. Falling back to an accessible parent would bypass that grant.
        try:
            spec = _authorized(rules, networks, domain)
        except (ValueError, PermissionError):
            return None
        if not private:
            network = spec["network"]
        attrs.append(("Zone", spec["zone"]))
    elif not owner:
        return None
    if private:
        path = "/admin/" if role == "stalwart" else "/network/control/"
        attrs.extend([("VPN URL", "https://" + domain + path), ("VPN IP", "10.77.240.1"),
                      ("VPN profile", "owner.conf"), ("VPN scope", "Private")])
    else:
        attrs.append(("Public URL", "https://" + domain + "/"))
    return dict(id="plan-site:" + role, network=network, section="sites", kind="Plan website",
                name=domain, status="unknown", detail=domain,
                attributes=[dict(label=k, value=v) for k, v in attrs], actions=[])


def view(cfg, networks):
    root = directory(cfg)
    rows = []
    rules = delegations(cfg)
    # Provide exact source bindings for *new* domains. A parent delegation
    # does not authorize an installed package on a restricted child zone.
    bindings = {}
    if cfg.get("browse"):
        for item in cfg.get("installed", {}).values():
            domain = item.get("domain")
            if not isinstance(domain, str) or not domain:
                continue
            try:
                spec = _authorized(rules, networks, domain)
                keys = installed_sources(cfg, domain)
            except (PermissionError, ValueError):
                continue
            if not (root / domain).exists():
                bindings.setdefault(spec["network"], set()).update(keys)
    for network in sorted(networks):
        zones = sorted(z for z, rule in rules.items() if rule["network"] == network)
        if zones:
            attributes = [dict(label="Delegated zones", value=zone_summary(zones))]
            if cfg.get("browse"):
                attributes.append(dict(label="Authorized sources", value=",".join(sorted(bindings.get(network, ())))))
            rows.append(dict(id="onboarding:" + network, network=network, section="sites", kind="New site",
                             name="Add a website", status="unknown", detail="Register a domain or subdomain",
                             attributes=attributes,
                             actions=[action("create", "New site", [
                                 dict(id="domain", type="text", label="Domain", required=True, max=144),
                                 dict(id="name", type="text", label="Project name", required=True, max=60)])]))
    for folder in sorted(root.iterdir()):
        if len(folder.name) > 144 or not DOMAIN.fullmatch(folder.name):
            continue
        rid = "site:" + folder.name
        try:
            path, doc, spec = _profile(root, rules, networks, rid)
            choices = installed_sources(cfg, folder.name)
        except (PermissionError, FileNotFoundError):
            continue
        active, candidate = live(path, doc), doc["candidate"]
        previous = [d for d in doc.get("published", []) if d != active and d != candidate and d in doc["releases"]]
        actions = [action("verify", "Check DNS"),
                   action("stage", "Upload release", [
                       dict(id="artifact", label="Built website (.zip or .html)", type="archive", required=True),
                       *dashboard_inject.fields(cfg)])]
        if candidate and candidate != active and doc["verified"]:
            actions.append(action("publish", "Publish release"))
        if previous and doc["verified"]:
            actions.append(action("rollback", "Roll back", [
                dict(id="release", label="Previous release", type="select", required=True, options=previous)], True))
        if active:
            actions.append(action("suspend", "Suspend site", danger=True))
        attrs = [("Domain", folder.name), ("Zone", spec["zone"]), ("Nameservers", ", ".join(spec["nameservers"])),
                 ("A / AAAA", ", ".join(spec["addresses"])), ("TXT _celestia", doc["challenge"]),
                 ("DNS checked", time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(doc["verified"]))
                  if doc["verified"] else "Pending"),
                 ("Staged", candidate or "None"), ("Live release", active or "None"),
                 ("Revision", str(doc["revision"]))]
        if choices:
            source = doc.get("assignment", {})
            linked = choices.get(source.get("source")) == source.get("pin") and bool(source.get("pin"))
            actions = [actions[0], action("assign", "Assign source", [
                dict(id="source", label="Installed package or Git build", type="select", required=True,
                     options=list(choices))])]
            attrs = [(k,v) for k,v in attrs if k not in ("Staged", "Live release")]
            attrs.append(("Assigned source", source["source"] if linked else "Unassigned"))
            attrs.append(("Deployment", "Plan-managed container"))
            # installed_sources checks the exact host and the immutable
            # package digest. Assignment tracks the separate DNS verification.
            attrs.append(("Service", next(iter(choices)).split(":", 1)[1]))
            if linked:
                attrs.append(("Pinned revision", source["pin"]))
        if (choices or active) and spec["network"] != "internal":
            attrs.append(("Public URL", "https://" + folder.name + "/"))
        for event in doc.get("history", []):
            stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(event["timestamp"]))
            attrs.append((event["action"].capitalize() + " · " + event["release"][:12], stamp))
        rows.append(dict(id=rid, network=spec["network"], section="sites", kind="Application website" if choices else "Static website",
                         name=doc["name"], status="healthy" if (linked if choices else active) else "degraded", detail=folder.name,
                         attributes=[dict(label=k, value=v) for k, v in attrs], actions=actions))
    return rows


def upload_paths(path, account):
    check(isinstance(account, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", account))
    return path / ("upload-" + account), path / ("upload-" + account + ".json")


@contextmanager
def open_upload(slot, write=False, create=False):
    flags = os.O_WRONLY | os.O_APPEND if write else os.O_RDONLY
    if create:
        flags |= os.O_CREAT
    try:
        fd = os.open(slot, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except FileNotFoundError as exc:
        raise Conflict from exc
    with os.fdopen(fd, "ab" if write else "rb") as stream:
        attrs = os.fstat(fd)
        check(stat.S_ISREG(attrs.st_mode) and attrs.st_uid == os.geteuid()
              and attrs.st_nlink == 1 and not attrs.st_mode & 0o022)
        yield stream, attrs.st_size


def verified_upload(path, account, digest):
    # Called under the site lock both before issuing a ticket and before
    # extraction. A partial upload or another account's slot is never usable.
    slot, meta = upload_paths(path, account)
    try:
        record = private_json(meta)
    except FileNotFoundError as exc:
        raise Conflict from exc
    check(set(record) == {"total", "format"} and record["format"] in ("html", "zip")
          and type(record["total"]) is int and 0 < record["total"] <= LIMIT)
    with open_upload(slot) as (stream, size):
        if size != record["total"] or hashlib.sha256(stream.read(size + 1)).hexdigest() != digest:
            raise Conflict
    return dict(account=account, sha256=digest, **record)


def upload(cfg, networks, account, msg):
    path, _, _ = profile(cfg, networks, msg["id"])
    if installed_sources(cfg, path.name):
        raise PermissionError
    total, offset, fmt = msg["total"], msg["offset"], msg["format"]
    check(fmt in ("html", "zip") and type(total) is int and 0 < total <= LIMIT
          and type(offset) is int and 0 <= offset < total)
    check(isinstance(msg["data"], str) and len(msg["data"]) <= BLOCK * 4 // 3)
    part = base64.b64decode(msg["data"], validate=True)
    check(len(part) == min(BLOCK, total-offset))
    # One bounded staging slot per account and site. Uploads never touch live files.
    with locked(path):
        slot, meta = upload_paths(path, account)
        record = dict(total=total, format=fmt)
        with open_upload(slot, write=True, create=(offset == 0)) as (out, size):
            if offset == 0:
                out.truncate(0)
                write_json(meta, record)
            elif size != offset or offset % BLOCK or private_json(meta) != record:
                raise Conflict
            out.write(part)
        result = dict(offset=offset + len(part))
        if result["offset"] == total:
            with open_upload(slot) as (stream, size):
                if size != total:
                    raise Conflict
                result["artifact"] = hashlib.sha256(stream.read(total + 1)).hexdigest()
        return result


def expand(source, fmt, output):
    if fmt == "html":
        source.read_bytes().decode("utf-8")
        shutil.copyfile(source, output / "index.html")
        return
    with zipfile.ZipFile(source) as bundle:
        entries = bundle.infolist()
        check(0 < len(entries) <= 2048 and sum(e.file_size for e in entries) <= 48 * 1024 * 1024)
        for e in entries:
            parts = e.filename.rstrip("/").split("/")
            check(len(parts) <= 12 and len(e.filename) <= 240 and not e.flag_bits & 1 and
                  e.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                  and all(FILE.fullmatch(p) and not p.endswith((".", " ")) for p in parts)
                  and stat.S_IFMT(e.external_attr >> 16) in (0, stat.S_IFDIR, stat.S_IFREG))
            if e.is_dir():
                continue
            item = output.joinpath(*parts)
            check(item.suffix.lower() not in {".php", ".cgi", ".pem", ".key", ".pfx", ".sql", ".env", ".py", ".sh"})
            item.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(e) as src, item.open("xb") as dst:
                shutil.copyfileobj(src, dst, 65536)
    check((output / "index.html").is_file() and (output / "index.html").stat().st_size > 0)


def prepare(cfg, networks, account, rid, command, fields):
    if command == "site.create":
        domain, name = fields["domain"].lower().strip(), fields["name"].strip()
        spec = authorized(cfg, networks, domain)
        check(fields["domain"].isascii() and rid == "onboarding:" + spec["network"]
              and 1 <= len(name) <= 60 and name.isprintable())
        installed_sources(cfg, domain)
        if (directory(cfg) / domain).exists():
            raise Conflict
        return ("Register " + domain + " in " + spec["network"] + " and issue a DNS challenge.",
                dict(command=command, domain=domain, name=name, spec=spec))
    path, doc, spec = profile(cfg, networks, rid)
    choices = installed_sources(cfg, path.name)
    if command == "site.assign":
        source = fields["source"]
        check(source in choices and not live(path, doc))
        pin = choices[source]
        return (f"Verify DNS and link {path.name} to {source} · {pin}. The installed container keeps serving traffic.",
                dict(command=command, rid=rid, revision=doc["revision"], spec=spec, digest=pin, source=source))
    if choices and command != "site.verify":
        raise PermissionError
    caption = {"site.verify": "Check delegation, addresses and TXT for", "site.stage": "Stage files for",
               "site.publish": "Switch live release for", "site.rollback": "Restore a previous release for",
               "site.suspend": "Remove the live release of"}[command]
    digest = fields.get("artifact", "") if command == "site.stage" else (
        fields.get("release", "") if command == "site.rollback" else doc["candidate"])
    if command in ("site.stage", "site.publish", "site.rollback"):
        check(DIGEST.fullmatch(digest))
    if command == "site.rollback":
        check(digest in doc["releases"] and digest in doc.get("published", []))
    state = dict(command=command, rid=rid, revision=doc["revision"], digest=digest, fields=fields, spec=spec)
    selection = ""
    if command == "site.stage":
        with locked(path):
            upload = verified_upload(path, account, digest)
        state["upload"] = upload
        selection = f' · {upload["format"].upper()} · {upload["total"]} bytes'
        additions = dashboard_inject.selection(cfg, fields)
        selection += "".join(" · " + k + " → " + (v["page"] or "automatic") for k, v in additions.items())
    return caption + " " + path.name + ((" · " + digest) if digest else "") + selection, state


def confirm(cfg, networks, account, state, guard=lambda: None):
    command = state["command"]
    if command == "site.create":
        domain = state["domain"]
        spec = authorized(cfg, networks, domain)
        check(spec == state["spec"])
        installed_sources(cfg, domain)
        root = directory(cfg)
        with locked(root):
            if (root / domain).exists() or len(list(root.iterdir())) >= MAX_SITES:
                raise Conflict
            with tempfile.TemporaryDirectory(dir=root, prefix=".new-") as temp:
                work = Path(temp)
                (work / "releases").mkdir()
                write_json(work / "site.json", dict(name=state["name"], network=spec["network"],
                           challenge="nova-" + secrets.token_urlsafe(24), verified=0, revision=1,
                           candidate="", active="", published=[], releases=[]))
                guard()
                work.rename(root / domain)
        return "Site created. Set the DNS records shown in the project."
    path, doc, spec = profile(cfg, networks, state["rid"])
    if command in ("site.assign", "site.verify", "site.publish", "site.rollback"):
        verify(path.name, doc, spec)
    with locked(path):
        path, doc, spec = profile(cfg, networks, state["rid"])
        if state["revision"] != doc["revision"] or spec != state["spec"]:
            raise Conflict
        digest = state["digest"]
        old = None
        if command == "site.stage":
            if state["upload"]["account"] != account:
                raise PermissionError
            slot, metadata = upload_paths(path, account)
            meta = verified_upload(path, account, digest)
            if meta != state["upload"]:
                raise Conflict
            additions = dashboard_inject.selection(cfg, state["fields"])
            if additions:
                # The same source can produce distinct immutable builds.
                choices = json.dumps(additions, sort_keys=True, separators=(",", ":"))
                digest = hashlib.sha256(("nova-site-v1:" + digest + ":" + choices).encode()).hexdigest()
            destination = path / "releases" / digest
            if not destination.exists():
                with tempfile.TemporaryDirectory(dir=path, prefix=".extract-") as temp:
                    try:
                        expand(slot, meta["format"], Path(temp))
                        if additions:
                            dashboard_inject.apply(cfg, state["fields"], Path(temp))
                    except (zipfile.BadZipFile, RuntimeError, FileExistsError, NotADirectoryError) as error:
                        raise ValueError("Invalid package") from error
                    guard()
                    Path(temp).rename(destination)
            doc["candidate"] = digest
            doc["releases"] = list(dict.fromkeys([digest] + doc["releases"]))
            if len(doc["releases"]) > MAX_RELEASES:
                old = next(x for x in reversed(doc["releases"]) if x != live(path, doc))
                doc["releases"].remove(old)
                doc["published"] = [d for d in doc["published"] if d != old]
        elif command == "site.assign":
            if installed_sources(cfg, path.name).get(state["source"]) != digest or live(path, doc):
                raise Conflict
            doc["assignment"] = dict(source=state["source"], pin=digest)
            doc["verified"] = int(time.time())
        elif command == "site.verify":
            doc["verified"] = int(time.time())
        elif command == "site.suspend":
            doc["candidate"] = live(path, doc)
            doc["active"] = ""
        elif command in ("site.publish", "site.rollback"):
            check(doc["verified"] and digest in doc["releases"] and (path / "releases" / digest).is_dir())
            if command == "site.publish":
                check(doc["candidate"] == digest)
            else:
                check(digest in doc["published"] and digest != doc["active"])
            doc["active"] = digest
            doc["published"] = list(dict.fromkeys([digest] + doc["published"]))
            doc["candidate"] = ""
            doc["verified"] = int(time.time())
        else:
            raise PermissionError
        doc["revision"] += 1
        if command in ("site.stage", "site.publish", "site.rollback", "site.suspend"):
            event = dict(action=command.split(".")[1], release=(doc["candidate"] or doc["active"]),
                         timestamp=int(time.time()))
            doc["history"] = ([event] + doc.get("history", []))[:6]
        guard()
        write_json(path / "site.json", doc)
        # Only remove files once the revision and the active release have
        # been committed together by atomic rename.
        if command == "site.stage":
            with suppress(OSError):
                slot.unlink()
                metadata.unlink()
            if old:
                with suppress(OSError):
                    shutil.rmtree(path / "releases" / old)
    return {"site.assign": "Installed application linked. DNS verified.", "site.stage": "Release staged. Live content is unchanged.", "site.verify": "DNS verified.",
            "site.suspend": "Website suspended."}.get(command, "Published release " + digest[:12] + ".")
