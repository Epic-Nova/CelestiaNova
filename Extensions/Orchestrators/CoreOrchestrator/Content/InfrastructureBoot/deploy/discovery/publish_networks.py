#!/usr/bin/env python3
"""Sign an offline Second-Party directory. Stdout carries the local trust pin."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

PURPOSE = b"CelestiaNova networks v1\n"
ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def origin(value, *, directory=False):
    match = re.fullmatch(r"https://([a-z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?", value)
    if not match or int(match[2] or "443") > 65535:
        raise ValueError("A canonical HTTPS origin is required")
    if directory and match[1] in ("localhost", "127.0.0.1"):
        return value
    labels = match[1].split(".")
    if (len(labels) < 2 or labels[-1] == "localhost" or not labels[-1].isalpha()
            or any(not 1 <= len(label) <= 63 or label.startswith("-") or label.endswith("-") for label in labels)):
        raise ValueError("Invalid host")
    return value


def validate(rows):
    if not isinstance(rows, list) or len(rows) > 32:
        raise ValueError("Expected at most 32 entries")
    ids = {"epic-nova", "local-dev"}
    labels = {"epic nova", "local development"}
    gateways = {"https://gateway.api.epicnova.net"}
    for row in rows:
        if set(row) != {"id", "label", "party", "gateway"} or row["party"] != "second":
            raise ValueError("Expected Second-Party network")
        key, label, gateway = row["id"], row["label"], origin(row["gateway"]).removesuffix(":443")
        if (not re.fullmatch("[a-z0-9-]{1,63}", key) or key.strip("-") != key or key in ids or gateway in gateways
                or not re.fullmatch("[ -~]{1,64}", label) or label.strip() != label or label.lower() in labels):
            raise ValueError("Invalid or duplicate network")
        ids.add(key)
        labels.add(label.lower())
        gateways.add(gateway)


def compact(item):
    return json.dumps(item, separators=(",", ":"), sort_keys=True, allow_nan=False)


def publish(args):
    info = args.key.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Use a private signing key file (0600)")
    if args.key.resolve().is_relative_to(args.output.parent.resolve()):
        raise ValueError("Keep the signing key outside the web directory")
    if not 1 <= args.revision < 2 ** 64 or not 1 <= args.ttl <= 86400:
        raise ValueError("Use a positive revision and a lifetime of 1 to 86400 seconds")
    rows = json.loads(args.networks.read_bytes(), object_pairs_hook=unique)["networks"]
    validate(rows)
    now = int(time.time())
    payload = compact({"schema_version": 1, "origin": origin(args.origin, directory=True), "networks": rows,
                       "revision": args.revision, "issued_at": now, "expires_at": now + args.ttl})
    pub = subprocess.check_output(["openssl", "pkey", "-in", args.key, "-pubout", "-outform", "DER"])
    if not pub.startswith(ED25519_SPKI) or len(pub) != len(ED25519_SPKI) + 32:
        raise ValueError("Expected an Ed25519 signing key")
    with tempfile.TemporaryDirectory() as work:
        message = Path(work) / "message"
        message.write_bytes(PURPOSE + payload.encode("utf-8"))
        signature = subprocess.check_output(
            ["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", args.key, "-in", message])
    body = compact({"payload": payload, "signature": signature.hex()}) + "\n"
    if len(body) > 65536:
        raise ValueError("Directory exceeds client limit")
    if args.output.exists():
        previous = json.loads(json.loads(args.output.read_bytes())["payload"])
        if previous["revision"] >= args.revision or previous["origin"] != args.origin:
            raise ValueError("Expected higher revision and same origin")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as pending:
        pending.write(body)
    try:
        os.chmod(pending.name, 0o644)
        os.replace(pending.name, args.output)
    finally:
        Path(pending.name).unlink(missing_ok=True)
    return {"schema_version": 1, "origin": args.origin, "minimum_revision": args.revision,
            "public_key": pub[len(ED25519_SPKI):].hex()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--networks", type=Path, required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--ttl", type=int, default=3600)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(publish(parser.parse_args()), indent=2))
