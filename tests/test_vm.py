"""Offline checks for the test VM's targeting and cleanup boundaries."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from vm import run


class VMTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = patch.object(run, "HOME", Path(tmp.name))
        home.start()
        self.addCleanup(home.stop)
        self.vm = run.VM()
        self.vm.directory.mkdir()
        self.config = self.vm.directory / "lima.yaml"
        self.config.write_text((run.HERE / "debian.yaml").read_text())

    @patch("vm.run.subprocess.run")
    def test_isolated_target(self, execute):
        execute.return_value.returncode = 0
        with patch.dict(os.environ, DEPLOY_HOST="elsewhere", DEPLOY_ROOT="/private",
                        LIMA_HOME="/other", SSH_AUTH_SOCK="/agent", DOCKER_HOST="remote"):
            self.vm.start()
            env = execute.call_args.kwargs["env"]
            self.assertEqual(env["LIMA_HOME"], str(run.HOME))
            self.assertFalse({"DEPLOY_HOST", "DOCKER_HOST", "SSH_AUTH_SOCK"} & env.keys())
            with patch.object(run, "payload", return_value=("program", b"archive")) as payload:
                self.vm.deploy("a" * 40)
                payload.assert_called_once_with("deploy", "/srv/bb", "a" * 40)
        args = execute.call_args.args[0]
        self.assertIn("Hostname=127.0.0.1", args)
        self.assertIn("IdentityAgent=none", args)
        self.assertIn("-a", args)
        self.assertEqual(args[args.index("-F") + 1], str(self.vm.directory / "ssh.config"))
        self.assertEqual(args[-2:], ["lima-bb-test", run.GUARD + "program"])
        self.assertEqual(execute.call_args.kwargs["input"], b"archive")

    def test_guard_stops_entire_command(self):
        guard = run.GUARD.replace("/etc/bb-docker-test", "/dev/null")
        self.assertEqual(subprocess.run(["sh", "-c", guard + "true; exit 0"]).returncode, 81)

    @patch("vm.run.subprocess.run")
    def test_actions_limits_only_apply_to_new_ci_guests(self, execute):
        vm = run.VM("bb-e2e-12345678")
        for actions in ("true", "false"):
            with self.subTest(actions=actions), patch.dict(os.environ, GITHUB_ACTIONS=actions,
                                                          GITHUB_TOKEN="synthetic"):
                vm.start()
                args = execute.call_args.args[0]
                self.assertEqual("--cpus=2" in args, actions == "true")
                self.assertEqual("--memory=5" in args, actions == "true")
                self.assertNotIn("GITHUB_TOKEN", execute.call_args.kwargs["env"])
                self.assertEqual(args[-1], str(run.HERE / "debian.yaml"))

    @patch("vm.run.subprocess.run")
    def test_docker_can_start_after_ssh_only_during_reboot(self, execute):
        execute.return_value = subprocess.CompletedProcess([], 1, b"", b"")
        self.assertEqual(self.vm.ids(booting=True), {})
        with self.assertRaises(SystemExit):
            self.vm.ids()

    @patch("vm.run.subprocess.run")
    def test_refuse_unknown_instance(self, execute):
        self.config.write_text("plain: true")
        for operation in (self.vm.start, lambda: self.vm.stop(True), lambda: self.vm.ssh("true")):
            with self.assertRaises(SystemExit):
                operation()
        execute.assert_not_called()

    @patch("vm.run.secrets.token_hex", return_value="12345678")
    @patch.object(run.VM, "lima")
    def test_existing_guest_never_cleaned_up(self, lima, _token):
        target = run.HOME / "bb-e2e-12345678"
        target.mkdir()
        (target / "lima.yaml").write_text(run.MARKER)
        with self.assertRaises(SystemExit):
            run.e2e("a" * 40)
        lima.assert_not_called()

    @patch.object(run.VM, "lima")
    @patch.object(run.VM, "script", side_effect=RuntimeError("provision failed"))
    def test_dispose_even_after_failure(self, _script, lima):
        def start(vm):
            self.assertNotEqual(vm.name, "bb-test")
            vm.directory.mkdir()
            (vm.directory / "lima.yaml").write_text(run.MARKER)

        with patch.object(run.VM, "start", start), self.assertRaisesRegex(RuntimeError, "provision"):
            run.e2e("a" * 40)
        self.assertEqual(lima.call_args.args[:2], ("delete", "--force"))
        self.assertTrue(lima.call_args.args[2].startswith("bb-e2e-"))
