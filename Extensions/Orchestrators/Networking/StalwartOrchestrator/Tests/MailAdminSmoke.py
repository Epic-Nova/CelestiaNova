"""Private Stalwart 1.4 mailbox aliases and login controls. No host ports.

Preload stalwartlabs/stalwart:v1.4.0, use an installed Linux package and
Docker Compose v2. Pass --canvas for the terminal editor (requires pexpect).
The single-use RocksDB store lives inside the disposable container.
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time


def docker(*args, check=True, data=None):
    return subprocess.run(["docker", *args], input=data, capture_output=True, check=check, timeout=60)


def start(root, profile, image):
    script = """
        if test ! -f /etc/stalwart/config.json; then
            export STALWART_RECOVERY_ADMIN="$(cat /run/login)"
        fi
        exec setpriv --reuid=2000 --regid=2000 --clear-groups /usr/local/bin/stalwart --config /etc/stalwart/config.json
    """
    return docker("run", "-d", "--pull", "never", "--network", "none", "--log-driver", "none",
                  "-v", str(root / "bootstrap") + ":/run/login:ro",
                  "--label", "com.docker.compose.project=celestia-mail-" + profile,
                  "--label", "com.docker.compose.service=mail",
                  "--label", "com.docker.compose.container-number=1",
                  "--label", "com.docker.compose.oneoff=False",
                  "--label", "com.docker.compose.config-hash=test",
                  "--user", "0:0", "--entrypoint", "/bin/sh", "-e", "STALWART_RECOVERY_MODE_BIND=127.0.0.1",
                  "-e", "STALWART_HOSTNAME=mlsrv1.example.test", image, "-ec", script).stdout.decode().strip()


def canvas(package, env, root, profile, operation, uid, name=None):
    import pexpect
    args = ["--run-once", "--load-extension", "stalwartorchestrator", "--status-file",
            str(root / "status.json"), "--stalwart-edit", profile]
    with pexpect.spawn(str(package / "bin/CelestiaNova"), args, cwd=str(package), env={**env, "TERM": "xterm"},
                       encoding="utf-8", timeout=30, dimensions=(32, 112)) as child:
        child.expect_exact("Enter open")
        down, enter = "\x1b[B", "\r"
        keys = ["a", enter, operation, enter, down, enter, "reader", enter, down, down, down, enter, uid, enter]
        if name:
            keys.extend([down, enter, name, enter])
        for key in keys + ["s"]:
            child.send(key)
        child.expect_exact("Publish the validated changes?")
        child.send("y")
        child.expect_exact('"status":"updated"')
        child.expect(pexpect.EOF)
    assert child.exitstatus == 0


def run(package, root):
    profile = "test-" + secrets.token_hex(4)
    image = "stalwartlabs/stalwart:v1.4.0"
    directory = root / "stalwart" / profile
    directory.mkdir(parents=True)
    (directory / "node.json").write_text(json.dumps({"profile": profile}))
    (directory / "compose.json").write_text(json.dumps({"services": {"mail": {"image": image}}}))
    login = "admin:" + secrets.token_hex(24)
    (root / "bootstrap").write_text(login)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KEYFORGE_", "CELESTIA_", "STALWART_"))}
    env.update(CREDENTIALS_DIRECTORY=str(root), CELESTIA_RUNTIME_ROOT=str(root), CELESTIA_LOG_DIRECTORY=str(root / "logs"))
    password = secrets.token_hex(28)

    def jmap(method, args):
        payload = json.dumps({"using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
                              "methodCalls": [[method, args, "test"]]})
        body = ("user = " + json.dumps(login) + "\ndata = " + json.dumps(payload) + "\n").encode()
        response = docker("exec", "-i", node, "curl", "--noproxy", "*", "-fsS", "--config", "-",
                          "-H", "Content-Type: application/json", "http://127.0.0.1:8080/jmap/", data=body)
        return json.loads(response.stdout)["methodResponses"][0][1]

    def manage(operation, fail=False, **fields):
        req = root / "request.json"
        req.write_text(json.dumps({"profile": profile, "actions": [{"operation": operation, **fields}]}))
        r = subprocess.run([package / "bin/CelestiaNova", "--run-once", "--load-extension", "stalwartorchestrator",
                            "--status-file", root / "status.json", "--stalwart-admin", req],
                           cwd=package, env=env, capture_output=True, timeout=30)
        assert all(secret.encode() not in r.stdout + r.stderr for secret in (login.split(":")[1], password))
        rows = [json.loads(line) for line in r.stdout.splitlines() if line.startswith(b"{")]
        assert r.returncode == int(fail), (operation, rows[0].get("error"))
        return rows[0]

    def assert_login(allowed):
        for _ in range(5):
            result = docker("exec", "-i", node, "curl", "--noproxy", "*", "-sS", "--config", "-",
                            "-w", "\n%{http_code}", "http://127.0.0.1:8080/jmap/session",
                            data=('user = "reader@example.test:' + password + '"\n').encode())
            body, status = result.stdout.rsplit(b"\n", 1)
            if allowed and status == b"200" and json.loads(body).get("username") == "reader@example.test":
                return
            if not allowed and status in (b"401", b"403"):
                return
            time.sleep(.5)
        raise AssertionError(("login state", allowed, status))

    node = start(root, profile, image)
    try:
        for _ in range(60):
            if not docker("exec", node, "curl", "--noproxy", "*", "-fs", "http://127.0.0.1:8080/healthz/live",
                          check=False).returncode:
                break
            time.sleep(.25)
        options = {"dataStore": {"@type": "RocksDb", "path": "/tmp/data"}, "requestTlsCertificate": False,
                   "generateDkimKeys": False, "publishMx": False, "tracer": {"@type": "Stdout", "enable": True}}
        admin = jmap("x:Bootstrap/set", {"update": {"singleton": options}})["updated"]["singleton"]
        login = admin["username"] + ":" + admin["secret"]
        (root / ("keyforge_stalwart-management-" + profile)).write_text(login)
        docker("restart", "-t", "1", node)
        for _ in range(50):
            try:
                if jmap("x:Domain/query", {}).get("ids"):
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError("Stalwart registry unavailable")
        domain = manage("domain-list")["items"][0]["id"]
        (root / ("keyforge_stalwart-mailbox-" + profile + "-reader")).write_text(password)
        uid = manage("user-create", domainId=domain, name="reader", credential="reader")["id"]
        user = dict(id=uid, confirm="reader")
        assert_login(True)
        rows = manage("user-list")["items"]
        assert all("credentials" not in row and "permissions" not in row for row in rows)
        admin_id = next(row["id"] for row in rows if row["name"] == "admin")
        manage("user-lock", id=admin_id, confirm="admin", fail=True)
        manage("user-lock", id=uid, confirm="wrong", fail=True)
        manage("alias-create", name="reader", fail=True, **user)
        manage("alias-create", name="other@external.test", fail=True, **user)
        manage("alias-create", name="support", domainId=domain, fail=True, **user)
        manage("alias-create", name="support", **user)
        manage("alias-create", name="support", fail=True, **user)
        if "--canvas" in sys.argv:
            canvas(package, env, root, profile, "alias-create", uid, "contact")
        else:
            manage("alias-create", name="contact", **user)
        manage("alias-disable", name="support", **user)
        assert {it["name"]: it["enable"] for it in manage("alias-list", id=uid)["items"]} == {
            "support": False, "contact": True}
        manage("alias-enable", name="support", **user)
        manage("alias-delete", name="contact", **user)
        assert manage("alias-list", id=uid)["items"] == [{"name": "support", "enable": True}]
        print("Alias validation, create, enable, disable, list and targeted removal passed.", flush=True)
        manage("user-lock", **user)
        assert_login(False)
        assert manage("user-lock", **user)["status"] == "unchanged"
        assert any(it["id"] == uid and it["loginPolicy"] == "locked" for it in manage("user-list")["items"])
        if "--canvas" in sys.argv:
            canvas(package, env, root, profile, "user-unlock", uid)
        else:
            manage("user-unlock", **user)
        assert_login(True)
        assert manage("user-unlock", **user)["status"] == "unchanged"
        print("Protected admin, login lock, unlock and repeat actions passed.", flush=True)
    finally:
        docker("rm", "-fv", node, check=False)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as work:
        run(Path(sys.argv[1]).resolve(), Path(work))
