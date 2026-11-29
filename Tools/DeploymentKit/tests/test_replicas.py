import contextlib
import datetime as dt
import io
import json
import pathlib
import sys
import tarfile
import tempfile
import threading
import unittest
try:
    import fcntl
except ImportError as error:
    raise unittest.SkipTest("The replica host uses Linux file locking") from error
from unittest.mock import Mock, patch


sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import replica_runtime as runtime
import replica_primary as primary


class ReplicaLifecycle(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = pathlib.Path(temporary.name)
        self.replica = runtime.Replica.__new__(runtime.Replica)
        self.replica.index = 1
        self.replica.state_file = root / "replica.json"
        self.replica.action_lock = root / "actions.lock"
        self.replica.gate_lock = root / "gate.lock"
        self.replica.authority = runtime.tls_origin("https://auth.mesh.example")
        self.replica.worker = "mesh-worker"
        self.replica.service = "auth-api"
        self.replica.ca = None
        self.replica.config = {"environment": "development", "deployment": "testing", "worker_bearer_file": root / "bearer"}
        self.replica.config["worker_bearer_file"].write_text("a" * 30)
        self.image = "sha256:" + "6" * 64
        self.pin = {"key": "auth-1.2.3", "package": "net.epicnova.auth-api", "version": "1.2.3", "sha256": "a" * 64}
        self.assignments = [self.pin]
        self.sender = "mesh-a"
        self.term = 1
        self.replica.stage = Mock(return_value=self.image)
        self.replica.compose = Mock()
        self.replica.stop = Mock()
        self.replica.admitted = Mock(return_value=True)

        @contextlib.contextmanager
        def authority(*args):
            yield io.BytesIO(json.dumps({
                "election": {"primary": self.sender, "term": self.term, "expires_at": 1001},
                "scaling": {"enabled": True, "min_replicas": 1, "max_replicas": 2},
                "assignments": self.assignments,
            }).encode())

        self.addCleanup(patch.stopall)
        patch.object(runtime, "request", authority).start()
        patch.object(runtime.time, "time", return_value=1000).start()

    def test_start_cannot_be_admitted_before_healthcheck(self):
        self.replica.admitted.return_value = False
        with self.assertRaisesRegex(runtime.Unavailable, "healthcheck"):
            self.replica.reconcile("mesh-a", 1)
        self.assertEqual(self.replica.state()["phase"], "starting")
        self.replica.stage.assert_called_once_with(self.pin)
        self.replica.admitted.return_value = True
        self.assertEqual(self.replica.reconcile("mesh-a", 1), "ready")
        self.replica.stage.assert_called_once()
        self.assertEqual(self.replica.state()["image"], self.image)

    def test_current_primary_drains_and_stops_after_only_a_finite_expiry(self):
        self.assertEqual(self.replica.reconcile("mesh-a", 1), "ready")
        self.assignments = [{**self.pin, "retireAt": None}]
        self.assertEqual(self.replica.reconcile("mesh-a", 1), "ready")
        self.assignments = [{**self.pin, "retireAt": dt.datetime.fromtimestamp(1002, dt.timezone.utc).isoformat()}]
        self.assertEqual(self.replica.reconcile("mesh-a", 1), "ready")
        self.assignments = [{**self.pin, "retireAt": dt.datetime.fromtimestamp(999, dt.timezone.utc).isoformat()}]
        self.sender = "mesh-b"
        self.term = 2
        with self.assertRaisesRegex(runtime.Unavailable, "current Mesh Primary"):
            self.replica.reconcile("mesh-a", 1)
        with self.assertRaisesRegex(runtime.Unavailable, "current Mesh Primary"):
            self.replica.reconcile("mesh-b", 1)

        errors = []
        entered = threading.Event()
        finish = threading.Event()
        def invoke():
            try:
                self.replica.reconcile("mesh-b", 2)
            except Exception as error:
                errors.append(error)

        store = runtime.write_state
        def observe(path, state):
            store(path, state)
            if state["phase"] == "draining":
                entered.set()

        with patch.object(runtime, "write_state", observe):
            with runtime.lock(self.replica.gate_lock, fcntl.LOCK_SH):
                thread = threading.Thread(target=lambda: (invoke(), finish.set()))
                thread.start()
                self.assertTrue(entered.wait(timeout=2))
                self.assertEqual(self.replica.state()["phase"], "draining")
                self.assertFalse(finish.is_set())
                self.replica.stop.assert_not_called()
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.replica.stop.assert_called_once_with(self.image)
        self.assertEqual(self.replica.state()["phase"], "stopped")

    def test_relink_cancels_stop_after_waiting_for_a_request(self):
        self.replica.reconcile("mesh-a", 1)
        self.assignments = [{**self.pin, "retireAt": dt.datetime.fromtimestamp(999, dt.timezone.utc).isoformat()}]
        acquire = runtime.lock

        @contextlib.contextmanager
        def relink(path, *args, **options):
            with acquire(path, *args, **options):
                if path == self.replica.gate_lock:
                    self.assignments = [self.pin]
                yield

        with patch.object(runtime, "lock", relink):
            self.assertEqual(self.replica.reconcile("mesh-a", 1), "retirement-cancelled")
        self.assertEqual(self.replica.state()["phase"], "ready")
        self.replica.compose.assert_called_once()


class PrimaryDispatch(unittest.TestCase):
    def test_a_change_of_primary_fences_the_next_worker_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            file = pathlib.Path(directory) / "fixture"
            file.write_text("b" * 38)
            configuration = {
                "instance": "mesh-a", "vpn_network": "10.71.0.0/24", "source_address": "10.71.0.1",
                "auth_origin": "https://auth.mesh.example", "ca_file": file, "known_hosts": file, "reader_bearer_file": file,
                "workers": [{"slot": "auth-a", "address": "10.71.0.2"},
                            {"slot": "auth-b", "address": "10.71.0.3"}],
            }
            leases = iter([{"primary": "mesh-a", "term": 7, "expires_at": 1001},
                           {"primary": "mesh-b", "term": 8, "expires_at": 1001}])

            @contextlib.contextmanager
            def view(*_):
                yield io.BytesIO(json.dumps({"election": next(leases)}).encode())

            execute = Mock(return_value={"slot": "auth-a", "result": "ready"})
            with patch.object(primary, "request", view), patch.object(primary.ssl, "create_default_context"), \
                    patch.object(primary.time, "time", return_value=1000):
                self.assertEqual(primary.reconcile(configuration, execute), [{"slot": "auth-a", "result": "ready"}])
            execute.assert_called_once()
            self.assertEqual(execute.call_args.args[-1], 7)


class Archive(unittest.TestCase):
    def test_selected_archive_has_exactly_one_image_reference(self):
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "image.tar"
            image_config = b'{"architecture":"amd64"}'
            manifest = json.dumps([{"Config": "config.json", "RepoTags": ["fixture:1.2.3"]}]).encode()
            with tarfile.open(path, "w") as archive:
                for name, data in (("manifest.json", manifest), ("config.json", image_config)):
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            self.assertEqual(runtime.Replica.archive_tag(path), "fixture:1.2.3")


if __name__ == "__main__":
    unittest.main()
