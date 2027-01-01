"""One private command worker per operator profile. See dashboard_ops.md."""
import argparse
import datetime
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from dashboard_ops import (DNS_SNAPSHOT_LIMIT, BUSY, START_WITHIN, Conflict, binding, digest, inputs_for, lease,
                           locked, optional, private_directory)
from server_registry import LABEL, private_json, require, write_json

RECORDS = "A AAAA CNAME MX NS TXT CAA SRV PTR DNAME TLSA SSHFP DS".split()
SOA = {"ttl": 3600, "refresh": 3600, "retry": 600, "expire": 604800, "minimum": 300}
CONTROL = Path("Extensions/Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/coordinator.py")
BACKUP = Path("Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/data-protection/protect.py")


def field(key, label, value=None, *, options=None, bounds=None, length=253):
    f = dict(id=key, label=label, type="text", required=True)
    if options:
        f.update(type="select", options=list(options))
    elif bounds:
        f.update(type="number", min=bounds[0], max=bounds[1])
    else:
        f["max"] = length
    if value is not None:
        f["value"] = str(value)
    return f


def action(key, label, *fields, danger=False):
    return dict(id=key, label=label, fields=list(fields), danger=danger)


def attributes(pairs):
    return [{"label": str(key), "value": str(value)} for key, value in pairs]


def run(argv, cwd, env, timeout):
    # No shell, inherited stdin or forwarding of diagnostics into the operator API.
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.DEVNULL, start_new_session=True) as proc:
            try:
                require(proc.wait(timeout=timeout) == 0)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                raise
        require(output.tell() <= 8 * 1024 * 1024)
        output.seek(0)
        rows = [json.loads(line) for line in output if line.startswith(b"{")]
        require(len(rows) == 1 and isinstance(rows[0], dict) and rows[0].get("status") != "failed")
        return rows[0]


class Target:
    """The CLI executable, script, flags and destination are never chosen by clients."""

    def __init__(self, runtime, profile):
        self.runtime = runtime
        self.p = profile
        self.root = private_directory(profile)
        self.environment = dict(os.environ, CELESTIA_LOG_DIRECTORY=str(self.root / "logs"),
                                CELESTIA_RUNTIME_ROOT=str(self.root / "runtime"))
        for k in ("CELESTIA_DASHBOARD_FILE", "CELESTIA_SERVER_REGISTRY_CONFIG", "CELESTIA_MESH_CONTROL_FILE"):
            self.environment.pop(k, None)
        self.status = "healthy"
        self.fields, self.actions = [], []

    def cli(self, extension, *args, data=None):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            argv = [self.runtime / "bin/CelestiaNova", "--run-once", "--load-extension", extension,
                    "--status-file", Path(tmp) / "status.json", *args]
            if data is not None:
                path = Path(tmp) / "request.json"
                with path.open("x") as f:
                    os.fchmod(f.fileno(), 0o600)
                    json.dump(data, f)
                argv.insert(7, path)
            return run(argv, self.runtime, self.environment, 310)

    def script(self, script, *args):
        return run([sys.executable, "-B", self.runtime / script, self.p["config"], *args],
                   self.runtime, self.environment, 3600 if script == BACKUP else 10)

    def snapshot(self, profile_id):
        revision = digest([binding(self.p), self.observe()])
        # A profile always produces a single bounded page. The source schema may
        # describe more commands than this particular operator was granted.
        doc = dict(profile=profile_id, binding=binding(self.p), revision=revision, status=self.status,
                   observed=int(time.time()), detail=self.detail, attributes=attributes(self.fields),
                   actions=[a for a in self.actions if a["id"] in self.p["commands"]])
        if getattr(self, "additions", None):
            doc["additions"] = self.additions
        require(len(json.dumps(doc).encode()) <= (48000 if isinstance(self, DNS) else 12288))
        if getattr(self, "record_pages", None):
            doc["record_pages"] = self.record_pages
        return doc


