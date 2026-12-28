"""KeyForge workload KVS. Secrets never enter the assignment, queue, journal or CLI."""
from fleet_common import call


def credential(cfg, usage):
    vault = cfg["keyforge"]
    key = vault["keys"][usage]
    record = call(cfg, vault["origin"], "/v1/kvs/read", {"shard_id": vault["shard"], "key": key},
                  token=vault["workload_token_file"], timeout=10)
    value = record["value"]
    if not isinstance(value, dict):
        raise ValueError("Invalid KeyForge credential contract")
    return value


def authorization(cfg, usage, legacy_file=None):
    if "keyforge" in cfg:
        token = credential(cfg, usage)["token"]
        if not isinstance(token, str) or len(token) < 16:
            raise ValueError("Missing workload token")
        return {"bearer": token}
    if legacy_file:
        return {"token": cfg[legacy_file]}
    raise ValueError("KeyForge required for external resources")
