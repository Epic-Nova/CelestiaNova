"""Loopback-only checks for the optional owner storage boundary. No Docker or kernel changes."""
from contextlib import contextmanager
import copy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import storage_access as storage

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
# Use a syntactically valid public listener only when rendering text. All
# running listeners below are remapped to unprivileged loopback ports.
IP = "93.184.216.34"


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Handler(BaseHTTPRequestHandler):
    def answer(self):
        self.server.requests.append((self.command, self.path, self.headers))
        data = b"fixture"
        self.send_response(403 if "/assets/" + "f"*64 in self.path else 200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("ETag", '"' + hashlib.sha256(data).hexdigest() + '"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_HEAD = answer

    def log_message(self, *args):
        pass


@contextmanager
def process(args, listen, directory):
    with subprocess.Popen(args, cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        try:
            for _ in range(60):
                if child.poll() is not None:
                    raise AssertionError(child.stdout.read().decode())
                try:
                    with socket.create_connection(("127.0.0.1", listen), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                raise AssertionError("Listener did not start")
            yield
        except Exception as error:
            child.terminate()
            output, _ = child.communicate(timeout=6)
            raise AssertionError(output.decode()[-2100:]) from error
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()


class StorageAccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def upstream(self, tls=False):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(self.root / "site.crt", self.root / "site.key")
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(self.root / "site.crt")
            server.socket = context.wrap_socket(server.socket, server_side=True)
        server.requests = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def certificate(self):
        subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                        "-subj", "/CN=" + storage.STORAGE, "-addext", f"subjectAltName=DNS:{storage.STORAGE},DNS:{storage.CDN},DNS:package-service.internal",
                        "-keyout", "site.key", "-out", "site.crt"], cwd=self.root, check=True, capture_output=True)
        return ssl.create_default_context(cafile=self.root / "site.crt")

    @unittest.skipUnless(shutil.which("wg"), "wireguard-tools required")
    def test_prepare_produces_independent_reciprocal_keys_and_no_default_or_cross_tunnel_route(self):
        root = self.root / "vpn"
        storage.prepare(IP, root)
        peer, host = root / "storage.conf", root / "server/wg0.conf"
        fields = lambda file: dict(s.split(" = ") for s in file.read_text().splitlines() if " = " in s)
        for file in (peer, host):
            self.assertEqual(os.stat(file).st_mode & 0o777, 0o600)
        client, server = fields(peer), fields(host)
        self.assertEqual(client["AllowedIPs"], "10.77.242.1/32")
        self.assertEqual(server["AllowedIPs"], "10.77.242.2/32")
        self.assertEqual(client["Endpoint"], IP + ":51822")
        for a, b in ((client, server), (server, client)):
            self.assertTrue(storage.wg("pubkey", a["PrivateKey"].encode()).decode() == b["PublicKey"])
        self.assertNotEqual(client["PublicKey"], server["PublicKey"])
        with self.assertRaises(FileExistsError):
            storage.prepare(IP, root)
        tunnel = (DEPLOY / "storage-vpn/tunnel.sh").read_text()
        validator = tunnel.split("awk '", 1)[1].split("' \"$config\"", 1)[0]
        subprocess.run(["awk", validator, host], check=True)
        with host.open("a") as file:
            file.write("PostUp = false\n")
        self.assertNotEqual(subprocess.run(["awk", validator, host]).returncode, 0)
        self.assertIn('iifname "wg0" ip saddr 10.77.242.2 ip daddr 10.77.242.1 tcp dport { 8075, 8091, 8443 } accept', tunnel)
        self.assertIn("hook forward priority filter; policy drop", tunnel)

    def test_no_wildcard_or_private_listener_or_direct_credential_interpolation(self):
        for address in ("127.0.0.1", "0.0.0.0", "224.1.1.1", "10.2.3.4", IP + "; include /tmp/x;", "::"):
            with self.assertRaises(ValueError):
                storage.ingress(address)

    def test_receipt_requires_every_successful_check_and_contains_no_credentials(self):
        args = SimpleNamespace(asset="a"*64, public_ip=IP, ca="ca", cert="cert", key="secret", receipt=self.root/"receipt")
        def verify(ip, port, host, path, status, **options):
            if port == 8075:
                return b'{"data":{"service":"nova-storage","status":"ready"}}', None
            if port == 8091:
                return b'{"status":"ready"}', None
            if port == 8443:
                return b'{"status":"ok"}', None
            return b"fixture", '"' + hashlib.sha256(b"fixture").hexdigest() + '"'
        with patch.object(ssl, "create_default_context"), patch.object(storage, "probe", side_effect=verify) as probe:
            with patch.object(storage, "probe", side_effect=ssl.SSLError):
                with self.assertRaises(ssl.SSLError):
                    storage.check(args)
                self.assertFalse(args.receipt.exists())
            storage.check(args)
            self.assertEqual(probe.call_args.args[2], "package-service.internal")
            result = json.loads(args.receipt.read_text())
            self.assertEqual(result, dict(version=1, public_ip=IP, checked_at=result["checked_at"]))
            self.assertIsInstance(result["checked_at"], int)
            with self.assertRaises(FileExistsError):
                storage.check(args)

    def test_verifier_probe_reports_only_success_after_matching_private_responses(self):
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=b"172.30.247.4:422")) as command:
            storage.authorities()
            self.assertEqual([call.args[0][-1] for call in command.call_args_list],
                             ["workload/verify", "cdn/verify", "cdn/verify-batch"])
            for call in command.call_args_list:
                self.assertIn("-H @-", call.args[0][5])
            for failure in (b"172.30.247.4:403", b"172.30.247.4:200", b"172.30.241.15:422"):
                command.return_value.stdout = failure
                with self.assertRaises(ValueError):
                    storage.authorities()

    def test_only_storage_rules_change_and_previous_firewall_is_restored_on_a_failed_check(self):
        helper, boot = storage.bootstrap()
        cfg = dict(wan="eth0", address=IP, port=51820, dashboard_vpn=True, novaverse_login=True)
        current = boot["firewall"](cfg, True)
        enabled = boot["firewall"](dict(cfg, storage_vpn=True), True)
        self.assertEqual(current, "".join(line for line in enabled.splitlines(True) if "br-cn-storage" not in line))
        self.assertEqual(enabled.count("udp dport 51822 ct original proto-dst 51822 accept"), 1)
        self.assertNotIn("51822", enabled.split("chain forward")[0])
        self.assertNotIn("tcp dport 443 accept", enabled.split("chain forward")[1].split('iifname "br-*"')[0])
        with self.assertRaises(boot["Refused"]):
            boot["firewall"](dict(cfg, storage_vpn=True, port=51822), True)
        original = json.dumps(dict(config=cfg, phase="locked", firewall="baseline"))
        boot.update(BASE=self.root, session=Mock(), run=Mock(), verified_rules=lambda: "updated",
                    put=lambda path, body, mode: path.write_text(body))
        (self.root/"lock").touch()
        for key, body in (("HELPER", helper), ("RULES", current), ("STATE", original)):
            boot[key] = self.root/key
            boot[key].write_text(body)
        boot["verify_control_plane"] = Mock(side_effect=[None, RuntimeError("verification"), None])
        real = Path.stat
        def owner(path, **kwargs):
            row = list(real(path, **kwargs))
            if path.parent == self.root:
                row[4] = 0
            return os.stat_result(row)
        with patch.object(storage, "bootstrap", return_value=(helper, boot)), patch.object(os, "geteuid", return_value=0), \
                patch.object(Path, "stat", owner):
            with self.assertRaisesRegex(RuntimeError, "verification"):
                storage.firewall(IP, True)
            self.assertEqual(boot["STATE"].read_text(), original)
            self.assertEqual(boot["run"].call_args.kwargs["data"], current)
            boot["verify_control_plane"] = Mock()
            self.assertTrue(storage.firewall(IP, True))
            self.assertEqual(boot["RULES"].read_text(), enabled)
            self.assertFalse(storage.firewall(IP, False))
            self.assertEqual(boot["RULES"].read_text(), current)
            boot["session"].side_effect = boot["Refused"]("Owner session required.")
            with self.assertRaisesRegex(ValueError, "Owner session required"):
                storage.firewall(IP, True)
            self.assertEqual(boot["RULES"].read_text(), current)

    def test_compose_policy_preserves_private_bindings_and_rejects_exposure(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML required for static compose fixtures")

        class Loader(yaml.SafeLoader):
            pass

        for tag in ("!override", "!reset"):
            Loader.add_constructor(tag, lambda parser, node: parser.construct_mapping(node)
                                   if isinstance(node, yaml.nodes.MappingNode) else parser.construct_sequence(node))

        base = yaml.safe_load((DEPLOY / "storage.compose.yaml").read_text())
        model = yaml.load((DEPLOY / "storage-vpn.compose.yaml").read_text(), Loader=Loader)
        for role in ("cdn", "storage-api"):
            model["services"][role] = {**base["services"][role], **model["services"][role]}
            self.assertEqual(base["services"][role]["networks"], ["control"])
            self.assertEqual(model["services"][role]["extra_hosts"], {"auth-api": "172.30.247.4"})
        model["services"]["storage-vpn"]["ports"][0]["host_ip"] = IP
        model["services"]["cdn"]["environment"]["CELESTIA_CDN_INDEX_SHA256"] = "1"*64
        storage.validate(model, IP)
        for role, edits in [("cdn", dict(ports=["8091:8091"])), ("storage-api", dict(networks={"control": {}})),
                            ("storage-vpn", dict(ports=[])), ("storage-vpn", dict(sysctls={"net.ipv4.ip_forward": "1"})),
                            ("storage-access", dict(network_mode="host")), ("storage-uplink", dict(privileged=True))]:
            unsafe = copy.deepcopy(model)
            unsafe["services"][role].update(edits)
            with self.assertRaises(ValueError):
                storage.validate(unsafe, IP)

    @unittest.skipUnless(shutil.which("nginx") and shutil.which("openssl"), "nginx and OpenSSL required")
    def test_real_https_gateway_pins_methods_hosts_anonymous_cdn_and_private_paths(self):
        tls = self.certificate()
        upstream = self.upstream()
        address = "127.0.0.1:" + str(upstream.server_port)
        listen = port()
        block = storage.ingress(IP).replace(IP + ":443", "127.0.0.1:" + str(listen))
        block = block.replace("172.30.247.2:8075", address).replace("172.30.247.3:8091", address)
        for host in (storage.STORAGE, storage.CDN):
            block = block.replace(storage.ROOT + "/tls/" + host, str(self.root / "site"))
        (self.root / "nginx.conf").write_text(f"""
daemon off;
master_process off;
error_log stderr;
pid {self.root}/test.pid;
events {{}}
http {{
access_log off;
client_body_temp_path {self.root}/b;
proxy_temp_path {self.root}/p;
fastcgi_temp_path {self.root}/f;
uwsgi_temp_path {self.root}/u;
scgi_temp_path {self.root}/s;
{block}
}}
""")
        def ask(host, path, method="GET", header=None, token=True):
            with socket.create_connection(("127.0.0.1", listen), timeout=2) as raw:
                with tls.wrap_socket(raw, server_hostname=host) as stream:
                    auth = "Authorization: Bearer fixture\r\n" if token else ""
                    stream.sendall((f"{method} {path} HTTP/1.1\r\nHost: {header or host}\r\nConnection: close\r\n"
                                    f"{auth}Cookie: test=private\r\nX-Infra-Authority: fake\r\n"
                                    "Content-Type: application/json\r\nContent-Length: 0\r\n\r\n").encode())
                    return int(stream.makefile("rb").read().split()[1])
        with process(["nginx", "-p", str(self.root), "-c", str(self.root / "nginx.conf")], listen, self.root):
            api, cdn = storage.STORAGE, storage.CDN
            for path, method in storage.METHODS.items():
                self.assertEqual(ask(api, path, method, token=False), 401)
                self.assertEqual(ask(api, path), 405)
                self.assertEqual(ask(api, path + "?extra=value", method), 404)
                self.assertEqual(ask(api, path, method), 200)
                sent_method, target, headers = upstream.requests[-1]
                self.assertEqual((sent_method, target), (method, path))
                self.assertEqual(headers.get("Authorization"), "Bearer fixture")
                self.assertIsNone(headers.get("X-Infra-Authority"))
                self.assertIsNone(headers.get("Cookie"))
            path = "/v1/cdn/assets/" + "a"*64
            self.assertEqual(ask(cdn, path, "GET"), 200)
            self.assertEqual(ask(cdn, path, "HEAD"), 200)
            self.assertEqual(upstream.requests[-1][1], path + "?environment=production&deployment=release")
            self.assertEqual(upstream.requests[-1][0], "HEAD")
            for key in ("Authorization", "X-Infra-Authority", "Cookie"):
                self.assertIsNone(upstream.requests[-1][2].get(key))
            self.assertEqual(ask(cdn, "/v1/cdn/assets/" + "f"*64), 404)
            count = len(upstream.requests)
            self.assertEqual(ask(cdn, path, "POST"), 405)
            self.assertEqual(ask(api, path, header=cdn), 421)
            for url in (path + "?environment=staging", path.replace("/assets", "//assets"),
                        "/v1/cdn/%61ssets/" + "a"*64, "/v1/cdn/resolve", "/v1/cdn/registry/ready", "/v1/cdn/assets",
                        "/v1/cdn/status", "/v1/cdn/browse", "/storage/v1/catalog/item-definition", "/health", "/healthz"):
                for host in (cdn, api):
                    self.assertEqual(ask(host, url), 404, url)
            self.assertEqual(len(upstream.requests), count)

    @unittest.skipUnless(shutil.which("traefik") and shutil.which("openssl"), "Traefik and OpenSSL required")
    def test_real_private_routes_preserve_package_tls_and_exclude_generic_auth_routes(self):
        context = self.certificate()
        context.load_cert_chain(self.root / "site.crt", self.root / "site.key")
        auth = self.upstream()
        packages = self.upstream(tls=True)
        for template in ("uplink", "management"):
            routes = (DEPLOY / "storage-vpn" / (template + ".yml")).read_text()
            routes = (routes.replace("172.30.241.15:8080", f"127.0.0.1:{auth.server_port}")
                      .replace("172.30.241.16:8443", f"127.0.0.1:{packages.server_port}")
                      .replace("172.30.247.2:8075", f"127.0.0.1:{auth.server_port}")
                      .replace("172.30.247.3:8091", f"127.0.0.1:{auth.server_port}")
                      .replace("172.30.247.4:8443", f"127.0.0.1:{packages.server_port}")
                      .replace("172.30.247.2", "127.0.0.1").replace("172.30.247.3", "127.0.0.2")
                      .replace("172.30.247.5", "127.0.0.1").replace("10.77.242.2", "127.0.0.1"))
            (self.root / "routes.yml").write_text(routes)
            listeners = {k: port() for k in (("verifier", "packages") if template == "uplink" else ("storage", "cdn", "packages"))}
            args = ["traefik", "--global.checknewversion=false", "--global.sendanonymoususage=false",
                    *[f"--entrypoints.{name}.address=127.0.0.1:{listen}" for name, listen in listeners.items()],
                    "--providers.file.filename=" + str(self.root / "routes.yml"), "--providers.file.watch=false"]
            with process(args, listeners["packages"], self.root):
                for attempt in range(50):
                    try:
                        storage.probe("127.0.0.1", listeners["packages"], "package-service.internal", "/healthz", 200, context=context)
                        break
                    except (OSError, ValueError):
                        if attempt == 49:
                            raise
                        time.sleep(.1)
                if template == "uplink":
                    for method, path, status in (("POST", "/api/v1/internal/workload/verify", 200),
                                                 ("GET", "/api/v1/internal/workload/verify", 404),
                                                 ("POST", "/api/v1/internal/cdn/verify", 404),
                                                 ("POST", "/api/v1/authentication/login", 404)):
                        storage.probe("127.0.0.1", listeners["verifier"], "auth-api", path, status, method=method)
                    for endpoint in ("cdn/verify", "cdn/verify-batch", "workload/verify"):
                        peer = storage.http.client.HTTPConnection("127.0.0.1", listeners["verifier"], timeout=3,
                                                                  source_address=("127.0.0.2", 0))
                        try:
                            peer.request("POST", "/api/v1/internal/" + endpoint, body=b"{}",
                                         headers={"X-Infra-Authority": "fixture", "Authorization": "Bearer example"})
                            self.assertEqual(peer.getresponse().status, 200 if endpoint.startswith("cdn/") else 404)
                            if endpoint.startswith("cdn/"):
                                self.assertEqual(auth.requests[-1][2]["X-Infra-Authority"], "fixture")
                                self.assertEqual(auth.requests[-1][2]["Authorization"], "Bearer example")
                        finally:
                            peer.close()
                else:
                    for key in ("storage", "cdn"):
                        storage.probe("127.0.0.1", listeners[key], "private", "/health", 200)
