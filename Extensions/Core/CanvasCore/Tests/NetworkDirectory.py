"""Offline interop test for the directory publisher and the C++ consumers."""
from pathlib import Path
import subprocess
import sys
import tempfile

PUBLISHER = Path("Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/deploy/discovery/publish_networks.py")


def signed(work, origin="https://directory.example"):
    key = work / "signing.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", key], check=True)
    key.chmod(0o600)
    pin = work / "pin.json"
    files = []
    for revision, ttl in ((1, 1800), (2, 3600), (2, 7200)):
        output = work / "web" / f"list-{ttl}.json"
        args = [sys.executable, PUBLISHER, "--key", key, "--networks", "Configs/networks.example.json",
                "--origin", origin, "--revision", str(revision), "--ttl", str(ttl),
                "--output", output]
        result = subprocess.check_output(args)
        if revision == 1:
            pin.write_bytes(result)
        files.append(output)
    assert subprocess.run(args, capture_output=True).returncode != 0
    return (*files, pin)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        subprocess.run([sys.argv[1], root, *signed(root)], check=True)
