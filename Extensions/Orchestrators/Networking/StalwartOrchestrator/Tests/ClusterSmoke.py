"""Start two real Stalwart nodes on a disposable, isolated PostgreSQL registry.

This checks the shared store, host leases and native listeners. No host ports,
WireGuard interface or outbound mail are used. Pre-pull both images.
"""
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

package = Path(sys.argv[1]).resolve()
name = "celestia-lease-" + secrets.token_hex(6)
containers = []


def docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, timeout=60, check=check)


def start(label, *args):
    container = docker("run", "-d", "--pull", "never", "--name", name + "-" + label, "--network", name,
                       *args).stdout.decode().strip()
    containers.append(container)
    return container


def ready(container, *command):
    for _ in range(40):
        if not docker("exec", container, *command, check=False).returncode:
            return
        time.sleep(1)
    raise RuntimeError("Container unavailable. Check the registry and image versions.")


with tempfile.TemporaryDirectory(prefix="celestia-registry-") as tmp:
    root = Path(tmp).resolve()
    (root / "runtime").mkdir(mode=0o700)
    password = secrets.token_hex(32)
    (root / "db-password").write_text(password)
    (root / "db-password").chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("KEYFORGE_", "GATEWAY_", "CELESTIA_", "WIREGUARD_", "STALWART_"))}
    env.update(CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_RUNTIME_ROOT=str(root / "runtime"),
               CREDENTIALS_DIRECTORY=str(root), KEYFORGE_PKI_ROOT=str(root / "pki"),
               WIREGUARD_PRIVATE_KEY="keyforge://wireguard/test", STALWART_MAIL_ADDRESS="127.0.0.1",
               STALWART_CLUSTER="local")
    (root / "pki").mkdir(mode=0o700)
    (root / "keyforge_pki-ca-password").write_text(secrets.token_hex(32))
    (root / "keyforge_stalwart-registry-local").write_text(json.dumps({
        "@type": "PostgreSql", "host": "db", "port": 5432, "database": "postgres",
        "authUsername": "postgres", "authSecret": {"@type": "Value", "secret": password}, "useTls": False
    }))

    def action(extension, *args):
        result = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", extension, "--status-file",
                        root / "status/status.json", *args], cwd=package, capture_output=True, text=True, env=env, timeout=20)
        if result.returncode:
            raise AssertionError([line for line in result.stdout.splitlines() if line.startswith("{") and password not in line])

    action("keyforge", "--keyforge-ca", "init")
    docker("network", "create", "--internal", name)
    try:
        db = start("postgres", "--network-alias", "db", "-v", f"{root}/db-password:/run/db-password:ro",
                   "-e", "POSTGRES_PASSWORD_FILE=/run/db-password", "postgres:17-alpine")
        ready(db, "pg_isready", "-U", "postgres")
        for i in (1, 2):
            (root / "keyforge_wireguard-test").write_text(base64.b64encode(secrets.token_bytes(32)).decode())
            env.update(WIREGUARD_ADDRESS=f"10.75.{i}.1/30", WIREGUARD_PEER_ADDRESS=f"10.75.{i}.2",
                       WIREGUARD_LISTEN_PORT=str(51820 + i),
                       WIREGUARD_PEER_PUBLIC_KEY=base64.b64encode(secrets.token_bytes(32)).decode())
            action("stalwartorchestrator", "--stalwart-prepare", f"node-{i}")
            folder = root / "runtime/stalwart" / f"node-{i}"
            mail = json.loads((folder / "compose.json").read_text())["services"]["mail"]
            settings = [part for key, value in mail["environment"].items() for part in ("-e", key + "=" + value)]
            mounts = [part for value in mail["volumes"] if value.startswith("/") for part in ("-v", value)]
            node = start(f"node-{i}", "--user", mail["user"], *settings, *mounts, "--entrypoint", mail["entrypoint"][0],
                         mail["image"], *mail["entrypoint"][1:])
            ready(node, "curl", "--noproxy", "*", "-fsS", "http://127.0.0.1:8080/healthz/live")
        dump = docker("exec", db, "pg_dump", "--data-only", "-U", "postgres").stdout
        for i in (1, 2):
            assert f"mlsrv{i}.epicnova.net".encode().hex().encode() in dump, "Missing shared node lease"
        print("Two Stalwart nodes registered distinct host leases in the shared PostgreSQL store.")
    finally:
        for container in reversed(containers):
            docker("rm", "-fv", container, check=False)
        docker("network", "rm", name, check=False)
