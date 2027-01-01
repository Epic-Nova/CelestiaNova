"""One transition per request. Never accept user claims, raw logs or keys on the command line."""

import argparse
import json
from pathlib import Path
from fleet_common import call
from private_service import private_config


def submit(cfg, action, service, version, digest, stage=None, proof=None, checks=None):
    data = dict(action=action, service=service, version=version, sha256=digest)
    if action != "status":
        data.update(stage=stage, proof=proof)
    if action == "attest":
        data["checks"] = checks
    return call(
        cfg,
        cfg["origin"],
        "/v1/promotions",
        data,
        mutual=True,
        token=cfg["promotion_token_file"],
        timeout=12,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["status", "attest", "promote", "approve"])
    parser.add_argument("--client", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--stage")
    parser.add_argument("--proof", help="SHA-256 of reviewed CI or monitoring report")
    parser.add_argument(
        "--checks",
        type=Path,
        help="CI-only JSON file mapping every required check to a boolean",
    )
    args = parser.parse_args()
    if args.action != "status" and not (args.stage and args.proof):
        parser.error("Supply the reviewed --stage and --proof")
    if (args.action == "attest") != bool(args.checks):
        parser.error("--checks is required only when submitting test results")
    print(
        json.dumps(
            submit(
                private_config(Path(args.client).absolute()),
                args.action,
                args.service,
                args.version,
                args.sha256,
                args.stage,
                args.proof,
                json.loads(args.checks.read_text()) if args.checks else None,
            ),
            indent=2,
        )
    )
