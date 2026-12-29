"""Publish a short-lived, PostgreSQL-fenced election result for MeshCore."""
import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,62}")


def check(valid):
    if not valid:
        raise ValueError("Invalid lease configuration or election")


def private(path, directory=False):
    st = path.lstat()
    check(path.is_absolute() and st.st_uid == os.geteuid()
          and (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
          and stat.S_IMODE(st.st_mode) == (0o700 if directory else 0o600))


def environment(cfg):
    # Ignore ambient PG* overrides and never put credentials on argv.
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
    check(NAME.fullmatch(cfg["node"]))
    for key in ("user", "database"):
        check(re.fullmatch("[a-z_][a-z0-9_]{0,62}", cfg[key]))
    port = cfg.get("port", 5432)
    check(type(port) is int and 1 <= port <= 65535)
    env.update(PGUSER=cfg["user"], PGDATABASE=cfg["database"], PGPORT=str(port),
               PGCONNECT_TIMEOUT="2", PGTARGETSESSIONATTRS="read-write",
               PGOPTIONS="-c statement_timeout=2500 -c lock_timeout=1500 -c synchronous_commit=on")
    if "socket" in cfg:
        host = cfg["socket"]
        check(Path(host).is_absolute() and "," not in host and "host" not in cfg and "address" not in cfg)
        env.update(PGHOST=host, PGREQUIREPEER=cfg.get("socket_owner", "postgres"))
        check(re.fullmatch("[a-z_][a-z0-9_-]{0,62}", env["PGREQUIREPEER"]))
    else:
        address = ipaddress.ip_address(cfg["address"])
        check(address.is_private and not address.is_unspecified and not address.is_multicast
              and not address.is_link_local and NAME.fullmatch(cfg["host"]))
        private(Path(cfg["passfile"]))
        check(Path(cfg["ca"]).is_absolute())
        env.update(PGHOST=cfg["host"], PGHOSTADDR=str(address), PGSSLROOTCERT=cfg["ca"],
                   PGSSLMODE="verify-full", PGGSSENCMODE="disable", PGPASSFILE=cfg["passfile"])
    return env


def publish(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream)
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(tmp).unlink(missing_ok=True)


def tick(cfg, output):
    result = subprocess.run(["psql", "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1"],
                            input="SELECT mesh_lease.tick();\n", text=True, env=environment(cfg),
                            capture_output=True, timeout=4, check=True)
    data = json.loads(result.stdout)
    now = int(time.time())
    check(data["requester"] == cfg["node"] and NAME.fullmatch(data["primary"]))
    check(all(type(data[k]) is int and data[k] > 0 for k in ("term", "expires_at", "now")))
    check(abs(now - data["now"]) <= 2 and now + 2 < data["expires_at"] <= data["now"] + 15)
    watermark = output.with_name(output.name + ".accepted")
    stamp = {"primary": data["primary"], "term": data["term"]}
    if watermark.exists():
        private(watermark)
        last = json.loads(watermark.read_text())
        check(last == stamp or last["term"] < stamp["term"])
    else:
        last = None
    if stamp != last:
        publish(watermark, stamp)
    publish(output, dict(stamp, expires_at=data["expires_at"] - 2))


def run(config, once):
    private(config)
    cfg = json.loads(config.read_text())
    output = Path(cfg["lease_file"])
    private(output.parent, directory=True)
    with output.with_name(output.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                tick(cfg, output)
                if once:
                    return 0
            except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
                print("Mesh lease unavailable", file=sys.stderr)
                output.unlink(missing_ok=True)
                if once:
                    return 1
            time.sleep(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        sys.exit(run(args.config, args.once))
    except (ValueError, KeyError, TypeError, OSError):
        sys.exit("Mesh lease configuration or lock invalid")
