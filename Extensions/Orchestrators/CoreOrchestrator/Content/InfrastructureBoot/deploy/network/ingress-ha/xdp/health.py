"""Send verified, same-region HAProxy weights to nova-xdp via a private pipe."""
import argparse
import asyncio
import json
from pathlib import Path
import ssl
import sys
import time

# Install the xdp directory alongside the regional manifest validator.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import regional_edge as edge


def pair(manifest, local, peer, vip):
    here = edge.select(manifest, local, True)
    there = edge.select(manifest, peer, True)
    if here.region != there.region or here.node == there.node or here.vip != vip:
        raise ValueError("need distinct nodes in the same region and the configured VIP")
    return here, there


async def healthy(address, context, *, local, port=443):
    try:
        return await asyncio.wait_for(
            edge.local_status(address, context, port, local_only=local), timeout=1.5)
    except (OSError, TimeoutError, ValueError, RecursionError, asyncio.IncompleteReadError,
            asyncio.LimitOverrunError):
        return False


class Admission:
    """Stop admitting on a failed check, require two good checks to recover."""
    def __init__(self, weight):
        if not 0 <= weight <= 1000:
            raise ValueError("weights must be between 0 and 1000")
        self.weight = weight
        self.successes = 0

    def update(self, ready):
        self.successes = min(2, self.successes + 1) if ready else 0
        return self.weight if self.successes == 2 else 0


async def watch(here, there, local, peer):
    context = ssl.create_default_context(cafile=here.ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    previous = None
    while True:
        started = time.monotonic_ns()
        results = await asyncio.gather(healthy(here.address, context, local=True),
                                       healthy(there.address, context, local=False))
        weights = (local.update(results[0]), peer.update(results[1]))
        if weights != previous:
            print(f"nova-xdp {here.node}={weights[0]} {there.node}={weights[1]}", file=sys.stderr)
            previous = weights
        # The controller checks the observation's age using the same clock.
        print(started, *weights, flush=True)
        await asyncio.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--local", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--vip", required=True)
    parser.add_argument("--local-weight", type=int, default=100)
    parser.add_argument("--peer-weight", type=int, default=100)
    args = parser.parse_args()
    manifest = json.loads(args.config.read_text(), object_pairs_hook=edge.distinct)
    here, there = pair(manifest, args.local, args.peer, args.vip)
    asyncio.run(watch(here, there, Admission(args.local_weight), Admission(args.peer_weight)))


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        sys.stdout = None  # The controller detached.