def website_additions(profile, spec, zone):
    # The configured website and exact delegated zone are both fixed by
    # the operator. Values come from the server-side challenge and address list.
    from dashboard_sites import delegations, profile as load_site
    domain, name = profile["website"], profile["zone"]
    cfg = private_json(os.environ["CELESTIA_DASHBOARD_FILE"])["sites"]
    _, doc, registered = load_site(cfg, {profile["network"]}, "site:" + domain)
    require(registered["zone"] == name and len(registered["addresses"]) <= 16
            and re.fullmatch(r"nova-[A-Za-z0-9_-]{32}", doc["challenge"]))
    owner = "@" if domain == name else domain[:-(1 + len(name))]
    txt = "_celestia" + ("" if owner == "@" else "." + owner)
    names = {zone.get("primaryNameServer", "ns." + name).lower().rstrip(".")}
    names.update(r["value"].lower().rstrip(".") for r in zone["records"] if r["type"] == "NS" and r["name"] == "@")
    # Local drafts must match the future CoreDNS delegation during Cloudflare hosting.
    require(names == {n.lower().removesuffix(".") for n in delegations(cfg)[name]["nameservers"]})
    for z in spec["zones"]:
        child = z["name"].lower().rstrip(".")
        if child != name and child.endswith("." + name):
            require(all(host != child and not host.endswith("." + child) for host in (domain, "_celestia." + domain)))
    expected = {(owner, "AAAA" if ":" in address else "A", address) for address in registered["addresses"]}
    expected.add((txt, "TXT", doc["challenge"]))
    existing = set()
    for r in zone["records"]:
        key, kind = r["name"].lower(), r["type"]
        if kind in {"NS", "DNAME"} and key != "@":
            require(all(x != key and not x.endswith("." + key) for x in (owner, txt)))
        if key in (owner, txt):
            require(kind not in {"CNAME", "DNAME"})
        if (key == owner and kind in {"A", "AAAA"}) or (key == txt and kind == "TXT"):
            existing.add((key, kind, r["value"]))
    require(existing <= expected)
    # Bind the approval to the actual website root, delegation and challenge.
    # A reassigned zone or copied site tree can yield identical record values.
    scope = digest([cfg["root"], delegations(cfg)[name], registered, doc["challenge"]])
    return [dict(name=k, type=t, value=v) for k, t, v in sorted(expected - existing)], scope


