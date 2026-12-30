"""Loopback acceptance with the compiled Rust ingress and its unmodified telemetry."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import http.client
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_autoscale import Fixture, POOL, SCOPE
from autoscale import Authority, private_json, tick, write_json


class LiveIngress(Fixture):
    live = True

    def test_scale_and_drain(self):
        root = self.root
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        spare = self.enterContext(socket.socket())
        spare.bind(("127.0.0.1", 0))
        verifier = f"https://127.0.0.1:{spare.getsockname()[1]}"
        group = dict(**SCOPE, name="live", hosts=["localhost"], default=True, shard="core",
                     workload_cluster=POOL["workload_cluster"],
                     snapshot=str(self.registry.path))
        targets = [dict(id=e["id"], host_id=e["host_id"], origin=e["route"]["upstream"], group="live",
                        primary=False, region=e["registry"]["site"]) for e, _ in self.topology.instances]
        (root/"token").write_text("x" * 43)
        regional = dict(local="fra", spill_percent=75, slow_ms=100, telemetry_dir=str(root),
                        verifier_regions={verifier: "fra"}, groups={"live": ["fra", "iad"]})
        config = root/"pool.json"
        write_json(config, dict(listen=f"127.0.0.1:{port}", workers=4, max_connections=48, max_per_target=1,
                                timeout_ms=15000, groups=[group], targets=targets, hosts=["localhost"],
                                verifier=verifier, verifier_token_file=str(root/"token"), regional=regional,
                                certificate=self.cfg["ca_file"], key=str(root/"registry.key"), ca=self.cfg["ca_file"]))
        telemetry = root/"ingress.json"
        self.observe_remote()
        client = ssl.create_default_context(cafile=self.cfg["ca_file"])
        process = self.enterContext(subprocess.Popen(sys.argv[1:3], env=dict(os.environ, NOVA_INGRESS_CONFIG=str(config)),
                                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        self.addCleanup(process.stdin.close)
        self.assertEqual(process.stdout.readline().strip(), b"started")

        def request(path="/"):
            with closing(http.client.HTTPSConnection("localhost", port, context=client, timeout=16)) as conn:
                conn.request("GET", path, headers={"Host": "localhost"})
                reply = conn.getresponse()
                self.assertEqual(reply.status, 200)
                return reply.read().decode()

        def wait_for(check, after=0):
            end = time.monotonic() + 8
            while time.monotonic() < end:
                if telemetry.exists():
                    snap = private_json(telemetry)
                    if snap["observed"] > after and check({r["id"]: r for r in snap["targets"]}):
                        return snap["observed"]
                time.sleep(0.06)
            self.fail(f"Ingress did not converge: {telemetry.read_text() if telemetry.exists() else None}")

        wait_for(lambda rows: all(rows[k]["eligible"] for k in ("a", "b", "c", "remote")))
        self.assertIn(request(), {"a", "b", "c"})
        with ThreadPoolExecutor(4) as executor, ExitStack() as unblock:
            for node in self.gateways.values():
                node.entered.clear()
                unblock.callback(node.release.set)
            held = [executor.submit(request, "/hold") for _ in range(4)]
            for k in ("a", "b", "c", "remote"):
                self.assertTrue(self.gateways[k].entered.wait(4))
            # The restricted endpoint changes the real registry while C is serving.
            Authority(self.cfg).call(self.change("standby"))
            wait_for(lambda rows: not rows["c"]["eligible"] and rows["c"]["active"] == 1)
            for k in ("a", "b", "remote"):
                self.gateways[k].release.set()
            self.assertTrue(all(request() != "c" for _ in range(3)))
            self.gateway.release.set()
            self.assertEqual({f.result() for f in held}, {"a", "b", "c", "remote"})

        # A remote hotspot must never wake a local slot.
        self.refresh()
        self.gateways["remote"].pressure = 95
        wait_for(lambda rows: rows["remote"]["pressure_percent"] == 95
                 and not any(rows[k]["forecast_active"] for k in ("a", "b", "c")))
        self.assertEqual(tick(self.cfg)["result"], "hold")
        # A healthy HTTP route alone cannot wake a reserve lacking database access.
        self.gateways["a"].writable = self.gateway.writable = "0"
        wait_for(lambda rows: rows["a"]["eligible"] and not rows["a"]["workload_eligible"]
                 and not rows["c"]["workload_ready"])
        self.assertEqual(tick(self.cfg)["result"], "no-healthy-reserve")
        self.gateways["a"].writable = self.gateway.writable = "1"
        wait_for(lambda rows: rows["a"]["workload_eligible"] and rows["c"]["workload_ready"])
        self.assertEqual(tick(self.cfg)["result"], "hold")
        for k in ("a", "b"):
            self.gateways[k].pressure = 95
        self.refresh()
        high = lambda rows: all(rows[k]["pressure_percent"] == 95 for k in ("a", "b"))
        observed = wait_for(high)
        self.assertEqual(tick(self.cfg)["result"], "sampling")
        wait_for(high, observed)
        self.assertEqual(tick(self.cfg)["result"], "resume")
        wait_for(lambda rows: rows["c"]["eligible"])
        # A resumed node ramps its weight from 10%. Occupy the siblings
        # rather than making an assumption about the first weighted pick.
        with ThreadPoolExecutor(4) as executor, ExitStack() as unblock:
            for node in self.gateways.values():
                node.entered.clear()
                node.release.clear()
                unblock.callback(node.release.set)
            held = [executor.submit(request, "/hold") for _ in range(4)]
            self.assertTrue(self.gateway.entered.wait(5))
            for node in self.gateways.values():
                node.release.set()
            self.assertIn("c", {f.result() for f in held})


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main(argv=[sys.argv[0]])
