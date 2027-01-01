"""These tests never install packages, contact a registry or start a container."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, call, patch

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT))

import fleet_prerequisites as prereq

ID = "sha256:" + "f" * 64
IMAGE = "registry.example:5000/nova/base@sha256:" + "a" * 64
RECIPE = {"runtime": "docker"}
JAMMY = {"ID": "ubuntu", "VERSION_ID": "22.04"}


def config(**policy):
    return dict(runtime="docker", image=IMAGE, prerequisites=policy)


def inspection(image=IMAGE):
    return json.dumps(ID) + " " + json.dumps([image])


class Prerequisites(unittest.TestCase):
    def setUp(self):
        def mock(name, value=None):
            handle = patch.object(*name, return_value=value)
            self.addCleanup(handle.stop)
            return handle.start()
        self.run = mock((prereq, "_run"))
        self.available = mock((prereq.os, "access"), True)
        self.root = mock((prereq.os, "geteuid"), 0)
        self.os = mock((prereq.platform, "freedesktop_os_release"), JAMMY)
        self.paths = mock((prereq.Path, "exists"), False)
        self.guard = Mock()

    def test_systemd_never_touches_docker(self):
        cfg = json.loads((KIT / "fleet/identity.example.json").read_text())
        prereq.ensure(cfg, {"runtime": "systemd"}, self.guard)
        self.guard.assert_called_once_with()
        self.available.assert_not_called()
        self.run.assert_not_called()

    def test_mismatch_and_remote_instruction_rejected_before_changes(self):
        for extra in (dict(runtime="systemd"), dict(image=IMAGE), dict(command="untrusted"),
                      dict(prerequisites={"allow_docker_install": True})):
            with self.assertRaises(PermissionError):
                prereq.ensure(config(), dict(RECIPE, **extra), self.guard)
        self.run.assert_not_called()

    def test_invalid_or_unpinned_local_policy_rejected(self):
        for cfg in [config(allow_image_pull="true"), config(command="x"), dict(config(), runtime="embedded"),
                    dict(config(allow_image_pull=True), image=ID), dict(config(), runtime="systemd",
                    prerequisites={"allow_docker_install": True})] + [
                dict(config(), image=value) for value in ("latest", "registry.example/base:latest",
                    IMAGE + ";cmd", "--host=tcp://host", "https://" + IMAGE, "foo@" + ID, IMAGE[:-1])]:
            with self.assertRaises(ValueError):
                prereq.ensure(cfg, RECIPE, self.guard)
        self.run.assert_not_called()

    def test_local_id_or_exact_reference_is_idempotent(self):
        self.run.return_value = inspection()
        for pin in (ID, IMAGE):
            prereq.ensure(dict(config(allow_docker_install=True), image=pin), RECIPE, self.guard)
        self.assertEqual(self.run.call_count, 2)
        for invocation in self.run.call_args_list:
            self.assertEqual(invocation.args[1:5], ("--host", prereq.SOCKET, "image", "inspect"))

    def test_missing_docker_requires_root_approval_and_ubuntu_22_without_overrides(self):
        self.available.return_value = False
        for allow, uid, os_info, exists in ((False, 0, JAMMY, False), (True, 1, JAMMY, False),
                                             (True, 0, dict(JAMMY, ID="debian"), False),
                                             (True, 0, dict(JAMMY, VERSION_ID="24.04"), False),
                                             (True, 0, JAMMY, True)):
            self.root.return_value, self.os.return_value, self.paths.return_value = uid, os_info, exists
            with self.assertRaises(PermissionError):
                prereq.ensure(config(allow_docker_install=allow), RECIPE, self.guard)
        self.run.assert_not_called()

    def test_install_pull_and_verify_with_reauthorization(self):
        self.available.return_value = False
        self.run.side_effect = [None, None, None, None, inspection()]
        log = Mock()
        log.attach_mock(self.guard, "guard")
        log.attach_mock(self.run, "run")
        prereq.ensure(config(allow_docker_install=True, allow_image_pull=True), RECIPE, self.guard)
        inspect = self.run.call_args_list[2]
        self.assertEqual(inspect.args[-1], IMAGE)
        self.assertEqual(log.mock_calls, [
            call.guard(), call.run(prereq.APT, "-o", "APT::Update::Error-Mode=any", "update"),
            call.guard(), call.run(prereq.APT, "-y", "--no-install-recommends", "--no-remove", "install", "docker.io"),
            call.guard(), call.run(*inspect.args, **inspect.kwargs),
            call.guard(), call.run(prereq.DOCKER, "--host", prereq.SOCKET, "image", "pull", "--quiet", IMAGE),
            call.guard(), call.run(*inspect.args, **inspect.kwargs)])

    def test_revocation_before_install_or_pull_stops_work(self):
        for installed in (True, False):
            self.available.return_value = installed
            self.guard.side_effect = [None, PermissionError()]
            self.run.reset_mock()
            with self.assertRaises(PermissionError):
                prereq.ensure(config(allow_docker_install=True, allow_image_pull=True), RECIPE, self.guard)
            self.assertEqual(self.run.call_count, 1)

    def test_default_no_pull_and_wrong_digest_never_accepted(self):
        with self.assertRaises(PermissionError):
            prereq.ensure(config(), RECIPE, self.guard)
        for after in (None, inspection(IMAGE[:-1] + "b")):
            self.run.side_effect = [None, None, after]
            with self.assertRaises(RuntimeError):
                prereq.ensure(config(allow_image_pull=True), RECIPE, self.guard)

    def test_apt_error_stops_before_pull(self):
        self.available.return_value = False
        self.run.side_effect = subprocess.CalledProcessError(1, ["apt-get"])
        with self.assertRaises(subprocess.CalledProcessError):
            prereq.ensure(config(allow_docker_install=True, allow_image_pull=True), RECIPE, self.guard)
        self.assertEqual(self.run.call_count, 1)


class BootstrapInstall(unittest.TestCase):
    @patch("fleet_prerequisites.subprocess.run")
    def test_runner_is_local_noninteractive_and_uses_no_shell(self, execute):
        execute.return_value = subprocess.CompletedProcess([], 0, stdout="ok")
        with patch.dict(prereq.os.environ, DOCKER_HOST="tcp://unapproved", APT_CONFIG="/unapproved"):
            result = prereq._run(prereq.DOCKER, "--host", prereq.SOCKET, "info", probe=True)
        self.assertEqual(result, "ok")
        self.assertEqual(execute.call_args.args[0], (prereq.DOCKER, "--host", prereq.SOCKET, "info"))
        options = execute.call_args.kwargs
        self.assertNotIn("DOCKER_HOST", options["env"])
        self.assertNotIn("APT_CONFIG", options["env"])
        self.assertFalse(options.get("shell", False))
        self.assertEqual(options["stdin"], subprocess.DEVNULL)

    def test_example_with_provisioned_pins_matches_bootstrap_contract(self):
        from fleet_bootstrap import validate
        example = json.loads((KIT / "fleet/identity.example.json").read_text())
        example["fingerprint"] = "D" * 40
        self.assertEqual(validate(example)["host"], example["host"])
        self.assertEqual(validate(dict(example, **config(allow_docker_install=True,
                                                         allow_image_pull=True)))["host"], example["host"])

    def test_opt_in_and_explicit_entry_point(self):
        install = KIT / "fleet/install-barebone.sh"
        subprocess.run(["sh", "-n", str(install)], check=True)
        script = install.read_text()
        self.assertNotIn("docker.io", script)
        self.assertIn("sh fleet/build-contentforge.sh", script)
        self.assertIn("--check-config", script)
        self.assertIn("systemctl enable --now celestia-bootstrap.timer", script)
        unit = (KIT / "fleet/celestia-bootstrap.service").read_text()
        self.assertIn("ExecStart=/usr/bin/python3 -I /opt/celestia-fleet/fleet_bootstrap.py "
                      "--config /etc/celestia-fleet/identity.json", unit)
        self.assertNotIn("fleet_node", unit)
        self.assertNotIn("docker.service", unit)
        self.assertIn("OnUnitInactiveSec=", (KIT / "fleet/celestia-bootstrap.timer").read_text())


if __name__ == "__main__":
    unittest.main()