class DNS(Target):
    def call(self, cmd, *args, data=None):
        if self.p["backend"] == "owner-postgresql":
            import owner_dns
            if cmd == "show" and args == ("active",):
                return owner_dns.read()
            require(cmd == "validate")
            # No DB secret needs to reach the renderer.
            self.environment = {k: v for k, v in self.environment.items()
                                if not k.startswith(("DNS_PG", "PG"))}
            return self.cli("corednsorchestrator", "--coredns-plan", data=data)
        self.environment["CELESTIA_COREDNS_RUNTIME_ROOT"] = self.p["runtime"]
        return self.cli("corednsorchestrator", "--coredns-" + cmd, *args, data=data)

    def observe(self):
        require(self.p["backend"] in {"local", "postgresql", "owner-postgresql"})
        current = self.call("show", "active")
        self.spec = current["specification"]
        self.revision = current["revision"]
        name = self.p["zone"]
        self.detail = f"{name} · r{self.revision}"
        self.fields = [("Backend", self.p["backend"]), ("Active revision", self.revision), ("Zone name", name)]
        if self.p["backend"] == "postgresql":
            db = self.call("sync", "show")
            self.fields.append(("Catalog revision", db["revision"]))
            self.actions.append(action("dns.refresh", "Refresh from PostgreSQL"))
            if db["revision"] != self.revision or db["active"] != self.revision:
                self.status = "degraded"
                return [self.revision, db["revision"], db["active"]]
        self.actions.append(action("dns.probe", "Check TCP and UDP"))
        self.zone = next((z for z in self.spec["zones"] if z["name"].lower().rstrip(".") == name), None)
        zone = self.zone or {}
        self.actions.append(action("dns.zone", "Edit SOA" if zone else "Create approved zone",
                                   field("primaryNameServer", "Primary NS", zone.get("primaryNameServer", "ns." + name if self.zone else self.p.get("nameserver", "ns." + name))),
                                   field("responsibleMailbox", "SOA mailbox", zone.get("responsibleMailbox", "hostmaster." + name)),
                                   *(field(k, k.capitalize(), zone.get(k, v),
                                           bounds=(int(k in ("refresh", "retry", "expire")), 2147483647)) for k, v in SOA.items())))
        if not zone:
            self.status = "unknown"
            self.fields.append(("Zone", "Not yet created"))
            return self.revision
        ttl = zone.get("ttl", SOA["ttl"])
        self.fields.extend([("Primary NS", zone.get("primaryNameServer", "ns." + name)),
                            ("SOA mailbox", zone.get("responsibleMailbox", "hostmaster." + name)),
                            ("Serial", self.revision),
                            *((k.capitalize(), zone.get(k, v)) for k, v in SOA.items() if k != "ttl"),
                            ("Default TTL", ttl), ("Records", len(zone["records"]))])
        record = [field("name", "Owner", "@"), field("type", "Type", "A", options=RECORDS),
                  field("value", "Record value", length=768), field("ttl", "TTL (seconds)", ttl, bounds=(0, 2147483647))]
        self.actions.append(action("dns.add", "Add record", *record))
        if self.revision > 1:
            self.actions.append(action("dns.restore", "Restore zone revision",
                                       field("revision", "Archived revision", bounds=(1, self.revision - 1)), danger=True))
        # Keep absolute positions in a single revision. Every page has its
        # own selector so an index cannot be moved between approval targets.
        offset = self.p.get("offset", 0)
        require(type(offset) is int and 0 <= offset < 4096 and len(zone["records"]) <= 4096)
        self.record_pages = []
        pairs, indices, used = [], [], 0

        def emit():
            commands = []
            if indices:
                selector = field("record", "Record number", options=indices)
                commands.extend([action("dns.edit", "Replace record", selector, *record),
                                 action("dns.remove", "Delete record", selector, danger=True)])
            if not any(k.startswith("#") for k, _ in self.fields):
                self.fields.extend(pairs)
                self.actions.extend(commands)
            else:
                self.record_pages.append(dict(attributes=attributes(pairs),
                                              actions=[a for a in commands if a["id"] in self.p["commands"]]))

        for i, row in enumerate(zone["records"][offset:], offset + 1):
            value = f'{row["name"]} {row.get("ttl",ttl)} {row["type"]} {row["value"]}'
            if not value.isprintable() or len(value.encode()) > 8192:
                value = f'{row["name"]} {row.get("ttl",ttl)} {row["type"]} [Value exceeds display limit]'
            size = len(json.dumps(value))
            if pairs and (len(pairs) == 80 or used + size > 20000):
                emit()
                pairs, indices, used = [], [], 0
            pairs.append((f"#{i}", value))
            used += size
            if len(value.encode()) <= 1200 and row["value"].isprintable() and len(row["value"]) <= 768:
                indices.append(str(i))
        if pairs:
            emit()
        self.additions, self.site_scope = [], None
        if "dns.website" in self.p["commands"]:
            for domain in self.site_candidates(name):
                try:
                    candidate = dict(self.p, website=domain)
                    self.additions, self.site_scope = website_additions(candidate, self.spec, zone)
                except (ValueError, KeyError, OSError):
                    continue  # sites in another network, absent or conflicting
                if self.additions:
                    self.site_profile = candidate
                    self.actions.append(action("dns.website", "Connect " + domain))
                    break
                self.site_scope = None
        return [self.revision, zone, self.additions, self.site_scope]

    def site_candidates(self, zone):
        if self.p.get("website"):
            yield self.p["website"]
        elif self.p["backend"] == "owner-postgresql":
            # Offer one pending site at a time. website_additions rechecks
            # the exact delegated zone, network, challenge and conflicts.
            from dashboard_sites import directory, DOMAIN
            try:
                cfg = private_json(os.environ["CELESTIA_DASHBOARD_FILE"])["sites"]
                for path in sorted(directory(cfg).iterdir()):
                    name = path.name
                    if DOMAIN.fullmatch(name) and (name == zone or name.endswith("." + zone)):
                        yield name
            except (ValueError, KeyError, OSError):
                return

    def apply(self, command, inputs):
        if command == "dns.refresh":
            return self.call("sync", "refresh")
        if command == "dns.probe":
            return self.call("service", "probe")
        data = dict(inputs)
        if command == "dns.zone":
            if self.zone is None:
                self.zone = {"name": self.p["zone"], "records": []}
                self.spec["zones"].append(self.zone)
            self.zone.update({k: int(v) if k in SOA else v for k, v in data.items()})
        elif command == "dns.website":
            require(self.additions and website_additions(self.site_profile, self.spec, self.zone) ==
                    (self.additions, self.site_scope))
            self.zone["records"].extend(self.additions)
        elif command == "dns.restore":
            previous = self.call("show", data["revision"])
            require(previous["active"] == self.revision)
            old, = [z for z in previous["specification"]["zones"]
                    if z["name"].lower().rstrip(".") == self.p["zone"]]
            # Do not roll back a shared listener, another tenant or GeoDNS routing.
            geo = self.zone.get("geoDNS")
            self.zone.clear()
            self.zone.update(old)
            self.zone.pop("geoDNS", None)
            if geo is not None:
                self.zone["geoDNS"] = geo
        elif command == "dns.remove":
            del self.zone["records"][int(data["record"]) - 1]
        else:
            data["ttl"] = int(data["ttl"])
            if command == "dns.edit":
                idx = int(data.pop("record")) - 1
                self.zone["records"][idx] = data
            else:
                require(command == "dns.add")
                self.zone["records"].append(data)
        validated = self.call("validate", data=self.spec)
        if self.p["backend"] == "owner-postgresql":
            import owner_dns
            return owner_dns.publish(self.spec, self.revision, validated["zones"])
        op = "publish" if self.p["backend"] == "postgresql" else "apply"
        return self.call(op, "--coredns-expect", str(self.revision), data=self.spec)


