"""Loopback mTLS and local TCP, with a disposable compute adapter."""

import hashlib
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

KIT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(KIT), str(KIT / "workspace")]
from server import Workspace, PrivateServer, Control, IDLE, LEASE
from relay import Relay
from compute import Compute, save, fresh, seed_bytes
from client import Agent


def free(ip="127.0.0.1"):
    with socket.socket() as sock:
        sock.bind((ip, 0))
        return sock.getsockname()[1]


class Lab(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now = 1000000
        self.host = "127.0.0.2"
        self.owner = "127.0.0.1"
        self.token = self.root / "owner-token"
        self.token.write_text("a" * 64)
        self.token.chmod(0o600)
        self.guest = self.root / "guest-token"
        self.guest.write_text("b" * 64)
        self.guest.chmod(0o600)
        image = "test@sha256:" + "1" * 64
        seed = KIT / "workspace/seed.sql"
        self.cfg = dict(
            environment="development",
            deployment="testing",
            subnet="10.244.216.0/24",
            bind=self.host,
            port=0,
            postgres=image,
            redis=image,
            mariadb=dict(image=image, public=free(), backend=free()),
            owner="alice",
            bridge_routes=False,
            state_file=str(self.root / "state.json"),
            db=dict(public=free(), backend=free()),
            clients={
                "one": dict(id="alice", vpn_ip=self.owner, token_file=str(self.token)),
                "two": dict(id="bob", vpn_ip="127.0.0.3", token_file=str(self.guest)),
            },
            seeds=[
                dict(
                    file=str(seed), sha256=hashlib.sha256(seed.read_bytes()).hexdigest()
                )
            ],
            services={
                name: dict(image=image, public=free(), backend=free(), port=8080)
                for name in ["auth-api", "gateway", "sites"]
            },
        )
        self.compute = Mock()
        self.ws = Workspace(self.cfg, self.compute)
        self.ws.clock = lambda: self.now

    def request(self, action, actor="alice", **extra):
        return self.ws.authorize(actor, dict(action=action, **extra))

    def sync(self, *apps):
        return self.request("sync", local=list(apps), projects=["auth-api", "gateway"])

    def test_scoped_overrides_disconnect_and_idle(self):
        self.sync()
        self.ws.tick()
        self.compute.up.assert_not_called()
        self.sync("auth-api", "gateway")
        self.ws.tick()
        self.compute.up.assert_called_once()
        s = self.ws.state
        for service in ("auth-api", "gateway"):
            self.assertEqual(
                self.ws.destination(service, self.owner, True),
                (self.owner, self.ws.ports[service]),
            )
        self.assertEqual(
            self.ws.destination("sites", self.owner, False)[0], "127.0.0.1"
        )
        self.now += LEASE + 1
        self.assertIsNone(self.ws.destination("gateway", self.owner, True))
        self.sync("auth-api")
        self.assertIsNone(self.ws.destination("gateway", self.owner, True))
        self.now += IDLE
        self.sync("auth-api")
        self.ws.tick()
        self.compute.pause.assert_called_once()
        self.sync("auth-api")
        self.ws.tick()
        self.assertEqual(self.request("status")["state"], "paused")
        self.sync()
        self.sync("auth-api")
        self.ws.tick()
        self.assertEqual(self.ws.state["project"], s["project"])
        self.assertEqual(self.request("status")["state"], "running")

    def test_guests_expire_and_reset_revokes_credentials(self):
        self.sync("auth-api")
        self.ws.tick()
        with self.assertRaises(PermissionError):
            self.request("status", "bob")
        self.request("invite", guest="bob", services=["auth-api"], minutes=1)
        self.assertIsNone(self.ws.destination("sites", "127.0.0.3", True))
        with self.assertRaises(PermissionError):
            self.request("database", "bob")
        with self.assertRaises(PermissionError):
            self.request("wake", "bob")
        self.request("invite", guest="bob", services=["db"], minutes=1)
        self.assertEqual(self.request("database", "bob")["username"], "observer")
        self.assertNotIn("auth", self.request("database", "bob"))
        with self.assertRaises(ValueError):
            self.request("invite", guest="bob", services=["mariadb"], minutes=1)
        self.assertNotEqual(
            self.request("database", "bob")["password"],
            self.request("database")["password"],
        )
        self.now += 60
        with self.assertRaises(PermissionError):
            self.request("status", "bob")
        old = self.ws.state.copy()
        self.assertEqual(old["reset_at"], 1000000 + 604800)
        self.now = old["reset_at"]
        self.assertIsNone(self.ws.destination("db", self.owner, True))
        self.ws.tick()
        self.compute.discard.assert_called_once()
        self.assertNotEqual(old["writer"], self.ws.state["writer"])
        self.assertFalse(self.ws.state["guests"])
        self.assertEqual(self.ws.state["state"], "paused")
        self.assertNotIn("password", json.dumps(self.request("status")))

    def test_no_production_or_unapproved_fixtures(self):
        with self.assertRaises(ValueError):
            Workspace(dict(self.cfg, environment="production"), self.compute)
        with self.assertRaises(ValueError):
            self.sync("unlisted")
        with self.assertRaises(ValueError):
            seed_bytes(
                dict(self.cfg, seeds=[dict(self.cfg["seeds"][0], sha256="0" * 64)])
            )
        cloud = Compute(self.cfg)
        state = fresh(self.now)
        state["local"] = ["auth-api", "gateway"]
        compose = cloud.compose(state)
        self.assertEqual(
            set(compose["services"]), {"db", "redis", "sites", "mariadb", "auth-seed"}
        )
        self.assertEqual(
            compose["services"]["sites"]["environment"]["NOVA_GATEWAY_HOST"],
            cloud.gateway,
        )
        self.assertTrue(compose["networks"]["default"]["internal"])
        self.assertIn(
            "infra:install-auth", compose["services"]["auth-seed"]["entrypoint"]
        )
        self.assertEqual(
            compose["services"]["auth-seed"]["environment"]["AUTH_DB_HOST"], "mariadb"
        )
        with self.assertRaises(ValueError):
            Compute({k: v for k, v in self.cfg.items() if k != "mariadb"})
        self.assertTrue(
            all(
                address.startswith("127.0.0.1:")
                for svc in compose["services"].values()
                for address in svc.get("ports", [])
            )
        )
        with self.assertRaises(ValueError):
            cloud.compose(dict(state, project="production"))
        with self.assertRaises(ValueError):
            Compute(dict(self.cfg, redis="redis:latest"))

    def test_seed_before_serving_and_never_let_env_override_databases(self):
        cloud = Compute(self.cfg)
        state = fresh(self.now)
        state["local"] = ["auth-api", "gateway"]
        with patch.object(cloud, "run") as docker:
            cloud.up(state)
            calls = [entry.args[1:] for entry in docker.call_args_list]
            self.assertIn("mariadb", calls[0])
            self.assertIn("auth-seed", calls[2])
            self.assertIn("psql", calls[3])
            self.assertTrue(state["seeded"])
            docker.reset_mock()
            cloud.up(state)
            docker.assert_called_once()
        self.cfg["services"]["auth-api"]["environment"] = {
            "AUTH_DB_URL": "mysql://example.invalid"
        }
        with self.assertRaises(ValueError):
            Compute(self.cfg)

    def test_failed_reset_is_not_success_and_can_recover(self):
        self.sync("gateway")
        self.ws.tick()
        old = self.ws.state["project"]
        self.now += 604800
        self.compute.discard.side_effect = RuntimeError()
        self.ws.tick()
        self.assertEqual(self.ws.state["state"], "failed")
        self.assertEqual(self.ws.state["project"], old)
        self.assertIsNone(self.ws.destination("db", self.owner, True))
        self.now += 60
        self.compute.discard.side_effect = None
        self.ws.tick()
        self.assertNotEqual(self.ws.state["project"], old)

    def test_real_agent_mtls_and_loopback_routing(self):
        key = str(self.root / "key")
        cert = str(self.root / "cert")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-nodes",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:" + self.host,
                "-days",
                "1",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            check=True,
            capture_output=True,
        )
        self.cfg.update(key=key, cert=cert, ca_file=cert)
        fp = hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(Path(cert).read_text())
        ).hexdigest()
        self.cfg["clients"][fp] = self.cfg["clients"].pop("one")
        with PrivateServer(self.cfg, Control) as httpd, socket.socket() as backend:
            httpd.workspace = self.ws
            threading.Thread(
                target=httpd.serve_forever, args=(0.01,), daemon=True
            ).start()
            self.addCleanup(httpd.shutdown)
            backend.bind((self.owner, 0))
            backend.listen()
            p = backend.getsockname()[1]
            profile = self.root / "client.json"
            save(
                profile,
                dict(
                    projects={"auth-api": p},
                    name="desk",
                    vpn_ip=self.owner,
                    server_ip=self.host,
                    vpn_name="demo",
                    origin="https://" + self.host + ":" + str(httpd.server_port),
                    key=key,
                    cert=cert,
                    ca_file=cert,
                    workspace_token_file=str(self.token),
                ),
            )
            agent = Agent(profile)
            self.addCleanup(agent.close)
            with patch("client.vpn", return_value="Connected"):
                self.assertEqual(agent.tick()["state"], "starting")
                self.ws.tick()
                self.assertEqual(agent.tick()["state"], "running")
                agent.update({"action": "database"})
                self.assertEqual(
                    (self.root / "client.db.env").stat().st_mode & 0o777, 0o600
                )
                self.assertEqual(
                    (self.root / "client.auth.env").stat().st_mode & 0o777, 0o600
                )
                self.assertIn(
                    "RESTRICTIONS_DB_DATABASE=Restrictions",
                    (self.root / "client.auth.env").read_text(),
                )
                self.assertNotIn(self.ws.state["writer"], json.dumps(agent.tick()))
                # Drain the agent's three port-detection probes.
                for _ in range(3):
                    backend.accept()[0].close()
                public = self.ws.ports["auth-api"]
                route = Relay(
                    (self.host, public),
                    lambda ip, touch: self.ws.destination("auth-api", ip, touch),
                    self.host,
                )
                self.addCleanup(route.close)
                backend.settimeout(4)
                with socket.create_connection((self.host, public), timeout=4) as guest:
                    guest.sendall(b"hello")
                    with backend.accept()[0] as arrival:
                        arrival.settimeout(3)
                        self.assertEqual(arrival.recv(5), b"hello")
                        arrival.sendall(b"reply")
                        self.assertEqual(guest.recv(5), b"reply")
                agent.cfg["workspace_token_file"] = str(self.guest)
                self.assertEqual(agent.tick()["state"], "unavailable")
                self.assertFalse(agent.relays)
