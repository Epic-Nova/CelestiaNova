"""Integration with an isolated TLS Redis and two independent public ingress processes."""
import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time


def check(root, cfg, port, cert, key, request, eventually, publish):
    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def material(name, text):
        path = root / name
        path.write_text(text)
        path.chmod(0o600)
        return str(path)

    redis_port = free_port()
    password = secrets.token_hex(32)
    acl = material("redis.acl", "user default off\nuser ingress on >" + password +
                   " ~valve:lab:* -@all +evalsha +script|load +time +get +set\n")
    params = dict(namespace="lab", address=f"127.0.0.1:{redis_port}", hostname="localhost",
                  ca_file=cert, cert_file=cert, key_file=key, username="ingress",
                  password_file=material("password", password),
                  identity_key_file=material("id", secrets.token_hex(32)), timeout_ms=1000, max_pending=16)
    settings = material("redis.json", json.dumps(params))
    redis_env = dict(os.environ)
    if os.getenv("NOVA_TEST_REDIS_LIBS"):
        redis_env["LD_LIBRARY_PATH"] = os.environ["NOVA_TEST_REDIS_LIBS"]
    command = [os.environ["NOVA_TEST_REDIS"], "--bind", "127.0.0.1", "--port", "0",
               "--tls-port", str(redis_port), "--tls-auth-clients", "yes", "--tls-protocols", "TLSv1.3",
               "--tls-cert-file", cert, "--tls-key-file", key, "--tls-ca-cert-file", cert, "--aclfile", acl,
               "--dir", str(root), "--save", "", "--appendonly", "no", "--loglevel", "warning"]
    with contextlib.ExitStack() as stack:
        def start():
            server = stack.enter_context(subprocess.Popen(command, env=redis_env))
            stack.callback(server.terminate)
            return server
        server = start()
        endpoints = [port,free_port()]
        publish(90)
        for i, p in enumerate(endpoints):
            config = material(f"node{i}.json", json.dumps(dict(cfg,listen=f"127.0.0.1:{p}")))
            env = dict(os.environ, NOVA_INGRESS_CONFIG=config, NOVA_VALVE_CLUSTER_FILE=settings)
            if not i:
                os.chmod(settings,0o644)
                assert subprocess.run(sys.argv[1:3], env=env, input=b"", timeout=6).returncode == 5
                os.chmod(settings,0o600)
            proxy = stack.enter_context(subprocess.Popen(sys.argv[1:3],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE))
            stack.callback(proxy.stdin.close)
            assert proxy.stdout.readline() == b"started\n"
            eventually(lambda: request(entry=p)[0] == 200)
        # Each local bucket remains below five. Only the shared sixth request fails.
        login = "/api/auth/v1/authentication/login"
        statuses = [request(login,method="POST",entry=endpoints[i%2])[0] for i in range(6)]
        assert statuses == [200]*5 + [429], statuses
        assert request()[0] == 200
        server.terminate()
        server.wait(timeout=5)
        for p in endpoints:
            assert request(entry=p)[0] == 503
            assert request("/gateway/v1/status",entry=p)[0] == 200
            assert request("/gateway/v1/status", "valid",entry=p)[0] == 503
            assert request("/gateway/v1/status?x",entry=p)[0] == 503
            assert request("/gateway/v1/status/",entry=p)[0] == 503
        start()
        time.sleep(0.6)
        for p in endpoints:
            eventually(lambda: request(entry=p)[0] == 200)
    print("PASS two ValveCore ingress nodes share Redis mTLS budgets, fail closed and reconnect")