class Mail(Target):
    def call(self, operation, **args):
        self.environment["CELESTIA_RUNTIME_ROOT"] = self.p["runtime"]
        data = {"profile": self.p["mail_profile"], "actions": [dict(operation=operation, **args)]}
        return self.cli("stalwartorchestrator", "--stalwart-admin", data=data)

    def observe(self):
        name = self.p["domain"]
        domains = self.call("domain-list", position=self.p.get("domain_position", 0))["items"]
        self.detail = name
        self.domain = next((d for d in domains if d["name"] == name), None)
        if self.domain is None:
            self.status = "unknown"
            self.fields = [("Domain", "Absent from configured page")]
            self.actions.append(action("mail.domain-create", "Create approved domain"))
            return None
        enabled = self.domain["enable"]
        self.fields = [("Domain", "Enabled" if enabled else "Disabled")]
        self.status = "healthy" if enabled else "degraded"
        self.actions.append(action("mail.domain-disable", "Disable domain", danger=True) if enabled else
                            action("mail.domain-enable", "Enable domain"))
        accounts = self.call("user-list", position=self.p.get("user_position", 0))["items"]
        self.accounts = {u["name"]: u for u in accounts if u.get("domainId") == self.domain["id"]
                         and u.get("@type") == "User" and u.get("roles", {}).get("@type") == "User"}
        for local, row in self.accounts.items():
            self.fields.append((local, row["loginPolicy"]))
        if self.p.get("mailboxes"):
            # Pin each new local part to a pre-provisioned KeyForge handle.
            new = sorted(set(self.p["mailboxes"]) - self.accounts.keys())
            if new:
                self.actions.append(action("mail.user-create", "Add mailbox", field("name", "Mailbox", options=new)))
        if self.accounts:
            who = field("user", "Mailbox", options=sorted(self.accounts))
            self.actions.extend([action("mail.user-lock", "Block login", who, danger=True),
                                 action("mail.user-unlock", "Unblock login", who),
                                 action("mail.user-quota", "Set quota", who, field("quotaMiB", "MiB", bounds=(1, 16777216))),
                                 action("mail.alias-create", "Create alias", who, field("name", "Local part", length=64))])
        return [self.domain, self.accounts]

    def apply(self, command, inputs):
        op = command.removeprefix("mail.")
        if op == "domain-create":
            return self.call(op, name=self.p["domain"])
        if op == "domain-enable":
            return self.call(op, id=self.domain["id"])
        if op == "domain-disable":
            return self.call(op, id=self.domain["id"], confirm=self.domain["name"])
        if op == "user-create":
            name = inputs["name"]
            return self.call(op, domainId=self.domain["id"], name=name, credential=self.p["mailboxes"][name])
        row = self.accounts[inputs["user"]]
        if op == "user-quota":
            return self.call(op, id=row["id"], quotaMiB=int(inputs["quotaMiB"]))
        args = {"name": inputs["name"]} if op == "alias-create" else {}
        return self.call(op, id=row["id"], confirm=row["name"], **args)


