"""Public release hints inside one private vhost. No target, URL, token or executable job."""
from collections import defaultdict
from datetime import datetime
import json

from celestia_release import SAFE_ID, SAFE_VERSION, ALLOWED_CHANNELS, version_tuple
from fleet_common import MAX_BATCH, WINDOWS, name


def patch(old, new):
    return version_tuple(old)[:2] == version_tuple(new)[:2]


def eligible(db, spec, now):
    """Use the same UTC gate for announcements, plans and protected downloads."""
    window = spec.get("update_window", "1h")
    if window not in WINDOWS:
        raise ValueError("Invalid feature window")
    rows = db.execute("""SELECT version,sha256,accepted_at FROM releases
                         WHERE package_id=? AND channel=? ORDER BY accepted_at DESC,rowid DESC""",
                      (spec["package"], spec["channel"]))
    current = next(rows, None)
    while current:
        previous = next(rows, None)
        version, sha, accepted = current
        if isinstance(accepted, str):
            accepted = int(datetime.fromisoformat(accepted).timestamp())
        # Initial availability and patches never wait for the feature window.
        immediate = not previous or version_tuple(previous[0])[:2] == version_tuple(version)[:2]
        delay = 0 if immediate else WINDOWS[window]
        due = (accepted // delay + 1) * delay if delay else accepted
        if due <= now:
            return version, sha, due, window if delay else "immediate"
        current = previous
    raise LookupError("Role package not yet released")


def route_key(item):
    if not SAFE_ID.fullmatch(item["package"]) or item["channel"] not in ALLOWED_CHANNELS:
        raise ValueError("Invalid release subscription")
    return name(item["role"]), item["package"], item["channel"]


def validate_active(role, item):
    if (not isinstance(item, dict) or set(item) != {"package", "version"}
            or not SAFE_ID.fullmatch(item["package"])
            or len(item["version"]) > 128 or not SAFE_VERSION.fullmatch(item["version"])):
        raise ValueError("Invalid running role")
    name(role)


def validate(item):
    if not isinstance(item, dict) or set(item) != {"role", "package", "channel", "version"}:
        raise ValueError("Invalid release hint")
    validate_active(item["role"], {"package": item["package"], "version": item["version"]})
    return route_key(item)


def validate_batch(batch):
    if (not isinstance(batch, dict) or set(batch) != {"window", "releases"}
            or batch["window"] not in WINDOWS or not isinstance(batch["releases"], list)
            or not 1 <= len(batch["releases"]) <= MAX_BATCH):
        raise ValueError("Invalid release batch")
    for item in batch["releases"]:
        validate(item)


def pending(db, roles, now):
    """A publisher restart before confirmation may replay a batch, never lose it."""
    groups = defaultdict(list)
    for role, spec in sorted(roles.items()):
        try:
            version, _, due, window = eligible(db, spec, now)
        except LookupError:
            continue
        item = dict(role=role, package=spec["package"], channel=spec["channel"], version=version)
        identity = validate(item)
        last = db.execute("""SELECT version,sent FROM fleet_broadcast
                             WHERE role=? AND package=? AND channel=?""", identity).fetchone()
        # Replay to recover missed assignments and unconfirmed rollouts.
        if last and last[0] == version:
            if window == "immediate":
                interval = 30 if now < due + 300 else 300
                retry = last[1] + interval
            else:
                interval = WINDOWS[window]
                retry = (last[1] // interval + 1) * interval
            if now < retry:
                continue
        groups[window].append(item)
    for window, items in groups.items():
        for i in range(0, len(items), MAX_BATCH):
            yield {"window": window, "releases": items[i:i + MAX_BATCH]}


def subscriptions(cfg):
    """Local routing is provisioned by the host, never supplied by a broadcast."""
    routes = defaultdict(set)
    own = name(cfg["host"])
    for spec in cfg["subscriptions"]:
        target = name(spec.get("host", own))
        if target != own and target not in cfg.get("containers", {}):
            raise ValueError("Unmanaged update target")
        key = route_key(spec)
        routes[key].add(target)
    if not routes:
        raise ValueError("No enrolled subscriptions")
    return routes


def inventory(worker):
    """Only share version metadata in the existing authenticated manager registration."""
    active = {}
    for path in (worker.root / "journal").glob("*.json"):
        state = json.loads(path.read_bytes())
        if state.get("reported") and state.get("active"):
            item = state["active"]
            if worker.runtime.stopped(item):
                continue
            active[name(path.stem)] = {"package": item["packageId"], "version": item["version"]}
    return active


def select(batch, routes, installed):
    validate_batch(batch)
    snapshots = {}
    jobs = {}
    for item in batch["releases"]:
        key = route_key(item)
        role, package, _ = key
        for host in sorted(routes.get(key, ())):
            if host not in snapshots:
                snapshots[host] = installed(host)
            current = snapshots[host]
            if current is None:  # no live, authenticated container registration
                continue
            active = current.get(role)
            if active and (active["package"] != package or
                           version_tuple(active["version"]) >= version_tuple(item["version"])):
                continue
            jobs[host, role] = dict(action="reconcile", host=host, role=role, priority="immediate")
    return list(jobs.values())
