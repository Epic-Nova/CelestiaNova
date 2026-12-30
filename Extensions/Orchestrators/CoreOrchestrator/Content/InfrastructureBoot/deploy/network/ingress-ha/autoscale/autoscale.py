"""One timer tick for a pre-enrolled Celestia regional gateway pool."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import ssl
import stat
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "celestia"))
from server_registry import API, MAX_BYTES, UNAVAILABLE, number, private_json, require, write_json

SCOPE = ("environment", "deployment", "shard", "group", "region", "workload_cluster")
MAX_SAMPLE_AGE = 10
OBSERVER_API = "/v1/ingress/load"
DEFAULTS = dict(up_percent=75, down_percent=25, up_samples=3, down_samples=24, cooldown_seconds=60)


def settings(config):
    require(config["enabled"] is True)
    files = config["observers"]
    require(isinstance(files, list) and 1 <= len(files) <= 32 and len(set(files)) == len(files))
    require(all(Path(path).is_absolute() or path.startswith("https://") for path in files))
    options = config.get("policy", {})
    require(isinstance(options, dict) and options.keys() <= DEFAULTS.keys())
    policy = DEFAULTS | options
    number(policy["up_percent"], 50, 95)
    number(policy["down_percent"], 1, policy["up_percent"] // 2)
    number(policy["up_samples"], 2, 60)
    number(policy["down_samples"], policy["up_samples"] + 1, 1200)
    number(policy["cooldown_seconds"], 30, 3600)
    return policy


def pressure(config, view, snapshots, now, policy):
    """High on any observer, low only with complete healthy agreement."""
    targets = view["targets"]
    times, high, low = [], False, True
    busy = {key: 0 for key in targets}
    safe_to_park = {k for k, t in targets.items() if t["tier"] == "reserve"
                    and t["state"] == "ready" and t["healthy"]}
    wake = [k for k, t in targets.items() if t["tier"] == "reserve" and t["state"] == "standby" and t["healthy"]]
    for sample in snapshots:
        observed = number(sample["observed"])
        require(number(sample["schema_version"]) == 1 and 0 <= now - observed < MAX_SAMPLE_AGE)
        times.append(observed)
        rows = {}
        for row in sample["targets"]:
            if row["group"] == config["group"] and row["region"] == config["region"]:
                require(all(row[k] == config[k] for k in SCOPE))
                require(all(type(row[k]) is bool for k in ("eligible", "workload_eligible", "workload_ready")))
                require(row["id"] not in rows and
                        (row["id"] in targets or not (row["eligible"] or row["workload_eligible"])))
                rows[row["id"]] = row
        # A standby slot is not routed yet. Check the independent direct
        # workload probe on every ingress before asking the Primary to resume it.
        wake = [k for k in wake if rows[k]["workload_ready"]]
        demand, capacity = 0, 0
        for key, target in targets.items():
            row = rows[key]
            limit = number(row["limit"])
            active = number(row["active"], 0, limit)
            forecast = number(row["forecast_active"], 0, limit)
            pressure_percent = number(row["pressure_percent"], 0, 100)
            busy[key] += active
            # Do not let stale policy propagation cause another action.
            if target["state"] != "ready":
                require(not (row["eligible"] or row["workload_eligible"]))
            eligible = target["healthy"] and row["eligible"] and row["workload_eligible"] and row["workload_ready"]
            demand += max(active * 100, forecast * 100, pressure_percent * limit if eligible else 0)
            if eligible:
                capacity += limit
            if target["tier"] == "base" and not eligible:
                high = True
            if target["state"] != "standby" and (not eligible or now - target["activated"] < 30):
                low = False
        high |= capacity == 0 or demand >= policy["up_percent"] * capacity
        low &= demand <= policy["down_percent"] * capacity
        safe_to_park = {k for k in safe_to_park if demand < policy["up_percent"] * (capacity - rows[k]["limit"])}
    if high:
        return times, "resume", wake[0] if wake else None
    if low and safe_to_park:
        return times, "standby", min(safe_to_park, key=lambda k: (busy[k], k))
    return times, "hold", None


def decide(config, view, snapshots, now, previous):
    policy = settings(config)
    require(len(snapshots) == len(config["observers"]) and all(config[k] == view[k] for k in SCOPE))
    ticket = dict(term=number(view["term"]), generation=number(view["generation"]))
    stamp = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    times, action, slot = pressure(config, view, snapshots, now, policy)
    count, until = 1, 0
    if previous:
        until = number(previous["until"], 0)
        if previous["config"] == stamp:
            require((ticket["term"], ticket["generation"]) >= (previous["term"], previous["generation"]))
            gaps = [a - b for a, b in zip(times, previous["times"], strict=True)]
            require(min(gaps) >= 0)
            if min(gaps) == 0:
                return previous, None, "duplicate"
            if (max(gaps) <= MAX_SAMPLE_AGE and previous["action"] == action
                    and previous["term"] == ticket["term"] and previous["generation"] == ticket["generation"]):
                count += previous["count"]
    state = dict(**ticket, times=times, action=action, count=count, until=until, config=stamp)
    if action == "hold":
        return state, None, "hold"
    if slot is None:
        return state, None, "no-healthy-reserve"
    if now < until:
        return state, None, "cooldown"
    if count < policy["up_samples" if action == "resume" else "down_samples"]:
        return state, None, "sampling"
    state.update(count=0, until=now + policy["cooldown_seconds"])
    return state, dict(**ticket, action=action, id=slot), action


def client_tls(config):
    tls = ssl.create_default_context(cafile=config["ca_file"])
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(config["cert"], config["key"])
    return tls


def request(origin, tls, path, change=None, timeout=4):
    target = urlsplit(origin)
    require(target.scheme == "https" and target.hostname and target.username is None and target.password is None
            and not (target.path or target.query or target.fragment))
    client = http.client.HTTPSConnection(target.hostname, number(target.port, 1, 65535), context=tls, timeout=timeout)
    try:
        client.request("POST" if change else "GET", path,
                       json.dumps(change).encode() if change else None, {"Content-Type": "application/json"})
        response = client.getresponse()
        require(response.status == 200 and response.headers.get_content_type() == "application/json")
        raw = response.read(MAX_BYTES + 1)
        require(len(raw) <= MAX_BYTES)
        return json.loads(raw)
    finally:
        client.close()


def collect(config):
    sources = config["observers"]
    if all(Path(path).is_absolute() for path in sources):
        return [private_json(filename) for filename in sources]
    tls = client_tls(config["observer_client"])

    def read(source):
        if Path(source).is_absolute():
            return private_json(source)
        return request(source, tls, OBSERVER_API, timeout=1.5)

    # A WAN round-trip does not block the ingress or multiply by every observer.
    with ThreadPoolExecutor(max_workers=8) as workers:
        return list(workers.map(read, sources))


class Authority:
    def __init__(self, config):
        self.origin = config["registry"]
        self.tls = client_tls(config)

    def call(self, change=None):
        return request(self.origin, self.tls, API + "capacity", change)


def tick(config):
    if config["enabled"] is False:
        return {"result": "disabled"}
    settings(config)
    directory = Path(config["state_dir"])
    st = directory.lstat()
    require(directory.is_absolute() and stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
    path = directory / "samples.json"
    with os.fdopen(os.open(directory / "scale.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = private_json(path) if path.exists() else None
        registry = Authority(config)
        view = registry.call()
        samples = collect(config)
        state, change, reason = decide(config, view, samples, int(time.time()), previous)
        if state != previous:
            # Persist the cooldown before sending. Never retry an ambiguous commit blindly.
            write_json(path, state)
        result = dict(group=config["group"], region=config["region"], result=reason)
        if change:
            updated = registry.call(change)
            row = updated["targets"][change["id"]]
            require(updated["term"] == change["term"] and updated["generation"] > change["generation"]
                    and row["state"] == ("ready" if change["action"] == "resume" else "standby"))
            result.update(id=change["id"], term=updated["term"], generation=updated["generation"])
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    try:
        print(json.dumps(tick(private_json(parser.parse_args().config))))
    except UNAVAILABLE:
        sys.exit("No confirmed capacity change. Check policy, telemetry and elected registry.")