class Fleet(Target):
    def call(self, operation, **args):
        self.environment["CELESTIA_FLEET_REGISTRY_CONFIG"] = self.p["config"]
        return self.cli("novafleetregistryservice", "--fleet-admin",
                        data={"actions": [dict(operation=operation, host=self.p["host"], **args)]})

    def observe(self):
        role = self.p["role"]
        row, = [v for v in self.call("list")["items"] if v["role"] == role and v["host"] == self.p["host"]]
        self.detail = self.p["host"] + " · " + role
        self.status = "healthy" if row["confirmed"] else "degraded" if row["assigned"] else "unknown"
        self.fields = [("Assigned", row["assigned"]), ("Active", row["activeVersion"] or "—"),
                       ("Target", row["targetVersion"] or "—"), ("Pending", len(row["pending"])),
                       ("Feature window", f'{row["featureSeconds"]} s')]
        self.actions.append(action("fleet.reconcile", "Reconcile role") if row["assigned"] else
                            action("fleet.assign", "Assign role", danger=True))
        return row

    def apply(self, command, inputs):
        return self.call(command.removeprefix("fleet."), role=self.p["role"])


class Packages(Target):
    def call(self, operation, **args):
        self.environment["CELESTIA_PACKAGE_CONFIG"] = self.p["config"]
        return self.cli("novapackageservice", "--package-admin",
                        data={"actions": [dict(operation=operation, **args)]})

    def observe(self):
        release = self.call("latest", role=self.p["role"])["release"] or {}
        self.detail = self.p["role"]
        self.fields = [("Release", release.get("version", "No release")), ("Channel", release.get("channel", "—")),
                       ("Package", release.get("package", "—")), ("SHA-256", release.get("sha256", "—"))]
        if not release:
            self.status = "unknown"
        # Outbox and package ID are pinned. The package service verifies the signature.
        if self.p.get("bundle"):
            bundle = self.p["bundle"]
            require(LABEL.fullmatch(bundle))
            outbox = Path(private_json(self.p["config"])["outbox"])
            require(outbox.is_absolute() and outbox.resolve(strict=True) == outbox)
            path = outbox / bundle / "release.json"
            require(path.resolve(strict=True) == path and path.stat().st_size <= 65536)
            manifest = json.loads(path.read_bytes())
            require(manifest["packageId"] == self.p["package"] and
                    (not release or self.p["package"] == release["package"]))
            self.fields.extend([("Candidate", manifest["version"]), ("Candidate package", manifest["packageId"])])
            self.actions.append(action("package.publish", "Publish " + bundle, danger=True))
            return [release, manifest]
        return release

    def apply(self, command, inputs):
        return self.call("publish", bundle=self.p["bundle"])


