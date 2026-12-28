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


def start_member(mail, profile):
    mounts = [part for path in mail["volumes"] if path.startswith("/") for part in ("-v", path)]
    settings = [part for key, value in mail["environment"].items() for part in ("-e", key + "=" + value)]
    node = docker("run", "-d", "--pull", "never", "--network", network, "--user", mail["user"],
                  "--label", "com.docker.compose.project=celestia-mail-" + profile,
                  "--label", "com.docker.compose.service=mail",
                  "--label", "com.docker.compose.container-number=1",
                  "--label", "com.docker.compose.oneoff=False",
                  "--label", "com.docker.compose.config-hash=test",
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
    return node


def registry_call(node, auth, method, params):
    """Keep passwords and JSON with credentials off the command line."""
    payload = json.dumps({"using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
                          "methodCalls": [[method, params, "registry"]]})
    config = auth + ("data = " + json.dumps(payload) + "\n").encode()
    result = docker("exec", "-i", node, "curl", "--noproxy", "*", "-fsS", "--max-time", "15",
                    "--config", "-", "-H", "Content-Type: application/json", "http://127.0.0.1:8080/jmap/",
                    data=config)
    (name, body, tag), = json.loads(result.stdout)["methodResponses"]
    assert tag == "registry"
    return name, body


def create_mailbox(profile, login, action, credential, root, env):
    """Use Celestia's management surface over the private container loopback."""
    credential("stalwart-management-" + profile, login["username"] + ":" + login["secret"])
    path = root / "mail-request.json"

    def manage(operation, fail=False, **fields):
        path.write_text(json.dumps({"profile": profile, "actions": [{"operation": operation, **fields}]}))
        path.chmod(0o600)
        return action("stalwart-admin", str(path), fail=fail)

    domain = "jmap.example.test"
    manage("domain-create", name="not a valid domain", fail=True)
    manage("domain-create", name=domain, password="plaintext", fail=True)
    domain_id = manage("domain-create", name=domain)["id"]
    assert any(d["id"] == domain_id for d in manage("domain-list")["items"])
    manage("domain-disable", id=domain_id, confirm="unrelated.test", fail=True)
    manage("domain-disable", id=domain_id, confirm=domain)
    manage("domain-enable", id=domain_id)
    password = secrets.token_hex(32)
    credential("stalwart-mailbox-" + profile + "-reader", password)
    user_id = manage("user-create", name="reader", domainId=domain_id, credential="reader")["id"]
    listing = manage("user-list")["items"]
    assert all("credentials" not in row for row in listing)
    assert any(row["name"] == "reader" and row["id"] == user_id for row in listing)
    manage("user-quota", id=user_id, quotaMiB=100)
    tmp = manage("user-create", name="temporary", domainId=domain_id, credential="reader")["id"]
    manage("user-rename", id=tmp, name="renamed", confirm="temporary")
    manage("user-delete", id=tmp, confirm="wrong", fail=True)
    manage("user-delete", id=tmp, confirm="renamed")
    unused = manage("domain-create", name="unused.example.test")["id"]
    manage("domain-delete", id=unused, confirm="unused.example.test")
    if "--canvas" in sys.argv:
        import pexpect
        args = ["--run-once", "--load-extension", "stalwartorchestrator", "--status-file",
                str(root / "canvas-status.json"), "--stalwart-edit", profile]
        with pexpect.spawn(str(package / "bin/CelestiaNova"), args, cwd=str(package), env={**env, "TERM": "xterm"},
                           encoding="utf-8", timeout=30, dimensions=(32, 112)) as child:
            child.expect_exact("Enter open")
            down, enter = "\x1b[B", "\r"
            for key in ["a", enter, "domain-create", enter, *([down] * 5), enter, "canvas.example.test", enter, "s"]:
                child.send(key)
            child.expect_exact("Publish the validated changes?")
            child.send("y")
            child.expect_exact('"status":"created"')
            child.expect(pexpect.EOF)
        assert child.exitstatus == 0
        assert any(d["name"] == "canvas.example.test" for d in manage("domain-list")["items"])
        print("CanvasCore created a real private Stalwart test domain.")
    return ('user = "reader@' + domain + ':' + password + '"\n').encode()


def check_jmap_mail(node, hostname, auth, draft_id):
    """Use the isolated member's HTTP backend. Never submit the synthetic draft."""
    base = "https://" + hostname
    attachment = "celestia-jmap-test-attachment"
    subject = "Celestia JMAP private draft"
    text = "Saved on the first member"

    def request(path, *args):
        # Match the Host and protocol forwarded by the private nginx proxy.
        return docker("exec", "-i", node, "curl", "--noproxy", "*", "-fsS", "--max-time", "15",
                      "--config", "-", "-H", "Host: " + hostname, "-H", "X-Forwarded-Proto: https",
                      *args, "http://127.0.0.1:8080" + path, data=auth).stdout

    redirect = request("/.well-known/jmap", "-o", "/dev/null", "-D", "-").lower().splitlines()
    assert redirect[0].split()[1] == b"307" and b"location: /jmap/session" in redirect
    # A new proxy Host alone cannot move clients to a dedicated public origin.
    anonymous = docker("exec", node, "curl", "--noproxy", "*", "-fsS", "--max-time", "15",
                       "-H", "Host: jmap.example.test", "-H", "X-Forwarded-Proto: https",
                       "http://127.0.0.1:8080/jmap/session")
    assert json.loads(anonymous.stdout)["apiUrl"] == base + "/jmap/"
    session = json.loads(request("/jmap/session"))
    mail = "urn:ietf:params:jmap:mail"
    assert mail in session["capabilities"]
    assert "urn:ietf:params:jmap:submission" in session["capabilities"]
    account = session["primaryAccounts"][mail]
    assert session["apiUrl"] == base + "/jmap/"
    assert session["uploadUrl"].startswith(base + "/jmap/upload/")
    assert session["downloadUrl"].startswith(base + "/jmap/download/")
    assert session["eventSourceUrl"].startswith(base + "/jmap/eventsource/")
    assert session["username"] == "reader@jmap.example.test"
    name, error = registry_call(node, auth, "x:Coordinator/get", {"ids": ["singleton"]})
    assert name == "error" and error["type"] == "forbidden", (name, error.get("type"))

    def call(method, **params):
        payload = {"using": ["urn:ietf:params:jmap:core", mail],
                   "methodCalls": [[method, {"accountId": account, **params}, "check"]]}
        response = json.loads(request("/jmap/", "-H", "Content-Type: application/json", "-d", json.dumps(payload)))
        name, result, tag = response["methodResponses"][0]
        assert name == method and tag == "check", (method, result.get("type"))
        return result

    boxes = call("Mailbox/get")["list"]
    drafts = next(box["id"] for box in boxes if box.get("role") == "drafts")
    if draft_id is None:
        upload = session["uploadUrl"].removeprefix(base).replace("{accountId}", account)
        blob = json.loads(request(upload, "-H", "Content-Type: application/octet-stream", "--data-binary", attachment))
        draft = {"mailboxIds": {drafts: True}, "keywords": {"$draft": True}, "subject": subject,
                 "bodyValues": {"txt": {"value": text}}, "textBody": [{"partId": "txt", "type": "text/plain"}],
                 "attachments": [{"blobId": blob["blobId"], "type": "application/octet-stream", "name": "fixture.bin"}]}
        return call("Email/set", create={"draft": draft})["created"]["draft"]["id"]

    result = call("Email/get", ids=[draft_id], fetchTextBodyValues=True,
                  properties=["subject", "mailboxIds", "attachments", "textBody", "bodyValues"])
    message, = result["list"]
    assert message["subject"] == subject and drafts in message["mailboxIds"]
    part_id = message["textBody"][0]["partId"]
    assert message["bodyValues"][part_id]["value"].strip() == text
    file, = message["attachments"]
    assert file["name"] == "fixture.bin"
    download = session["downloadUrl"].removeprefix(base).format(
        accountId=account, blobId=file["blobId"], name="fixture.bin", type="application%2Foctet-stream")
    assert request(download) == attachment.encode()
    return draft_id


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
    draft_id = None
    mailbox_auth = None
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
            node = start_member(manifest["services"]["mail"], profile)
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
            if i == 1:
                mailbox_auth = create_mailbox(profile, login, action, credential, root, env)
            assert mailbox_auth
            draft_id = check_jmap_mail(node, receipt["hostname"], mailbox_auth, draft_id)
        print("Private domain and account creation passed. Mailbox user denied coordinator access.")
        print("JMAP discovery and cross-node draft, body and attachment download passed.")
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
        # A fresh container has no previous mail volume. Read the original message
        # and download the attachment again from the restarted shared store.
        recovered = start_member(manifest["services"]["mail"], profile)
        assert check_jmap_mail(recovered, receipt["hostname"], mailbox_auth, draft_id) == draft_id
        print("JMAP draft and exact attachment content survived a database restart.")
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
