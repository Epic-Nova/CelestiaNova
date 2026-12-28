"""Local mTLS test of release intake → relay → elected node → enrolled worker."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import uuid
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import broker_lab
import fleet_broker as broker
from celestia_release import TestHmacSigner
from fleet_common import submit, call
from fleet_host import Host
from fleet_node import Node, server
from fleet_registry import Registry
import release_server
import role_bundle


class Election(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (self.path != "/v1/kvs/read" or self.headers["Authorization"] != "Bearer " + "x" * 48
                or body["shard_id"] != "staging" or body["key"] not in
                {"test.election", "test.host", "test.package", "test.controller",
                 "test.rabbitmq", "test.reader"}):
            self.send_error(403)
            return
        self.send_response(200)
        self.end_headers()
        value = {"token": "x" * 48}
        if body["key"] == "test.rabbitmq":
            endpoint = urlsplit(Path(os.environ["FLEET_TEST_AMQP"]).read_text().strip())
            value = {"username": endpoint.username, "password": endpoint.password}
        if body["key"] == "test.reader":
            value = {"username": "mirai-reader",
                     "password": Path(os.environ["FLEET_TEST_READER_PASSWORD"]).read_text().strip()}
        self.wfile.write(json.dumps({"value": value}).encode())

    def do_GET(self):
        assert self.path == "/api/v1/celestia-instances/election"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"election": {"primary": "nova1", "term": 2,
                                                 "expires_at": time.time() + 60}}).encode())


@unittest.skipUnless(shutil.which("openssl") or os.getenv("FLEET_TEST_TLS"), "test TLS certificates required")
class MeshTest(unittest.TestCase):
    def serve(self, srv, tls=False):
        if not tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(self.cfg["cert"], self.cfg["key"])
            srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return "https://127.0.0.1:" + str(srv.server_port)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        cert = str(root / "cert.pem")
        key = str(root / "key.pem")
        if os.getenv("FLEET_TEST_TLS"):
            cert = os.environ["FLEET_TEST_TLS"] + "/cert.pem"
            key = os.environ["FLEET_TEST_TLS"] + "/key.pem"
        else:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", key, "-out", cert], check=True, capture_output=True)
        self.fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(cert).read_text())).hexdigest()
        self.token = str(root / "token")
        Path(self.token).write_text("x" * 48)
        self.cfg = {"ca_file": cert, "cert": cert, "key": key, "host": "mirai",
                    "root": str(root / "worker"),
                    "controller_token_file": self.token, "package_token_file": self.token,
                    "host_token_file": self.token, "reader_bearer_file": self.token,
                    "bind": "127.0.0.1", "port": 0, "primaries": {}}
        bind = ("127.0.0.1", 0)
        self.cfg["auth_origin"] = self.serve(ThreadingHTTPServer(bind, Election))
        self.cfg["keyforge"] = {"origin": self.cfg["auth_origin"], "shard": "staging",
                                "workload_token_file": self.token,
                                "keys": {k: "test." + k for k in ("election", "host", "package", "controller")}}
        if os.getenv("FLEET_TEST_BROKER_TLS"):
            broker_lab.loopback(self)
            self.cfg["broker"] = broker_lab.profile()
            self.cfg["subscriptions"] = [dict(role="dns", package="net.dns", channel="stable")]
            self.cfg["keyforge"]["keys"]["rabbitmq"] = "test.rabbitmq"
            network = {"kind": "network", "hosts": ["mirai"], "actions": ["reconcile"]}
            self.cfg["relays"] = [self.serve(server(Node(dict(self.cfg, peers={self.fp: network}))), True)]
        helper = os.getenv("FLEET_TEST_CONTENTFORGE")
        if helper:
            self.cfg["contentforge"] = helper
        else:
            from unittest.mock import patch
            from fleet_download import download
            adapter = patch("fleet_host.acquire", download)
            adapter.start()
            self.addCleanup(adapter.stop)
        policy = {"controller_token_file": self.token,
                  "hosts": {"mirai": {"token_file": self.token, "package_token_file": self.token,
                                       "allowed": ["dns"]}},
                  "roles": {"dns": {"package": "net.dns", "channel": "stable", "feature_seconds": 7200}}}
        (root / "policy").write_text(json.dumps(policy))
        self.signer = TestHmacSigner(os.urandom(32))
        srv = ThreadingHTTPServer(bind, release_server.Handler)
        srv.state = release_server.State(root / "packages", root / "db", "x" * 48, "x" * 48,
                                         self.signer, 32 * 1024 * 1024)
        self.reg = srv.state.fleet = Registry(root / "policy", root / "db")
        self.cfg["registry"] = self.serve(srv)
        self.rt = Mock(root=root / "worker")
        self.rt.stopped.return_value = False
        self.rt.start.side_effect = lambda item: item.update(handle="local")
        self.rt.healthy.return_value = True
        if os.getenv("FLEET_TEST_ROLE"):
            from fleet_runtime import Runtime
            self.cfg["runtime"] = "embedded"
            root.chmod(0o711)
            self.rt = Runtime(self.cfg)
            self.addCleanup(self.cleanup_children)
        host = Host(self.cfg, self.rt, self.signer)
        peer = {"kind": "primary", "instance": "nova1"}
        base = Node(dict(self.cfg, peers={self.fp: {"kind": "manager"}}, manager=True), host)
        address = self.serve(server(base), True)
        manager = Node(dict(self.cfg, containers={"mirai": address},
                            peers={self.fp: {"kind": "base", "host": "mirai"}}))
        worker = self.serve(server(manager), True)
        self.assertTrue(call(self.cfg, worker, "/register", {"host": "mirai", "boot": base.boot},
                             mutual=True)["registered"])
        manager.cfg["peers"][self.fp] = peer
        with self.assertRaises(PermissionError):
            base.handle("/execute", peer, {})
        with self.assertRaises(PermissionError):
            base.handle("/delegate", {"kind": "manager"}, {"boot": "previous"})
        self.peer = {"kind": "client", "hosts": ["mirai"], "actions": ["assign", "reconcile", "status"]}
        node = Node(dict(self.cfg, instance="nova1", workers={"mirai": worker}, peers={self.fp: self.peer}))
        self.cfg["primaries"]["nova1"] = self.serve(server(node), True)
        self.job = {"action": "reconcile", "host": "mirai", "role": "dns"}

    def cleanup_children(self):
        for proc in self.rt.processes.values():
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=20)

    def publish(self, version, invalid=False):
        root = self.root / version
        for folder in ["Extensions", "Binaries", "bin"]:
            (root / folder).mkdir(parents=True, exist_ok=True)
        (root / "bin/CelestiaNova").write_bytes(b"fixture")
        (root / "Extensions/dns.json").write_text(json.dumps({"id": "dns", "file": "libDns.so",
                                                             "autostart": False, "dependencies": []}))
        (root / "Binaries/libDns.so").write_bytes(b"library")
        (root / "profile").write_text('{"extensions":["dns"]}')
        out = root / "out"
        if os.getenv("FLEET_TEST_ROLE"):
            from celestia_release import pack, safe_extract, canonical_json
            source = root / "unpacked"
            shutil.rmtree(source, ignore_errors=True)
            deployment = safe_extract(Path(os.environ["FLEET_TEST_ROLE"]), source)
            deployment.update(packageId="net.dns", version=version)
            (root / "manifest").write_bytes(canonical_json(deployment))
            out.mkdir(exist_ok=True)
            pack(source / "payload", root / "manifest", out / "package.zip", out / "release.json",
                 "stable", "linux-amd64", "1.0.0", 1)
            shutil.rmtree(source)
        else:
            role_bundle.build(root, root / "profile", "net.dns", version, out)
        self.signer.sign(out / "release.json", out / "release.asc")
        if invalid:
            (out / "release.asc").write_text("invalid")
        conn = http.client.HTTPSConnection(self.cfg["registry"].split("//")[1],
                                           context=ssl.create_default_context(cafile=self.cfg["ca_file"]))
        try:
            def encoded(file):
                return base64.b64encode((out / file).read_bytes()).decode()
            conn.request("PUT", "/v1/releases/net.dns/" + version, (out / "package.zip").read_bytes(),
                         {"Authorization": "Bearer " + "x" * 48, "X-Celestia-Nonce": str(uuid.uuid4()),
                          "X-Celestia-Manifest": encoded("release.json"),
                          "X-Celestia-Signature": encoded("release.asc")})
            response = conn.getresponse()
            self.assertEqual(response.status, 422 if invalid else 201, response.read())
        finally:
            conn.close()

    def relay(self, jobs):
        self.peer.update(kind="relay", actions=["reconcile", "retire"])
        if not os.getenv("FLEET_TEST_BROKER_TLS"):
            return submit(self.cfg, jobs, chained=False)["results"]
        config = self.cfg
        conn, ch = broker.connect(config)
        try:
            results = []

            def dispatch(batch):
                response = submit(self.cfg, batch, chained=False)
                results.extend(response["results"])
                return response

            if "broker" in self.cfg and jobs[0]["action"] == "reconcile":
                broker.bind_subscribers(ch, {"subscribers": ["mirai"]})
                ch.queue_purge(broker.PREFIX + "host.mirai")
                for batch in self.reg.broadcasts(int(time.time())):
                    broker.broadcast(ch, batch)
                config = self.reader_config() if os.getenv("FLEET_TEST_READER_PASSWORD") else self.cfg
                reader, channel = broker.connect(config, listener=True)
                try:
                    broker.receive(config, channel, lambda _: {"dns": {"package": "net.dns", "version": "1.0.0"}})
                finally:
                    reader.close()
            else:
                broker.publish(ch, jobs)
            broker.ingress(ch, 3601)
            broker.flush(ch, broker.PREFIX + "immediate", 3601, dispatch)
            return results
        finally:
            conn.close()

    def reader_config(self):
        cfg = dict(self.cfg)
        cfg["broker"] = broker_lab.profile("mirai")
        cfg["keyforge"] = dict(cfg["keyforge"], keys={"rabbitmq": "test.reader"})
        return cfg

    @unittest.skipUnless(os.getenv("FLEET_TEST_READER_PASSWORD"), "restricted broker identity required")
    def test_reader_cannot_consume_updates_or_publish(self):
        from pika.exceptions import ChannelClosedByBroker
        publisher, admin = broker.connect(self.cfg)
        self.addCleanup(publisher.close)
        broker_lab.bind(self, admin, ["mirai", "other"])
        conn, _ = broker.connect(self.reader_config(), listener=True)
        self.addCleanup(conn.close)
        for queue in (broker.INBOX, broker.PREFIX + "host.other"):
            ch = conn.channel()
            with self.assertRaises(ChannelClosedByBroker) as denied:
                ch.basic_get(queue)
            self.assertEqual(denied.exception.reply_code, 403)
        for exchange in ("", broker.RELEASES):
            ch = conn.channel()
            ch.confirm_delivery()
            with self.assertRaises(ChannelClosedByBroker) as denied:
                broker.send(ch, broker.INBOX, {"jobs": [self.job]}, exchange=exchange)
            self.assertEqual(denied.exception.reply_code, 403)

    def test_rollout(self):
        self.publish("1.0.0", invalid=True)
        self.publish("1.0.0")
        with self.assertRaises(RuntimeError):
            call(self.cfg, self.cfg["registry"], "/v1/fleet/artifact/mirai/dns/v1/releases/net.dns/1.0.0",
                 token=self.token)
        self.assertEqual(self.reg.notices(int(time.time())), [])
        self.assertFalse(submit(self.cfg, [self.job])["results"][0]["ok"])
        chain = [dict(self.job, action="assign"), self.job, dict(self.job, action="status")]
        results = submit(self.cfg, chain)["results"]
        self.assertEqual(len(results), 3, results)
        self.assertTrue(results[-1]["value"]["healthy"])
        first = results[1]["value"]["active"]["id"]
        self.assertTrue((self.rt.root / "instances" / first / "bin/CelestiaNova").exists())
        self.publish("1.0.1")
        now = int(time.time())
        jobs = self.reg.notices(now)
        self.reg.confirmed(jobs, now)
        self.assertTrue(self.relay(jobs)[0]["ok"])
        self.assertTrue(self.relay(jobs)[0]["ok"])
        if os.getenv("FLEET_TEST_ROLE"):
            self.assertEqual(len(self.rt.processes), 2)
        else:
            self.assertEqual(self.rt.start.call_count, 2)
        retire = self.reg.notices(now + 10)
        self.assertEqual([j["old"] for j in retire], [first])
        self.assertTrue(self.relay(retire)[0]["ok"])
        if os.getenv("FLEET_TEST_ROLE"):
            self.assertIsNotNone(self.rt.processes[first].poll())
            self.assertEqual(sum(p.poll() is None for p in self.rt.processes.values()), 1)
        else:
            self.rt.stop.assert_called_once()
            self.assertEqual(self.rt.stop.call_args.args[0]["id"], first)
        self.assertEqual(self.reg.notices(now + 11), [])
        with self.assertRaises(RuntimeError):
            call(self.cfg, self.cfg["primaries"]["nova1"], "/batch",
                 {"term": 1, "jobs": jobs, "chained": False}, mutual=True)