class Gateway(Target):
    def observe(self):
        status = self.script(CONTROL, "status")
        self.detail = status["cluster"]
        self.expected = status["requested"]
        policy = status["policy"] or {}
        self.fields = [("Coordinator", status["coordinator"] or "No quorum"),
                       ("Term", status["term"]), ("Votes / needed", f'{status["votes"]} / {status["needed"]}'),
                       ("Requested", self.expected), ("Active", policy.get("revision", "—")),
                       ("Min / max", f'{policy.get("min_inflight", "—")} / {policy.get("max_inflight", "—")}'),
                       ("Target ms", policy.get("target_ms", "—"))]
        if not status["coordinator"] or self.expected != policy.get("revision"):
            self.status = "degraded"
        self.actions.append(action("gateway.propose", "Propose limits",
                                   field("min", "Min in flight", policy.get("min_inflight", 8), bounds=(1, 4096)),
                                   field("max", "Max in flight", policy.get("max_inflight", 64), bounds=(1, 4096)),
                                   field("target", "Target ms", policy.get("target_ms", 120), bounds=(5, 60000))))
        return [status[k] for k in ("cluster", "coordinator", "term", "requested", "policy")]

    def apply(self, command, inputs):
        require(int(inputs["min"]) <= int(inputs["max"]))
        return self.script(CONTROL, "propose", "--expected", str(self.expected), "--min-inflight", inputs["min"],
                           "--max-inflight", inputs["max"], "--target-ms", inputs["target"])


