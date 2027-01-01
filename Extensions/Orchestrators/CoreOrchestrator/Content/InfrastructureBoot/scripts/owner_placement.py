"""Reviewed host placement. The web process can only enqueue a pinned proposal."""

import argparse
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time
from urllib.parse import urlsplit, quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_services as owner

POLICY = "placement.json"
UNIT = "celestia-placement.service"
DIMENSIONS = ("cpu_millis", "memory_mib", "disk_mib")
SCOPE = ("network", "environment", "deployment")
PROVIDERS = ("proxmox-vm", "proxmox-lxc", "ec2", "fargate")


def check(ok):
    if not ok:
        raise ValueError("Placement unavailable or approval stale")


def name(value):
    check(isinstance(value, str) and re.fullmatch("[a-z][a-z0-9-]{0,46}", value))
    return value


def integer(value, minimum=0):
    check(type(value) is int and minimum <= value <= 10**12)
    return value


def fingerprint(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def match(target, node):
    return (
        all(node[k] == target[k] for k in SCOPE)
        and target["runtime"] in node["runtimes"]
        and target["role"] in node["roles"]
    )


def limits(config, ledger, option):
    policy = config.get("scaling", {})
    if policy.get("enabled") is not True:
        return False
    provider = option["provider"]
    if provider not in PROVIDERS or provider not in policy.get("providers", []):
        return False
    if provider in ("ec2", "fargate") and policy.get("allow_aws") is not True:
        return False
    charges = [r["cost_cents"] for r in ledger.values() if r["provider"] != "fleet"]
    return len(charges) < integer(policy.get("max_nodes", 0)) and sum(
        charges
    ) + integer(option["cost_cents"], 1) <= integer(
        policy.get("monthly_budget_cents", 0)
    )


def choices(config, ledger, offering, now):
    target = config["offerings"][name(offering)]
    name(target["role"])
    check(target["channel"] in ("stable", "beta", "canary"))
    check("auto" not in config["hosts"] and "auto" not in config.get("capacity", {}))
    check(
        target["network"] in ("internal", "first", "second", "third")
        and target["environment"] in ("development", "staging", "production")
        and target["deployment"] in ("testing", "alpha", "beta", "release")
        and target["runtime"] in ("docker", "native")
        and re.fullmatch("[a-z0-9.-]{2,96}", target["package"])
        and re.fullmatch("[0-9a-f]{64}", target["sha256"])
        and re.fullmatch(r"\d+\.\d+\.\d+", target["version"])
    )
    if target["environment"] == "production":
        check(target.get("production_approved") is True)
    needed = [integer(target[k], 1) for k in DIMENSIONS]
    candidates = []
    for host, node in config["hosts"].items():
        name(host)
        if (
            not match(target, node)
            or node.get("healthy") is not True
            or node.get("draining") is not False
        ):
            continue
        if (
            not 0
            <= now - integer(node["observed_at"])
            <= integer(config.get("max_age_seconds", 120), 1)
        ):
            continue
        if any(
            j["host"] == host
            and (
                j["status"] in ("Queued", "Starting", "Review", "Enrolling")
                or j["updated"] >= node["observed_at"]
            )
            for j in ledger.values()
        ):
            continue
        free = [integer(node[k]) for k in DIMENSIONS]
        if any(a < b for a, b in zip(free, needed)):
            continue
        margin = min((a - b) / a for a, b in zip(free, needed))
        # Prefer headroom and locality. A deterministic host name resolves ties.
        score = round(10000 * margin) - min(integer(node["latency_ms"]), 2000) * 5
        candidates.append((-score, host))
    if candidates:
        return [
            {"host": host, "provider": "fleet", "cost_cents": 0}
            for _, host in sorted(candidates)
        ]
    additions = []
    for host, option in config.get("capacity", {}).items():
        name(host)
        if (
            host in config["hosts"]
            or any(j["host"] == host for j in ledger.values())
            or not match(target, option)
            or not limits(config, ledger, option)
            or any(integer(option[k]) < n for k, n in zip(DIMENSIONS, needed))
        ):
            continue
        if option["provider"] == "fargate" and (
            option["package_sha256"] != target["sha256"]
            or target["runtime"] != "docker"
        ):
            continue
        additions.append(
            dict(
                host=host, provider=option["provider"], cost_cents=option["cost_cents"]
            )
        )
    return sorted(
        additions,
        key=lambda x: (x["provider"] in ("ec2", "fargate"), x["cost_cents"], x["host"]),
    )[:1]


def plan(config, ledger, offering, host="auto", now=None):
    rows = choices(config, ledger, offering, int(time.time()) if now is None else now)
    check(rows)
    row = (
        rows[0]
        if host == "auto"
        else next(
            (r for r in rows if r["host"] == host and r["provider"] == "fleet"), None
        )
    )
    check(row is not None)
    target = config["offerings"][offering]
    spec = {
        **row,
        "offering": offering,
        "role": target["role"],
        "package": target["package"],
        "version": target["version"],
        "channel": target["channel"],
        "sha256": target["sha256"],
        "runtime": target["runtime"],
        **{k: target[k] for k in SCOPE},
    }
    spec["id"] = approval_id(config, spec)
    return spec


def approval_id(config, spec):
    return fingerprint(
        [
            spec,
            config["offerings"][spec["offering"]],
            config.get("capacity", {}).get(spec["host"]),
            config.get("scaling", {}),
            config.get("fleet_client"),
            config.get("package_client"),
        ]
    )


def load():
    owner.trusted(owner.ROOT, True)
    owner.trusted(owner.ROOT / "queue", True)
    cfg = owner.read(owner.ROOT / POLICY, 1024**2)
    check(
        0 < len(cfg["offerings"]) <= 32
        and len(cfg["hosts"]) <= 128
        and len(cfg.get("capacity", {})) <= 64
    )
    if "inventory_file" in cfg:
        cfg["hosts"] = owner.read(Path(cfg["inventory_file"]), 1024**2)
        check(len(cfg["hosts"]) <= 128)
    path = owner.ROOT / "queue/placements.json"
    ledger = owner.read(path, 1024**2) if path.exists() else {}
    return cfg, ledger, path


def resource(config, ledger, offering):
    spec = config["offerings"][offering]
    previous = [
        j
        for j in ledger.values()
        if j["offering"] == offering
        and (j["status"] != "Confirmed" or j["sha256"] == spec["sha256"])
    ]
    last = max(previous, key=lambda item: item["updated"], default=None)
    rows = choices(config, ledger, offering, int(time.time()))
    status = last["status"] if last else "Ready" if rows else "Unavailable"
    details = (
        "No eligible host. Inspect scope, inventory age, capacity or scaling limits."
    )
    actions = []
    if last:
        details = status + " · " + last["host"] + " · " + last["provider"]
    elif rows:
        best = rows[0]
        label = (
            best["host"]
            + " · "
            + best["provider"]
            + " · "
            + str(best["cost_cents"])
            + " cents/month"
        )
        details = "Automatic choice · " + label
        manual = [n["host"] for n in rows if n["provider"] == "fleet"]
        actions = [
            dict(
                id="placement.apply",
                label="Review placement",
                danger=True,
                fields=[
                    dict(
                        id="host",
                        type="select",
                        label="Auto or approved host",
                        options=["auto", *manual],
                        value="auto",
                        required=True,
                    )
                ],
            )
        ]
    return dict(
        id="build:place:"
        + offering
        + ":"
        + fingerprint(
            [
                spec,
                rows,
                last,
                config.get("capacity"),
                config.get("scaling"),
                config.get("package_client"),
                config.get("fleet_client"),
            ]
        )[:16],
        section="services",
        network=spec["network"],
        name="Deploy " + offering,
        kind="Fleet placement",
        status="degraded"
        if status in ("Unavailable", "Review")
        else "healthy"
        if status in ("Ready", "Confirmed")
        else "unknown",
        detail=details,
        attributes=[
            {"label": k, "value": str(spec[k])}
            for k in (
                *SCOPE,
                "runtime",
                "role",
                "package",
                "channel",
                "version",
                "sha256",
                *DIMENSIONS,
            )
        ]
        + [
            {"label": "Placement", "value": details},
            {"label": "State", "value": status},
        ],
        actions=actions,
    )


def resources(account):
    if not (owner.ROOT / POLICY).exists():
        return []
    check(account and owner.read(owner.OWNER, 1024**2)["initial_account"] == account)
    cfg, ledger, _ = load()
    return [resource(cfg, ledger, k) for k in sorted(cfg["offerings"])]


def enqueue(account, rid, fields):
    check(
        set(fields) == {"host"}
        and account
        and owner.read(owner.OWNER, 1024**2)["initial_account"] == account
    )
    with (owner.ROOT / "queue/placements.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cfg, ledger, path = load()
        offering = rid.split(":")[2]
        row = resource(cfg, ledger, offering)
        check(row["id"] == rid and row["actions"])
        item = plan(cfg, ledger, offering, fields["host"])
        check(item["id"] not in ledger and len(ledger) < 512)
        ledger[item["id"]] = dict(
            item, status="Queued", updated=int(time.time()), selection=fields["host"]
        )
        owner.save(path, ledger)
    subprocess.run(
        ["/usr/bin/systemctl", "start", "--no-block", UNIT],
        check=True,
        timeout=3,
        env=owner.SAFE_ENV,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return "Queued placement on " + item["host"] + ". Refresh to check the receipt."


def proxmox(spec, host):
    url = urlsplit(spec["origin"])
    check(
        url.scheme == "https"
        and url.hostname
        and not url.username
        and not url.query
        and not url.fragment
        and url.path in ("", "/")
    )
    token = Path(spec["token_file"]).read_text().strip()
    check(token.isascii() and token.isprintable() and len(token) > 20)
    node = name(spec["node"])
    runtime = "lxc" if spec["provider"] == "proxmox-lxc" else "qemu"
    template = integer(spec["template"], 100)
    vmid = integer(spec["vmid"], 100)
    check(template != vmid)

    def call(method, path, fields=None):
        conn = http.client.HTTPSConnection(
            url.hostname,
            url.port or 8006,
            timeout=12,
            context=ssl.create_default_context(cafile=spec["ca"]),
        )
        try:
            conn.request(
                method,
                "/api2/json/nodes/" + node + "/" + path,
                urlencode(fields or {}) if method == "POST" else None,
                {
                    "Authorization": "PVEAPIToken=" + token,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            reply = conn.getresponse()
            check(reply.status == 200)
            return json.loads(reply.read(65536))["data"]
        finally:
            conn.close()

    def task(path, fields):
        upid = call("POST", path, fields)
        check(isinstance(upid, str) and upid.startswith("UPID:"))
        for _ in range(90):
            state = call("GET", "tasks/" + quote(upid, safe="") + "/status")
            if state["status"] == "stopped":
                check(state["exitstatus"] == "OK")
                return
            time.sleep(2)
        raise TimeoutError()

    task(
        f"{runtime}/{template}/clone",
        {"newid": vmid, "full": 1, "hostname" if runtime == "lxc" else "name": host},
    )
    task(f"{runtime}/{vmid}/status/start", {})
    return str(vmid)


def aws(spec, job, client=None):
    if client is None:
        import boto3

        client = boto3.client(
            "ec2" if job["provider"] == "ec2" else "ecs", region_name=spec["region"]
        )
    if job["provider"] == "ec2":
        check(re.fullmatch(r"lt-[0-9a-f]+", spec["launch_template"]))
        result = client.run_instances(
            LaunchTemplate={
                "LaunchTemplateId": spec["launch_template"],
                "Version": str(integer(spec["template_version"], 1)),
            },
            MinCount=1,
            MaxCount=1,
            ClientToken=job["id"],
            MetadataOptions={"HttpTokens": "required"},
            TagSpecifications=[
                {
                    "ResourceType": "instance",
                    "Tags": [{"Key": "Name", "Value": job["host"]}],
                }
            ],
        )
        return result["Instances"][0]["InstanceId"]
    check(
        job["provider"] == "fargate"
        and re.fullmatch(r"[a-zA-Z0-9_-]+:[1-9]\d*", spec["task_definition"])
    )
    result = client.run_task(
        cluster=spec["cluster"],
        taskDefinition=spec["task_definition"],
        count=1,
        launchType="FARGATE",
        clientToken=job["id"],
        networkConfiguration={
            "awsvpcConfiguration": {
                "assignPublicIp": "DISABLED",
                "subnets": spec["subnets"],
                "securityGroups": spec["security_groups"],
            }
        },
    )
    check(not result.get("failures") and len(result["tasks"]) == 1)
    return result["tasks"][0]["taskArn"]


def dispatch(config, job):
    from fleet_common import call, submit, digest

    catalog = owner.read(Path(config["package_client"]))
    result = call(
        catalog,
        catalog["origin"],
        "/v1/internal/catalog",
        {"role": job["role"]},
        token=catalog["catalog_token_file"],
        mutual=True,
        timeout=6,
    )
    latest = result["release"]
    check(
        all(
            latest[k] == job[k]
            for k in ("role", "package", "channel", "version", "sha256")
        )
    )
    if job["provider"] == "fleet":
        cfg = owner.read(Path(config["fleet_client"]))
        expected = digest(
            [
                job[k]
                for k in ("host", "role", "package", "channel", "version", "sha256")
            ]
        )
        result = submit(
            cfg,
            [
                {
                    "action": op,
                    "role": job["role"],
                    "host": job["host"],
                    "expectedTarget": expected,
                }
                for op in ("assign", "reconcile")
            ],
        )
        check(
            len(result["results"]) == 2
            and all(r["ok"] is True for r in result["results"])
        )
        return "Assigned", job["host"]
    option = config["capacity"][job["host"]]
    if job["provider"].startswith("proxmox-"):
        return "Enrolling", proxmox(option, job["host"])
    return ("Started" if job["provider"] == "fargate" else "Enrolling"), aws(
        option, job
    )


def reconcile(config, job, ledger, path):
    from fleet_common import call

    if job["provider"] == "fargate" and job["status"] == "Started":
        import boto3

        option = config["capacity"][job["host"]]
        response = boto3.client("ecs", region_name=option["region"]).describe_tasks(
            cluster=option["cluster"], tasks=[job["receipt"]]
        )
        task = response["tasks"][0]
        if task["lastStatus"] == "STOPPED":
            return "Review"
        if task["lastStatus"] == "RUNNING" and task.get("healthStatus") == "HEALTHY":
            return "Confirmed"
        return job["status"]
    cfg = owner.read(Path(config["fleet_client"]))
    items = call(
        cfg,
        cfg["fleet_registry"],
        "/v1/fleet/view",
        {"host": job["host"]},
        token=cfg["view_token_file"],
        mutual=True,
        timeout=6,
    )["items"]
    for row in items:
        if row["host"] != job["host"] or row["role"] != job["role"]:
            continue
        if (
            row["confirmed"]
            and row["activeVersion"] == job["version"]
            and row.get("activeSha256") == job["sha256"]
        ):
            return "Confirmed"
        if job["status"] == "Enrolling":
            other = {k: v for k, v in ledger.items() if k != job["id"]}
            if not any(
                n["host"] == job["host"] and n["provider"] == "fleet"
                for n in choices(config, other, job["offering"], int(time.time()))
            ):
                continue
            # Write ahead of assignment. A timeout after this point must not submit twice.
            job["status"] = "Starting"
            owner.save(path, ledger)
            return dispatch(config, dict(job, provider="fleet"))[0]
    return job["status"]


def worker():
    # The lock covers the reservation and the submit call. A lost acknowledgement requires review.
    with (owner.ROOT / "queue/placements.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cfg, ledger, path = load()
        for key, job in ledger.items():
            state = job["status"]
            if state in ("Confirmed", "Review"):
                continue
            proposal = {
                k: v
                for k, v in job.items()
                if k
                not in ("status", "updated", "selection", "reason", "receipt", "id")
            }
            if (
                job["offering"] not in cfg["offerings"]
                or job["id"] != key
                or approval_id(cfg, proposal) != key
                or state == "Starting"
                or state == "Queued"
                and not 0 <= time.time() - job["updated"] <= 600
            ):
                job["status"] = "Review"
            elif state == "Queued":
                try:
                    other = {k: v for k, v in ledger.items() if k != key}
                    proposed = plan(cfg, other, job["offering"], job["selection"])
                    check(
                        proposed["id"] == key
                        and all(job[k] == v for k, v in proposed.items())
                    )
                    job["status"] = "Starting"
                    owner.save(path, ledger)
                    job["status"], job["receipt"] = dispatch(cfg, job)
                except Exception as exc:
                    job.update(status="Review", reason=type(exc).__name__)
            elif state in ("Assigned", "Enrolling", "Started"):
                try:
                    if state == "Enrolling":
                        option = cfg["capacity"][job["host"]]
                        check(
                            limits(
                                cfg,
                                {k: v for k, v in ledger.items() if k != key},
                                option,
                            )
                        )
                    job["status"] = reconcile(cfg, job, ledger, path)
                except Exception as exc:
                    job["reason"] = type(exc).__name__
                    if job["status"] == "Starting":
                        job["status"] = "Review"
                if time.time() > job["updated"] + 1800 and job["status"] != "Confirmed":
                    job["status"] = "Review"
                if state == job["status"]:
                    continue
            job["updated"] = int(time.time())
            owner.save(path, ledger)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--preview")
    parser.add_argument("--host", default="auto")
    args = parser.parse_args()
    if args.worker and not args.preview:
        worker()
    elif args.preview and not args.worker:
        config, ledger, _ = load()
        print(json.dumps(plan(config, ledger, args.preview, args.host), indent=2))
    else:
        parser.error("choose --worker or --preview")
