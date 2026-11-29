"""Register an existing website with a Celestia Primary inventory."""

import argparse
import json
import os
from pathlib import Path
import tempfile

from websites import LIMIT, read_document, website


def register(base, profile, destination, replace=False):
    document = read_document(destination if destination.exists() else base)
    entries = document.get("instances")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1 or not isinstance(entries, list):
        raise ValueError("Invalid base instance inventory")
    candidate = read_document(profile)
    website(candidate)
    key = tuple(candidate[field] for field in ("environment", "deployment", "service", "id"))
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or entry.get("probe") != "website":
            continue
        if tuple(entry[field] for field in ("environment", "deployment", "service", "id")) != key:
            continue
        if entry == candidate:
            if destination.exists():
                return
            break
        if not replace:
            raise ValueError("Website instance already exists. Use --replace to change its declaration.")
        entries[index] = candidate
        break
    else:
        entries.append(candidate)

    output = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(entries) > 128 or len(output) > LIMIT:
        raise ValueError("The instance inventory is full")
    with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent, delete=False) as pending:
        staged = Path(pending.name)
        pending.write(output)
    try:
        os.chmod(staged, 0o644)
        os.replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--base", type=Path, default=Path(__file__).with_name("local-instances.json"))
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    if not args.inventory.parent.is_dir():
        parser.error("The inventory directory must already exist")
    lock = args.inventory.with_name(args.inventory.name + ".write-lock")
    try:
        lock.mkdir(mode=0o700)
        try:
            register(args.base, args.profile, args.inventory, args.replace)
        finally:
            lock.rmdir()
    except (OSError, TypeError, ValueError, KeyError) as error:
        parser.error(str(error))
    print(f"Website registered in {args.inventory}")


if __name__ == "__main__":
    main()
