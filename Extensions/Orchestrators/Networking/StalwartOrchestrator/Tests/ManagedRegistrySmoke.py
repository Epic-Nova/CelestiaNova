"""Two real Stalwart nodes on a private, Celestia-managed PostgreSQL database.

Pre-pull redis:7-alpine, postgres:17-alpine and stalwartlabs/stalwart:v1.4.0. The Docker host
needs local bind mounts and Compose v2. No host port or external DNS is used.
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
cluster = "smoke-" + secrets.token_hex(5)
instance = "mail-" + cluster
project = "celestia-postgres-" + instance
network = project + "_private"
containers = []


def docker(*args, check=True, data=None):
    return subprocess.run(["docker", *args], input=data, capture_output=True, timeout=100, check=check)


with tempfile.TemporaryDirectory(prefix="celestia-managed-") as tmp:
    root = Path(tmp).resolve()
    runtime = root / "runtime"
    pki = root / "pki"
    runtime.mkdir(mode=0o700)
    pki.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("KEYFORGE_", "GATEWAY_", "CELESTIA_", "WIREGUARD_", "STALWART_"))}
    env.update(CELESTIA_LOG_DIRECTORY=str(root / "logs"), CELESTIA_RUNTIME_ROOT=str(runtime),
               CREDENTIALS_DIRECTORY=str(root), KEYFORGE_PKI_ROOT=str(pki), STALWART_MAIL_ADDRESS="127.0.0.1",
               WIREGUARD_PRIVATE_KEY="keyforge://wireguard/test")
    protected = []

    def credential(name, value):
        file = root / ("keyforge_" + name)
        file.write_text(value + "\n")
        file.chmod(0o600)
        protected.append(value.encode())

    def action(flag, value, *, fail=False, **settings):
        extension = flag.split("-")[0]
        if extension != "keyforge":
            extension += "orchestrator"
        result = subprocess.run(
            [package / "bin/CelestiaNova", "--run-once", "--load-extension", extension, "--status-file",
             root / "status/status.json", "--" + flag, value], cwd=package, capture_output=True, timeout=300,
            env={**env, **settings})
        assert all(secret not in result.stdout + result.stderr for secret in protected)
        assert result.returncode in (0, 1), (flag, result.returncode)
        reply, = [json.loads(line) for line in result.stdout.splitlines() if line.startswith(b"{")]
        assert result.returncode == int(fail), (flag, reply.get("error", result.returncode))
        return reply

    def database_id():
        result = docker("ps", "-q", "--filter", "label=com.docker.compose.project=" + project).stdout.strip()
        assert result
        return result.decode()

    credential("pki-ca-password", secrets.token_hex(32))
    admin_pw = secrets.token_hex(32)
    credential("postgresql-" + instance + "-admin", admin_pw)
    credential("postgresql-" + instance + "-application", admin_pw)
    action("postgresql-prepare", instance, fail=True)
    credential("postgresql-" + instance + "-application", secrets.token_hex(32))
    credential("stalwart-coordinator-" + cluster, secrets.token_hex(32))
    action("keyforge-ca", "init")
    db_folder = runtime / "postgresql" / instance
    coordinator = runtime / "stalwart-registry" / cluster
    admin = coordinator / "admin.json"
    try:
        for i in (1, 2):
            profile = cluster + "-" + str(i)
            credential("wireguard-test", base64.b64encode(secrets.token_bytes(32)).decode())
            env.update(WIREGUARD_ADDRESS=f"10.74.{i}.1/30", WIREGUARD_PEER_ADDRESS=f"10.74.{i}.2",
                       WIREGUARD_LISTEN_PORT=str(51820 + i),
                       WIREGUARD_PEER_PUBLIC_KEY=base64.b64encode(secrets.token_bytes(32)).decode())
            # Only the first invocation supplies a registry and cluster choice.
            settings = dict(STALWART_REGISTRY="managed", STALWART_CLUSTER=cluster) if i == 1 else {}
            receipt = action("stalwart-registry-up", profile, **settings)
            assert receipt["status"] == "registry-ready" and receipt["registry"] == "managed"
            assert receipt["cluster"] == cluster and receipt["hostname"] == f"mlsrv{i}.epicnova.net"
            if i == 1:
                database = database_id()
                assert admin.stat().st_mode & 0o777 == 0o600
                login = json.loads(admin.read_text())
                protected.append(login["secret"].encode())
                assert login["username"] == "admin@epicnova.net"
                inspected = json.loads(docker("inspect", database).stdout)[0]
                assert not inspected["HostConfig"]["PortBindings"]
                assert json.loads(docker("network", "inspect", network).stdout)[0]["Internal"]
                flags = docker("exec", database, "psql", "-U", "postgres", "-d", "celestia", "-Atqc",
                               "SELECT rolsuper OR rolcreatedb OR rolcreaterole FROM pg_roles WHERE rolname='celestia'")
                assert flags.stdout.strip() == b"f"
            else:
                assert database_id() == database and json.loads(admin.read_text()) == login
            directory = runtime / "stalwart" / profile
            manifest = json.loads((directory / "compose.json").read_text())
            assert manifest["networks"]["registry"] == {"external": True, "name": network}
            assert manifest["services"]["wireguard"]["networks"] == ["default", "registry"]
            assert all(secret not in (directory / "compose.json").read_bytes()
                       + (db_folder / "compose.json").read_bytes()
                       + (coordinator / "compose.json").read_bytes() for secret in protected)
            assert admin_pw.encode() not in (directory / "credential").read_bytes()
            docker("compose", "--env-file", "/dev/null", "-f", directory / "compose.json", "config", "--quiet")
            # Exercise the generated service on the private network without
            # requiring the test host to expose mail ports or support WireGuard.
            mail = manifest["services"]["mail"]
            mounts = [part for path in mail["volumes"] if path.startswith("/") for part in ("-v", path)]
            settings = [part for key, value in mail["environment"].items() for part in ("-e", key + "=" + value)]
            node = docker("run", "-d", "--pull", "never", "--network", network, "--user", mail["user"],
                          *settings, *mounts, "--entrypoint", mail["entrypoint"][0], mail["image"],
                          *mail["entrypoint"][1:]).stdout.decode().strip()
            containers.append(node)
            for _ in range(60):
                if not docker("exec", node, "curl", "--noproxy", "*", "-fs", "http://127.0.0.1:8080/healthz/live",
                              check=False).returncode:
                    break
                time.sleep(1)
            else:
                raise RuntimeError("Managed member did not reach readiness.")
            # A real administrator login must work independently on both nodes.
            auth = ('user = "' + login["username"] + ':' + login["secret"] + '"\n').encode()
            query = json.dumps({"using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
                                "methodCalls": [["x:Domain/query", {}, "domains"],
                                                 ["x:Coordinator/get", {"ids": ["singleton"]}, "coordination"],
                                                 ["x:InMemoryStore/get", {"ids": ["singleton"]}, "memory"]]})
            response = docker("exec", "-i", node, "curl", "--noproxy", "*", "-fs", "--config", "-",
                              "-H", "Content-Type: application/json", "-d", query,
                              "http://127.0.0.1:8080/jmap/", data=auth)
            methods = json.loads(response.stdout)["methodResponses"]
            assert methods[0][1]["ids"]
            assert methods[1][1]["list"][0]["@type"] == "Default"
            assert methods[2][1]["list"][0]["@type"] == "Redis"
        # Stalwart 1.4 uses this Redis channel for native cluster broadcasts.
        redis = docker("ps", "-q", "--filter", "label=com.docker.compose.project=celestia-mail-cache-" + cluster).stdout.strip().decode()
        assert redis and not json.loads(docker("inspect", redis).stdout)[0]["HostConfig"]["PortBindings"]
        for _ in range(20):
            count = docker("exec", redis, "/bin/sh", "-ec",
                           'export REDISCLI_AUTH="$(/bin/cat /run/keyforge/coordinator)"\n'
                           '/usr/local/bin/redis-cli --raw PUBSUB NUMSUB stwt.agora')
            if count.stdout.splitlines() == [b"stwt.agora", b"2"]:
                break
            time.sleep(1)
        else:
            raise AssertionError("Missing live Redis cluster subscribers")
        dump = docker("exec", database, "pg_dump", "--data-only", "-U", "postgres", "celestia").stdout
        for i in (1, 2):
            assert f"mlsrv{i}.epicnova.net".encode().hex().encode() in dump
        action("stalwart-prepare", profile, fail=True, STALWART_REGISTRY="standalone")
        action("stalwart-registry-down", cluster, fail=True)
        action("postgresql-down", instance, fail=True)
        for node in containers:
            docker("rm", "-fv", node)
        containers.clear()
        action("stalwart-registry-down", cluster)
        action("stalwart-registry-up", profile)
        assert json.loads(admin.read_text()) == login
        print("Managed PostgreSQL, two authenticated members, live Redis subscriptions and persistent restart passed.")
    finally:
        for node in containers:
            docker("rm", "-fv", node, check=False)
        if (coordinator / "compose.json").is_file():
            docker("compose", "--env-file", "/dev/null", "-p", "celestia-mail-cache-" + cluster,
                   "-f", coordinator / "compose.json", "down", "-v", check=False)
        if (db_folder / "compose.json").is_file():
            docker("compose", "--env-file", "/dev/null", "-p", project, "-f", db_folder / "compose.json",
                   "down", "-v", check=False)
