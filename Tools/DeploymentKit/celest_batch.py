"""Compose ordered actions locally and execute on the currently elected primary."""
import argparse
import json
from pathlib import Path

from fleet_common import MAX_BATCH, check_job, submit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("new", "add", "show", "run"):
        part = sub.add_parser(cmd)
        part.add_argument("file", type=Path)
        if cmd == "add":
            part.add_argument("action", choices=["assign", "reconcile", "status"])
            part.add_argument("host")
            part.add_argument("role")
        if cmd == "run":
            part.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "new":
        with args.file.open("x", encoding="utf-8") as file:
            file.write("[]\n")
        return 0
    jobs = [check_job(item) for item in json.loads(args.file.read_bytes())]
    if args.command == "add":
        if len(jobs) >= MAX_BATCH:
            parser.error("Batch is full")
        jobs.append(check_job({"action": args.action, "host": args.host, "role": args.role}))
        args.file.write_text(json.dumps(jobs, indent=2) + "\n", encoding="utf-8")
    elif args.command == "show":
        print(json.dumps(jobs, indent=2))
    else:
        response = submit(json.loads(args.config.read_bytes()), jobs)
        print(json.dumps(response, indent=2))
        return int(len(response["results"]) != len(jobs) or not all(item["ok"] for item in response["results"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
