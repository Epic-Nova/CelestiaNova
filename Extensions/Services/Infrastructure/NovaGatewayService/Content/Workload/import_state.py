"""Offline cutover of legacy SHA-256 gateway records. Only --apply writes to PostgreSQL."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def unique(entries):
    data = dict(entries)
    if len(data) != len(entries):
        raise ValueError("Duplicate JSON key")
    return data


def integer(value):
    if (type(value) not in (int, Decimal) or not 1 <= value <= 9007199254740991
            or int(value) != value):
        raise ValueError("Invalid record number")
    return int(value)


def snapshot(cluster, directory, manifest):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", cluster):
        raise ValueError("Invalid cluster")
    shards = json.loads(manifest.read_text(encoding="utf-8"))
    if (not isinstance(shards, list) or not shards or
            not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", s)
                    for s in shards) or len(set(shards)) != len(shards)):
        raise ValueError("Expected a nonempty list of distinct shard names")
    expected = {hashlib.sha256(s.encode("ascii")).hexdigest() + ".json": s for s in shards}
    if directory.is_symlink() or set(os.listdir(directory)) != set(expected):
        raise ValueError("Snapshot and shard manifest differ")
    rows = []
    for name, shard in expected.items():
        fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Expected a regular file")
            raw = os.read(fd, 4097)
        finally:
            os.close(fd)
        if len(raw) > 4096:
            raise ValueError("Record too large")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_float=Decimal)
        if not isinstance(data, dict) or set(data) != {"revision", "configuration"}:
            raise ValueError("Invalid record fields")
        cfg = data["configuration"]
        if not isinstance(cfg, dict) or set(cfg) != {"cpu_millicores", "memory_bytes"}:
            raise ValueError("Invalid configuration fields")
        # Only the strict ASCII identifiers above and canonical integers enter SQL.
        rows.append(f"('{cluster}','{shard}',{integer(data['revision'])}::bigint,"
                    f"{integer(cfg['cpu_millicores'])}::bigint,{integer(cfg['memory_bytes'])}::bigint)")
    return rows


def transfer(cluster, rows, write):
    values = ",\n".join(rows)
    insert = ""
    if write:
        insert = f"""
        IF EXISTS (SELECT 1 FROM gateway_workload.record WHERE cluster='{cluster}') THEN
            RAISE EXCEPTION 'Target cluster is not empty';
        END IF;
        INSERT INTO gateway_workload.record (cluster,shard,revision,cpu_millicores,memory_bytes)
            VALUES {values};
        """
    sql = f"""
    BEGIN;
    SET LOCAL ROLE gateway_workload_owner;
    SET LOCAL search_path = pg_catalog, pg_temp;
    SET LOCAL lock_timeout = '5s';
    LOCK TABLE gateway_workload.record IN SHARE ROW EXCLUSIVE MODE;
    DO $check$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM gateway_workload.member WHERE cluster='{cluster}') THEN
            RAISE EXCEPTION 'Unknown target cluster';
        END IF;
        {insert}
        IF EXISTS (
            WITH incoming AS (VALUES {values}),
                 stored AS (SELECT cluster,shard,revision,cpu_millicores,memory_bytes
                            FROM gateway_workload.record WHERE cluster='{cluster}')
            (TABLE incoming EXCEPT TABLE stored) UNION ALL (TABLE stored EXCEPT TABLE incoming)
        ) THEN
            RAISE EXCEPTION 'Snapshot mismatch';
        END IF;
    END;
    $check$;
    COMMIT;
    """
    subprocess.run(["psql", "-X", "-w", "-q", "-v", "ON_ERROR_STOP=1"], input=sql,
                   text=True, timeout=120, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cluster")
    parser.add_argument("directory", type=Path)
    parser.add_argument("shards", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Import only into an empty cluster")
    mode.add_argument("--verify", action="store_true", help="Compare every record with PostgreSQL")
    args = parser.parse_args()
    rows = snapshot(args.cluster, args.directory, args.shards)
    if args.apply or args.verify:
        transfer(args.cluster, rows, args.apply)
    action = "imported and verified" if args.apply else "verified" if args.verify else "validated locally"
    print(f"{args.cluster}: {len(rows)} record(s) {action}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ArithmeticError, subprocess.SubprocessError) as error:
        print(f"Workload migration failed: {error}", file=sys.stderr)
        sys.exit(1)
