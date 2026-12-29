"""Private PostgreSQL voter and policy relay for a single gateway cluster (Linux)."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time


def require(condition):
    if not condition:
        raise ValueError("Invalid gateway coordinator configuration or policy")


def private(path, directory=False):
    st = path.lstat()
    require(path.is_absolute() and path.resolve() == path and st.st_uid == os.geteuid()
            and (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
            and stat.S_IMODE(st.st_mode) == (0o700 if directory else 0o600))


def read_json(path):
    private(path)
    require(path.stat().st_size <= 16384)
    value = json.loads(path.read_bytes())
    require(isinstance(value, dict))
    return value


def capacity():
    """Report CPU millicores and MiB, clipping to affinity and visible cgroup v2 limits."""
    cpu = len(os.sched_getaffinity(0)) * 1000
    ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    root = Path("/sys/fs/cgroup")
    for line in Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            path = root / line[3:].lstrip("/")
            if ".." in path.parts or not path.is_dir():
                path = root
            while path.is_relative_to(root):
                if (path / "cpu.max").is_file():
                    quota, period = (path / "cpu.max").read_text().split()
                    if quota != "max":
                        cpu = min(cpu, int(quota) * 1000 // int(period))
                if (path / "memory.max").is_file():
                    limit = (path / "memory.max").read_text().strip()
                    if limit != "max":
                        ram = min(ram, int(limit))
                path = path.parent
    return max(1, cpu), max(1, ram // (1024 * 1024))


def environment(cfg):
    # No inherited PG* options or credentials in command-line arguments.
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
    for key in ("database", "user"):
        require(re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", cfg[key]))
    port = cfg.get("port", 5432)
    require(type(port) is int and 1 <= port <= 65535)
    env.update(PGUSER=cfg["user"], PGDATABASE=cfg["database"], PGPORT=str(port),
               PGCONNECT_TIMEOUT="2", PGTARGETSESSIONATTRS="read-write",
               PGOPTIONS="-c statement_timeout=2500 -c lock_timeout=1500 -c synchronous_commit=on")
    if "socket" in cfg:
        host = cfg["socket"]
        require(Path(host).is_absolute() and "," not in host and "host" not in cfg and "address" not in cfg)
        env.update(PGHOST=host, PGREQUIREPEER=cfg.get("socket_owner", "postgres"))
        require(re.fullmatch(r"[a-z_][a-z0-9_-]{0,62}", env["PGREQUIREPEER"]))
    else:
        import ipaddress
        ip = ipaddress.ip_address(cfg["address"])
        require(ip.is_private and not ip.is_unspecified and not ip.is_multicast and not ip.is_link_local
                and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", cfg["host"]))
        private(Path(cfg["passfile"]))
        require(Path(cfg["ca"]).is_absolute())
        env.update(PGHOST=cfg["host"], PGHOSTADDR=str(ip), PGSSLROOTCERT=cfg["ca"], PGSSLMODE="verify-full",
                   PGGSSENCMODE="disable", PGPASSFILE=cfg["passfile"])
    return env


def request(cfg, action, *args):
    require(action in {"status", "poll", "propose", "publish"})
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", cfg["cluster"]))
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", cfg["node"]))
    require(all(type(arg) is int and 0 <= arg < 2**63 for arg in args))
    values = ", ".join([":'scope'", ":'actor'", *map(str, args)])
    result = subprocess.run(["psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1",
                             "-v", "scope=" + cfg["cluster"], "-v", "actor=" + cfg["node"]],
                            env=environment(cfg), input=f"SELECT gateway_coord.{action}({values});\n",
                            capture_output=True, text=True, timeout=5, check=True)
    data = json.loads(result.stdout)
    require(data["cluster"] == cfg["cluster"] and data["node"] == cfg["node"])
    return data


def valid(policy, cluster):
    require(set(policy) == {"schema_version", "cluster", "term", "revision",
                            "min_inflight", "max_inflight", "target_ms"})
    require(all(type(value) is int for k, value in policy.items() if k != "cluster"))
    require(policy["schema_version"] == 1 and policy["cluster"] == cluster
            and 1 <= policy["term"] < 2**63 and 1 <= policy["revision"] < 2**63
            and 1 <= policy["min_inflight"] <= policy["max_inflight"] <= 4096
            and 5 <= policy["target_ms"] <= 60000)


def accept(path, cluster, policy):
    valid(policy, cluster)
    if path.exists():
        prior = read_json(path)
        valid(prior, cluster)
        require(prior["term"] <= policy["term"] and prior["revision"] <= policy["revision"])
        if prior["revision"] == policy["revision"]:
            require(dict(prior, term=policy["term"]) == policy)
        if prior == policy:
            return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".policy-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(policy, stream, separators=(",", ":"), sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(tmp).unlink(missing_ok=True)


def sync(cfg, output):
    data = request(cfg, "poll", *capacity())
    policy = data["policy"]
    if (data["coordinator"] == cfg["node"] and data["requested"] > 0
            and (not policy or policy["revision"] < data["requested"])):
        data = request(cfg, "publish", data["term"], data["requested"])
        policy = data["policy"]
    if policy is None:
        return False
    now = int(time.time())
    require(data["coordinator"] and data["votes"] >= data["needed"] > 0 and data["term"] == policy["term"]
            and abs(now - data["now"]) <= 2 and now + 2 < data["expires_at"] <= data["now"] + 12)
    accept(output, cfg["cluster"], policy)
    return True


@contextmanager
def locked(path):
    private(path.parent, directory=True)
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    commands.add_parser("agent").add_argument("--once", action="store_true")
    propose = commands.add_parser("propose")
    for name in ("expected", "min-inflight", "max-inflight", "target-ms"):
        propose.add_argument("--" + name, type=int, required=True)
    args = parser.parse_args()
    cfg = read_json(args.config)
    if args.action != "agent":
        params = () if args.action == "status" else (args.expected, args.min_inflight, args.max_inflight, args.target_ms)
        print(json.dumps(request(cfg, args.action, *params)))
        return 0
    output = Path(cfg["policy_file"])
    require(output.is_absolute() and output.name == "policy.json")
    with locked(output):
        while True:
            try:
                fresh = sync(cfg, output)
                if args.once:
                    return 0 if fresh else 2
                if not fresh:
                    print("Awaiting gateway quorum or policy, keeping last accepted limits.", file=sys.stderr)
            except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
                if args.once:
                    return 1
                print("Gateway policy unavailable, keeping last accepted limits.", file=sys.stderr)
            time.sleep(2)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        sys.exit("Gateway configuration, authorization, proposal or PostgreSQL request rejected.")
