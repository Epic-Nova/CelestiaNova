"""TLS black-box tests for the shipped Linux plugin, with isolated gateway/authority fixtures."""
import concurrent.futures
import contextlib
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def eventually(test):
    end = time.monotonic() + 6
    while not test():
        if time.monotonic() > end:
            raise AssertionError("no convergence")
        time.sleep(0.06)


slow = threading.Event()
resume = threading.Event()


class Backend(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_GET(self):
        node = self.server.node
        code, result, headers = 200, node, {}
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if node in ("verifier", "standby"):
            assert self.command == "POST" and self.path == "/api/v1/internal/deployment/context"
            assert raw == b"{}" and self.headers["X-Infra-Authority"] == "z"*43
            token = self.headers["Authorization"]
            self.server.checked.append(token)
            if token == "Bearer slow" and node == "verifier":
                time.sleep(0.7)
                self.close_connection = True
                return
            code = {"Bearer bad": 401, "Bearer denied": 403, "Bearer down": 503,
                    "Bearer limited": 429}.get(token, 200)
            result = dict(allowed=True, environment="development", deployment="testing",
                          shard="other" if token == "Bearer wrong" else "core")
            if token == "Bearer malformed":
                result = {"allowed": True}
        elif self.path == "/gateway/v1/status":
            dev = node == "dev"
            headers = {"X-Nova-Shard": self.server.shard, "X-Nova-Gateway-Role": self.server.role,
                       "X-Nova-Environment": "development" if dev else "production",
                       "X-Nova-Deployment": "testing" if dev else "release"}
            if self.server.cluster is not None:
                headers["X-Nova-Workload-Cluster"] = self.server.cluster
            result = dict(status="ready", schema_version=1)
        else:
            assert self.headers["Host"] == "localhost"
            if self.server.shared and self.path in ("/gateway/v1/query", "/gateway/v1/command"):
                assert self.headers.get_all("X-Nova-Workload-Cluster") == ["live-eu"]
                del self.headers["X-Nova-Workload-Cluster"]
                if self.headers.get("Authorization") == "Bearer break_once":
                    attempts.append((node, self.path))
                    if len(attempts) == 1:
                        self.close_connection = True
                        return
                if self.server.store_failed:
                    code = 503
            assert not any(key.lower().startswith(("x-infra-", "x-nova-", "x-forwarded-")) for key in self.headers)
            if self.path == "/measure":
                time.sleep({"primary": 0.120, "replica": 0.003}[node])
            if self.path == "/slow":
                slow.set()
                resume.wait(3)
            if self.path == "/api/auth/v1/authentication/deployment-token":
                assert self.headers["Authorization"] == "Bearer denied"
        body = json.dumps(result).encode()
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        if self.path == "/gateway/v1/status":
            if self.server.duplicate:
                self.send_header("X-Nova-Workload-Cluster", "live-eu")
            if self.server.shared:
                for value in self.server.workload_ready:
                    self.send_header("X-Nova-Workload-Ready", value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET


attempts = []

def run(root, resources):
    cert, key = str(root/"tls.crt"), str(root/"tls.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,DNS:gateway.example.test",
                    "-addext", "basicConstraints=critical,CA:false", "-keyout", key, "-out", cert], check=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=cert)
    servers = {}
    origins = {}
    for name in ("primary", "replica", "dev", "verifier", "standby"):
        server = resources.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Backend))
        server.node, server.shard = name, "core"
        server.role = "replica" if name == "replica" else "primary"
        server.shared = server.duplicate = False
        server.cluster = None
        server.workload_ready = ["1"]
        server.store_failed = False
        server.checked = []
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        resources.callback(server.shutdown)
        servers[name] = server
        origins[name] = "https://localhost:" + str(server.server_port)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hosts = ["localhost"]
    token = root/"authority"
    token.write_text("z"*43)
    groups = [dict(name=g, environment=e, deployment=d, shard="core", snapshot=str(root/g),
                   hosts=hosts, default=g == "live") for g, e, d in
              [("live", "production", "release"), ("lab", "development", "testing")]]
    targets = [dict(group="lab" if n == "dev" else "live", host_id=n, id=n, origin=o,
                    primary=n != "replica") for n, o in origins.items() if n not in ("verifier", "standby")]

    def publish(rev, drain=(), due=(), valid=14):
        now = int(time.time())
        for g in groups:
            rows = [dict(service="novagatewayservice", id=n["id"], host_id=n["host_id"], state="ready",
                         health="healthy", observed=now, activated=now-60, weight=100, replacement="next" if n["id"] in drain else None,
                         due=now-1 if n["id"] in due else 0) for n in targets if n["group"] == g["name"]]
            write(Path(g["snapshot"]), dict(schema_version=1, term=1, revision=rev, primary="p1",
                  valid_until=now+valid, environment=g["environment"], deployment=g["deployment"], instances=rows))

    cfg = dict(listen=f"127.0.0.1:{port}", hosts=hosts, workers=3, max_connections=64, max_per_target=1,
               timeout_ms=4000, ca=cert, certificate=cert, key=key, verifier=origins["verifier"],
               verifier_token_file=str(token), groups=groups, targets=targets)
    config = root/"config.json"
    os.environ["NOVA_INGRESS_CONFIG"] = str(config)
    write(config, cfg)
    config.chmod(0o644)
    assert subprocess.run(sys.argv[1:3], input=b"", timeout=5).returncode == 5
    config.chmod(0o600)
    publish(1)
    proc = resources.enter_context(subprocess.Popen(sys.argv[1:3], stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    assert proc.stdout.readline() == b"started\n"

    def request(path="/", bearer=None, method="GET", host="localhost", entry=port):
        conn = http.client.HTTPSConnection("localhost", entry, context=client, timeout=5)
        with contextlib.closing(conn):
            headers = {"Host": host, "X-Infra-Authority": "drop", "X-Nova-Shard": "drop", "X-Forwarded-Host": "drop"}
            headers["X-Nova-Workload-Cluster"] = "drop"
            if bearer:
                headers["Authorization"] = "Bearer " + bearer
            conn.request(method, path, headers=headers)
            assert conn.sock.version() == "TLSv1.3"
            reply = conn.getresponse()
            body = reply.read()
            return reply.status, json.loads(body) if body else None

    def command():
        return request("/gateway/v1/command", "workload", "POST")
    try:
        eventually(lambda: command() == (200, "primary"))
        eventually(lambda: request(bearer="valid") == (200, "dev"))
        assert request(host="other.test")[0] == 421
        assert request("/api/v1/internal/deployment/context")[0] == 400
        assert request("/providers/v1/verify")[0] == 400
        assert request("/api/auth/v1/internal/deployment/context")[0] == 400
        assert request("/gateway/v1/command", method="POST")[0] == 401
        for bad_token, status in [("bad", 401), ("denied", 403), ("wrong", 403), ("down", 503)]:
            assert request(bearer=bad_token)[0] == status
        assert request("/api/auth/v1/authentication/deployment-token", "denied", "POST")[0] == 200
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            delayed = pool.submit(request, "/slow")
            assert slow.wait(1)
            start = time.monotonic()
            fast = request()
            assert time.monotonic() - start < 1 and not delayed.done()
            resume.set()
            assert {fast, delayed.result()} == {(200, "primary"), (200, "replica")}
        publish(2, drain=["primary"])
        eventually(lambda: command()[0] == 503)
        assert request() == (200, "replica")
        publish(1)
        eventually(lambda: request()[0] == 503)
        publish(3, due=["replica"])
        eventually(lambda: command() == (200, "primary"))
        servers["primary"].shard = "wrong"
        eventually(lambda: request()[0] == 503)
        servers["primary"].shard = "core"
        eventually(lambda: command() == (200, "primary"))
        publish(4)
        snapshot = json.loads((root/"live").read_text())
        primary, replica = snapshot["instances"]
        primary.update(boot_id="new", health="unknown")
        replica.update(boot_id="old", replacement="new", due=int(time.time())+60)
        write(root/"live", snapshot)
        eventually(lambda: request() == (200, "replica") and command()[0] == 503)
        primary.update(health="healthy")
        snapshot["revision"] += 1
        write(root/"live", snapshot)
        eventually(lambda: command() == (200, "primary"))
        publish(6, valid=0)
        eventually(lambda: request()[0] == 503)
        if os.getenv("NOVA_INGRESS_BENCH") == "1":
            def measure(_):
                start = time.monotonic()
                code, node = request("/measure")
                return code, node, (time.monotonic() - start) * 1000

            def report(name, rows):
                times = sorted(ms for status, _, ms in rows if status == 200)
                assert times and all(status in (200, 503) for status, _, _ in rows)
                print(name, dict(success=len(times), unavailable=len(rows)-len(times),
                                 replica=sum(node == "replica" for _, node, _ in rows),
                                 p50_ms=round(times[(len(times)-1)//2], 2),
                                 p95_ms=round(times[(len(times)*95-1)//100], 2)))

            for revision, label, draining, count in [(7, "primary", ["replica"], 20),
                                                      (8, "balanced", [], 64)]:
                publish(revision, drain=draining)
                eventually(lambda: command() == (200, "primary"))
                for i in range(5):
                    assert measure(i)[0] == 200
                measurements = list(map(measure, range(count)))
                assert all(row[0] == 200 for row in measurements)
                report(label, measurements)
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                report("burst", list(pool.map(measure, range(32))))
    finally:
        resume.set()
        proc.stdin.close()
        assert proc.wait(timeout=6) == 0
    # Check that authorization failover is restricted to transient failures.
    for bad in (origins["verifier"], origins["primary"], "http://localhost:8090",
                origins["primary"].replace("localhost", "LOCALHOST"),
                "https://auth.test:65536", "https://auth.test:bad", "https://auth.test:"):
        write(config, dict(cfg, verifier_replicas=[bad]))
        assert subprocess.run(sys.argv[1:3], input=b"", timeout=5).returncode == 5, bad
    for first, alias in (("https://AUTH.test", "https://auth.test:443"),
                         ("https://[::1]", "https://[0:0:0:0:0:0:0:1]:443")):
        write(config, dict(cfg, verifier=first, verifier_replicas=[alias]))
        assert subprocess.run(sys.argv[1:3], input=b"", timeout=5).returncode == 5, alias
    write(config, dict(cfg, verifier_replicas=[origins["standby"]], verifier_timeout_ms=cfg["timeout_ms"]//3 + 1))
    assert subprocess.run(sys.argv[1:3], input=b"", timeout=5).returncode == 5
    publish(9)
    write(config, dict(cfg, verifier_replicas=[origins["standby"]], verifier_timeout_ms=250))
    proxy = resources.enter_context(subprocess.Popen(sys.argv[1:3], stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    try:
        assert proxy.stdout.readline() == b"started\n"
        eventually(lambda: request()[0] == 200)
        for node in servers.values():
            node.checked.clear()
        assert request(bearer="slow") == (200, "dev")
        assert servers["verifier"].checked == servers["standby"].checked == ["Bearer slow"]
        assert request(bearer="valid") == (200, "dev")
        assert servers["verifier"].checked == ["Bearer slow"]
        time.sleep(1.05)
        for token_name, expected in (("bad", 401), ("denied", 403), ("limited", 429),
                                     ("malformed", 503), ("wrong", 403), ("down", 503)):
            assert request(bearer=token_name)[0] == expected
            checked = sum(node.checked.count("Bearer " + token_name) for node in servers.values())
            assert checked == (2 if token_name == "down" else 1), token_name
        assert request(bearer="valid")[0] == 503  # both authorities cooling down
        assert request()[0] == 200  # public routes independent
        eventually(lambda: request(bearer="valid") == (200, "dev"))
        print("PASS verifier time budget, failover, cooldown and final denials")
        # Shutdown must complete an admitted request, without waiting for
        # handshakes or accepting a new connection during the drain.
        slow.clear()
        resume.clear()
        with socket.create_connection(("127.0.0.1", port), timeout=1), concurrent.futures.ThreadPoolExecutor(1) as pool:
            delayed = pool.submit(request, "/slow")
            try:
                assert slow.wait(1)
                proxy.stdin.close()
                def stopped_listening():
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                            return False
                    except ConnectionResetError:
                        return False  # shutdown raced the connect, confirm refusal on the next poll
                    except ConnectionRefusedError:
                        return True
                eventually(stopped_listening)
                assert proxy.poll() is None and not delayed.done()
            finally:
                resume.set()
            assert delayed.result(timeout=2)[0] == 200
            assert proxy.wait(timeout=2) == 0
        print("PASS graceful shutdown with in-flight request and pending TLS handshake")
    finally:
        proxy.stdin.close()
        assert proxy.wait(timeout=6) == 0
    # Two independent ingress processes share the authorized policy, not
    # their permit counters. No live coordinator is needed to serve traffic.
    policy = root/"policy.json"
    rules = dict(schema_version=1, cluster="eu1", term=1, revision=1,
                 min_inflight=1, max_inflight=1, target_ms=250)
    write(policy, rules)
    publish(10)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port2 = sock.getsockname()[1]
    with contextlib.ExitStack() as peers:
        for index, endpoint in enumerate((port, port2)):
            settings = root/f"entry{index}.json"
            write(settings, dict(cfg, listen=f"127.0.0.1:{endpoint}"))
            env = dict(os.environ, NOVA_INGRESS_CONFIG=str(settings),
                       NOVA_GATEWAY_POLICY_FILE=str(policy), NOVA_GATEWAY_CLUSTER="eu1")
            proxy = peers.enter_context(subprocess.Popen(
                sys.argv[1:3], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            peers.callback(proxy.stdin.close)
            assert proxy.stdout.readline() == b"started\n"
            eventually(lambda: request(entry=endpoint)[0] == 200)
        slow.clear()
        resume.clear()
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            delayed = pool.submit(request, "/slow")
            try:
                assert slow.wait(1)
                assert request()[0] == 503
                assert request(entry=port2, bearer="valid") == (200, "dev")
                write(policy, dict(rules, revision=2, min_inflight=2, max_inflight=2))
                eventually(lambda: request()[0] == 200)
                assert not delayed.done()
            finally:
                resume.set()
            assert delayed.result(timeout=2)[0] == 200
        print("PASS independent TLS entries, local shedding and live policy activation")
    # Shared workload mode is explicit and exclusive within a group.
    shared = dict(groups[0], workload_cluster="live-eu")
    peers = [dict(t, primary=False) for t in targets[:2]]
    for invalid_groups, invalid_targets in [
        ([dict(shared, workload_cluster=bad)], peers)
        for bad in (None, "", "-live", "Live", "live_1", "a" * 64, "live ")
    ] + [
        ([shared], targets[:2]),  # mixed ownership
        ([shared], []),           # empty group
        ([groups[0]], peers),     # file store without an owner
        ([groups[0]], [dict(t, primary=True) for t in peers]),
        ([shared, dict(groups[1], workload_cluster="live-eu")],
         peers + [dict(targets[2], primary=False)]),
    ]:
        write(config, dict(cfg, groups=invalid_groups, targets=invalid_targets))
        assert subprocess.run(sys.argv[1:3], input=b"", timeout=5).returncode == 5, invalid_groups

    for name in ("primary", "replica"):
        servers[name].role = "shared"
        servers[name].shared = True
        servers[name].cluster = "live-eu"
    write(config, dict(cfg, groups=[shared], targets=peers))
    publish(20, drain=["replica"])
    proxy = resources.enter_context(subprocess.Popen(sys.argv[1:3], stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    try:
        assert proxy.stdout.readline() == b"started\n"
        eventually(lambda: command() == (200, "primary"))
        assert request("/gateway/v1/query", method="POST")[0] == 401
        assert request() == (200, "primary")  # no internal header on public calls
        publish(21, drain=["primary"])
        eventually(lambda: command() == (200, "replica"))
        assert request("/gateway/v1/query", "workload", "POST") == (200, "replica")
        # No eligible owner. Exercise the absence, ambiguity and mismatch
        # of each required identity without changing revision or host.
        for field, bad, good in (("cluster", None, "live-eu"), ("cluster", "other", "live-eu"),
                               ("duplicate", True, False), ("role", "replica", "shared")):
            setattr(servers["replica"], field, bad)
            eventually(lambda: command()[0] == 503)
            setattr(servers["replica"], field, good)
            eventually(lambda: command() == (200, "replica"))
        # No usable database does not take unrelated requests offline, whether
        # detected by a probe or by a 503 from an already admitted call.
        publish(22, drain=["primary"])
        replica = servers["replica"]
        for values in (["0"], [], ["1", "1"], ["yes"]):
            replica.workload_ready = values
            eventually(lambda: command()[0] == 503)
            assert request("/gateway/v1/query", "workload", "POST")[0] == 503
            assert request() == (200, "replica")
            replica.workload_ready = ["1"]
            eventually(lambda: command() == (200, "replica"))
        replica.store_failed = True
        assert command() == (503, "replica")
        assert request() == (200, "replica")
        replica.store_failed = False
        eventually(lambda: command() == (200, "replica"))
        # New version finished the ordinary ramp, then lost DB connectivity.
        # Keep the older member available only until its actual retirement.
        publish(23)
        snapshot = json.loads((root/"live").read_text())
        old, new = snapshot["instances"]
        old.update(replacement="successor", due=int(time.time())+5)
        new.update(boot_id="successor", activated=int(time.time())-31)
        snapshot["revision"] += 1
        write(root/"live", snapshot)
        replica.workload_ready = ["0"]
        eventually(lambda: command() == (200, "primary"))
        assert request() == (200, "replica")
        replica.workload_ready = ["1"]
        eventually(lambda: command() == (200, "replica"))
        replica.workload_ready = ["0"]
        eventually(lambda: command() == (200, "primary"))
        old["due"] = int(time.time())-1
        snapshot["revision"] += 1
        write(root/"live", snapshot)
        eventually(lambda: command()[0] == 503)
        assert request() == (200, "replica")
        replica.workload_ready = ["1"]
        eventually(lambda: command() == (200, "replica"))
        publish(26)
        time.sleep(0.35)
        assert request("/gateway/v1/query", "break_once", "POST")[0] == 200
        assert len(attempts) == 2 and attempts[0][0] != attempts[1][0]
        attempts.clear()
        assert request("/gateway/v1/command", "break_once", "POST")[0] == 502
        assert len(attempts) == 1, "an ambiguous write must never be replayed"
        publish(27, drain=["primary"], due=["replica"])
        eventually(lambda: command()[0] == 503)
        print("PASS shared workload handover, cluster isolation, health identity and deadlines")
    finally:
        proxy.stdin.close()
        assert proxy.wait(timeout=6) == 0

    if len(sys.argv) > 3:
        # Keep the real HTTP parser, TLS handshake, workload exclusions and probes
        # on both sides. No external API or DNS names are needed for this test.
        hosts[0] = "gateway.example.test"
        for target in targets[:2]:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                private_port = sock.getsockname()[1]
            target["origin"] = f"https://localhost:{private_port}"
            env = dict(os.environ, GATEWAY_TLS_CERT_FILE=cert, GATEWAY_TLS_KEY_FILE=key,
                       GATEWAY_DEFAULT_HOST=hosts[0], GATEWAY_PORT=str(private_port),
                       GATEWAY_CATALOG_ENVIRONMENT="production", GATEWAY_CATALOG_DEPLOYMENT="release",
                       GATEWAY_SHARD="core", GATEWAY_ROLE=target["id"],
                       GATEWAY_STATE_DIRECTORY=str(root/"db"), INFRA_AUTHORITY_TOKEN_FILE=str(token),
                       GATEWAY_AUTHORITY_URL="https://127.0.0.1:1")
            native = resources.enter_context(subprocess.Popen([sys.argv[3]], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            assert native.stdout.readline().strip() == b"ready"
            resources.callback(native.stdin.close)
        cfg.update(targets=targets[:2], groups=groups[:1])
        write(config, cfg)
        publish(5)
        edge = resources.enter_context(subprocess.Popen(sys.argv[1:3], stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        resources.callback(edge.stdin.close)
        assert edge.stdout.readline().strip() == b"started"
        def ready():
            conn = http.client.HTTPSConnection(hosts[0], port, context=client, timeout=5)
            conn._create_connection = lambda *args: socket.create_connection(("127.0.0.1", port), timeout=5)
            with contextlib.closing(conn):
                conn.request("GET", "/gateway/v1/status", headers={"Host": hosts[0]})
                response = conn.getresponse()
                assert not response.getheader("X-Nova-Shard")
                return response.status == 200 and json.load(response)["status"] == "ready"
        eventually(ready)
        publish(6, drain=["primary"])
        time.sleep(0.35)
        eventually(ready)
        publish(7, drain=["primary", "replica"])
        eventually(lambda: not ready())
        print("PASS TLS with native primary and replica, full drain")
    print("PASS Rust ingress TLS, exchange, routing, overload, drain, rollback, shard gate and expiry")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as work, contextlib.ExitStack() as stack:
        run(Path(work), stack)