def timestamp(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class Backups(Target):
    def observe(self):
        plan = self.script(BACKUP, "plan")
        self.cfg = private_json(self.p["config"])
        cfg = self.cfg
        work = private_directory({"directory": cfg["work_dir"]})
        backup = optional(work / "verified.json")
        mirror = optional(work / "mirrored.json")
        failed = (work / "backup.failed").exists()
        replica_failed = (work / "mirror.failed").exists()
        self.detail = f'{plan["driver"]} · {plan["source"]}'
        self.fields = [("Protection", "Enabled" if plan["enabled"] else "Disabled")]
        if not plan["enabled"]:
            self.status = "offline"
            return cfg
        self.actions = [action("backup.run", "Back up now"), action("backup.watch", "Verify both vaults")]
        verified = backup.get("verified")
        if verified and backup["database"] == plan["source"] and backup["driver"] == plan["driver"]:
            self.fields.append(("Last verified backup", timestamp(verified)))
        else:
            verified = None
        if not verified or not 0 <= time.time() - backup["started"] < cfg["max_age_seconds"] or failed:
            self.status = "degraded"
            self.fields.append(("Attention", "Failed, missing or expired backup"))
        if "staging" in cfg:
            staging = cfg["staging"]
            replication = staging.get("replication")
            self.fields.extend([("Staging", staging["database"]), ("Mode", "Recurring" if replication else "One-time")])
            if self.status == "healthy" and (not replication or replication["enabled"]):
                self.actions.append(action("staging.sync", "Copy reference data to staging", danger=True))
                if staging["projection"]["allow_users"]:
                    self.actions.append(action("staging.users", "Copy approved user fields to staging", danger=True))
            if mirror:
                self.fields.append(("Last staging run", timestamp(mirror["started"])))
            if replication and replication["enabled"] and (replica_failed or not mirror or
                    not 0 <= time.time() - mirror["started"] < replication["max_age_seconds"]):
                self.status = "degraded"
                self.fields.append(("Attention", "Staging snapshot missing or overdue"))
        return [cfg, backup, mirror, failed, replica_failed]

    def apply(self, command, inputs):
        if command in {"backup.run", "backup.watch"}:
            return self.script(BACKUP, "backup" if command == "backup.run" else "watch")
        staging = self.cfg["staging"]
        args = ["--target-id", staging["target_id"]]
        if command == "staging.users":
            args.append("--include-users")
        if "replication" in staging:
            return self.script(BACKUP, "mirror", *args, "--mirror-id", staging["replication"]["id"])
        return self.script(BACKUP, "sync", *args)


TARGETS = {"dns": DNS, "mail": Mail, "fleet": Fleet, "packages": Packages, "gateways": Gateway, "backups": Backups}


def publish(runtime, key, profile, root):
    try:
        target = TARGETS[profile["kind"]](runtime, profile)
        snapshot = target.snapshot(key)
        if profile["kind"] == "dns":
            write_json(root / "snapshot.json", snapshot, limit=DNS_SNAPSHOT_LIMIT)
        else:
            write_json(root / "snapshot.json", snapshot)
        return target, snapshot
    except Exception:
        # Never retain an actionable snapshot after a failed observation.
        write_json(root / "snapshot.json",
                   dict(profile=key, binding=binding(profile), observed=int(time.time()), revision="offline",
                        detail="Unable to verify current state", status="offline", actions=[], attributes=[]))
        raise


def authorize(job, profile, snapshot):
    cfg = private_json(os.environ["CELESTIA_DASHBOARD_FILE"])
    key, cmd = job["profile"], job["command"]
    grant = cfg["operators"].get(job["account"], {})
    network = profile["network"]
    # Re-evaluate the same intersection as Dashboard.execute. A stale operator
    # grant must not survive removal of the network itself from the catalogue.
    def permits(items, value):
        return isinstance(items, list) and value in items
    if not (cfg.get("schema_version") == 1 and isinstance(cfg.get("networks", {}).get(network), dict)
            and permits(grant.get("networks"), network)
            and permits(grant.get("profiles", {}).get(key), cmd)
            and permits(profile.get("commands"), cmd)
            and (cmd != "dns.website" or permits(grant.get("sites"), network))):
        raise PermissionError
    identifier = f'ops:{key}:{snapshot["revision"][:24]}'
    part = snapshot
    if profile["kind"] == "dns" and job["resource"] != identifier:
        suffix = job["resource"].removeprefix(identifier + ".")
        if not re.fullmatch("[1-9][0-9]{0,3}", suffix) or int(suffix) > len(snapshot.get("record_pages", [])):
            raise Conflict
        identifier += "." + suffix
        part = snapshot["record_pages"][int(suffix)-1]
    action_def = next((a for a in part["actions"] if a["id"] == cmd), None)
    if (profile != cfg["operations"]["profiles"].get(key)
            or job["binding"] != snapshot["binding"] or job["lease"] != lease()
            or job["resource"] != identifier or not action_def):
        raise Conflict
    inputs_for(action_def, job["inputs"])


def process(runtime, key, profile, root, job):
    if job["phase"] == "running":
        # A previous process may have committed the action. Never replay it.
        return "uncertain"
    if not 0 <= time.time() - job["created"] <= START_WITHIN:
        return "expired"
    if job["profile"] != key or job["binding"] != binding(profile):
        return "conflict"
    try:
        target, snapshot = publish(runtime, key, profile, root)
        authorize(job, profile, snapshot)
        if not 0 <= time.time() - job["created"] <= START_WITHIN:
            return "expired"
    except PermissionError:
        return "denied"
    except Conflict:
        return "conflict"
    except Exception:
        return "failed"
    write_json(root / "job.json", {**job, "phase": "running"})
    try:
        target.apply(job["command"], job["inputs"])
        return "completed"
    except Conflict:
        return "conflict"
    except Exception:
        # Timeouts and even some CLI errors can follow a committed change.
        return "uncertain"


def cycle(runtime, key, refresh=True):
    cfg = private_json(os.environ["CELESTIA_DASHBOARD_FILE"])
    profile = cfg["operations"]["profiles"][key]
    root = private_directory(profile)
    with locked(root, "worker"):
        job = optional(root / "job.json")
        if job.get("phase") in BUSY:
            phase = process(runtime, key, profile, root, job)
            receipt = {k: job[k] for k in ("account", "profile", "id", "command", "created", "binding")}
            receipt.update(phase=phase, finished=int(time.time()))
            # Keep actions disabled until the post-change observation is durable.
            try:
                publish(runtime, key, profile, root)
            finally:
                write_json(root / "job.json", receipt)
                print(json.dumps({k: v for k, v in receipt.items() if k != "binding"}), flush=True)
            return True
        if refresh:
            publish(runtime, key, profile, root)
        return refresh


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("--runtime", type=Path, default=Path("/opt/celestianova"))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    require(LABEL.fullmatch(args.profile) and args.runtime.is_absolute())
    refresh_at = 0
    while True:
        try:
            if cycle(args.runtime, args.profile, time.monotonic() >= refresh_at):
                refresh_at = time.monotonic() + 30
            if args.once:
                return 0
        except Exception:
            print("Dashboard observation failed. Inspect the private worker and its target.", file=sys.stderr, flush=True)
            if args.once:
                return 1
            refresh_at = 0
            time.sleep(8)
        time.sleep(2)


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
