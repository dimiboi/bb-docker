"""Offline checks for the test VM's targeting and cleanup boundaries."""
from inspect import signature
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch

from scripts.host import release_module
from vm import codex, run, suites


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

    def test_ci_suite_selection(self):
        repo = self.vm.directory
        paths = ["docs/agents.md", "README.md", "worker/check.sh", "security/loader/policy",
                 "vm/run.py", "config/worker-agents.md", "engine/docker-compose.yaml",
                 "controller/package-lock.json", "scripts/host.py", "Dockerfile",
                 ".github/workflows/e2e.yaml"]
        before = Path.cwd()
        self.addCleanup(os.chdir, before)
        os.chdir(repo)
        subprocess.run(["git", "init", "-q"], check=True)
        for name in paths:
            Path(name).parent.mkdir(parents=True, exist_ok=True)
            Path(name).touch()
        subprocess.run(["git", "add", "--", *paths], check=True)
        base = subprocess.check_output(["git", "write-tree"], text=True).strip()
        both = ["e2e", "e2e-full"]
        self.assertEqual(suites.suites("push", ""), both)
        self.assertEqual(suites.suites("workflow_dispatch", base), both)
        self.assertEqual(suites.suites("pull_request", None), both)
        for name in paths:
            with self.subTest(path=name):
                Path(name).write_text("changed")
                self.assertEqual(suites.suites("pull_request", base), both)
                expected = ["e2e"] if name in paths[:2] else both
                self.assertEqual(suites.suites("push", base), expected)
                Path(name).write_text("")
        Path("worker/check.sh").unlink()
        self.assertEqual(suites.suites("push", base), both)

    def test_native_browser_uses_worker_and_closes_on_failed_snapshot(self):
        calls = []

        def bb(*args):
            calls.append(args)
            if args[1] == "open":
                return dict(id="session", hostId="worker", backend="local")
            if args[1] == "run":
                return dict(exitCode=0, text="wrong page")

        with self.assertRaisesRegex(SystemExit, "synthetic page"):
            run.check_browser(bb, "worker", "owner")
        self.assertEqual(calls[0], ("browser-automation", "open", "--backend", "local", "--headless",
                                    "--machine", "worker", "--thread", "owner"))
        self.assertIn("data:text/html", calls[1][4])
        self.assertEqual(calls[-1], ("browser-automation", "close", "session", "--thread", "owner"))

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
                self.assertEqual("--memory=6" in args, actions == "true")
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

    @patch("vm.run.full_lifecycle")
    @patch("vm.run.migrate_legacy_worker")
    @patch("vm.run.lifecycle")
    @patch("vm.run.VM", autospec=True)
    def test_suites_use_distinct_provisioning_and_lifecycles(self, vm_factory, fast, migrate, full):
        guest = vm_factory.return_value
        guest.directory = run.HOME / "unused"
        revision = "a" * 40
        run.e2e(revision)
        run.e2e(revision, full=True)
        fast_guest, legacy_guest, full_guest = vm_factory.call_args_list
        self.assertRegex(fast_guest.args[0], r"^bb-e2e-[0-9a-f]{8}$")
        self.assertRegex(legacy_guest.args[0], r"^bb-e2e-[0-9a-f]{8}$")
        self.assertRegex(full_guest.args[0], r"^bb-e2e-full-[0-9a-f]{8}$")
        self.assertEqual(guest.script.call_args_list,
                         [call("provision", "fast"), call("provision", "fast"), call("provision", "full")])
        guest.test.assert_called_once_with(revision)
        fast.assert_called_once_with(guest, revision)
        migrate.assert_called_once_with(guest, revision)
        full.assert_called_once_with(guest, revision)
        self.assertEqual(guest.stop.call_args_list,
                         [call(destroy=True), call(destroy=True), call(destroy=True)])

    @patch("vm.run.git", return_value=b"echo committed worker checks")
    @patch.object(run.VM, "worker", return_value="b" * 64)
    @patch.object(run.VM, "ssh")
    def test_worker_check_streams_committed_script_as_box(self, ssh, worker, git):
        revision = "a" * 40
        self.vm.worker_check(revision)
        worker.assert_called_once_with()
        git.assert_called_once_with("show", revision + ":worker/check.sh")
        self.assertEqual(ssh.call_args_list, [
            call("docker exec -i -u box " + "b" * 64 + " bash -s", b"echo committed worker checks"),
            call(f"bash /srv/bb/releases/{revision}/vm/check-codex.sh " + "b" * 64),
        ])

    def test_codex_probe_rejects_nonisolated_container(self):
        profile = {"defaultAction": "SCMP_ACT_ERRNO"}
        host = dict(NetworkMode="none", Privileged=False, SecurityOpt=[
            "seccomp=" + json.dumps(profile), "apparmor=bb-box-nested-v1",
        ])
        container = dict(HostConfig=host, Config=dict(User="box"), Mounts=[])
        codex.check_isolation(container, profile)
        for fields, key, value in (
            (host, "NetworkMode", "bridge"),
            (host, "Privileged", True),
            (container["Config"], "User", "root"),
            (container, "Mounts", [{"Type": "bind", "Destination": "/tmp/input"}]),
            (container, "Mounts", [{"Type": "volume", "Destination": "/home/box"}]),
            (host, "SecurityOpt", ["apparmor=bb-box-nested-v1", "seccomp=unconfined"]),
            (host, "SecurityOpt", ["seccomp=" + json.dumps(profile)]),
        ):
            with self.subTest(field=key, value=value), patch.dict(fields, {key: value}):
                with self.assertRaises(AssertionError):
                    codex.check_isolation(container, profile)

    def test_migration_wrappers_interrupt_only_after_original_operation(self):
        root = self.vm.directory
        scripts = root / "scripts"
        scripts.mkdir()
        for module, fixture in (("migrate", "after_receipt"), ("box", "after_replacement")):
            shutil.copyfile(run.HERE.parent / "scripts" / f"{module}.py",
                            scripts / f"{module}.original.py")
            shutil.copyfile(run.HERE / "fixtures" / f"{fixture}.py", scripts / f"{module}.py")
        with patch.object(sys, "dont_write_bytecode", True):
            migrate = release_module(root, "migrate")
            box = release_module(root, "box")

        receipt = root / "migrations" / "box" / "receipt.json"
        receipt.parent.mkdir(parents=True)

        def copy_home(*args):
            receipt.touch()

        with patch.object(migrate.original, "prepare", side_effect=copy_home) as prepare:
            with self.assertRaisesRegex(RuntimeError, "after migration receipt"):
                migrate.prepare(root, "worker", "box", "image", "machine")
            self.assertTrue(receipt.is_file())
            migrate.prepare(root, "worker", "box", "image", "machine")
            self.assertEqual(prepare.call_count, 2)
        self.assertIs(migrate.verify_resume, migrate.original.verify_resume)

        args = (root, "tag", "image", "worker", "box", "machine")
        self.assertEqual(signature(box.converge), signature(box.original.converge))
        with patch.object(box.original, "converge", return_value=("new", "box", "machine")) as converge:
            self.assertEqual(box.converge(*args, apply=True), converge.return_value)
            with self.assertRaisesRegex(RuntimeError, "after migration replacement"):
                box.converge(*args, apply=True, migrating=True)
            converge.assert_called_with(*args, apply=True, migrating=True)
            self.assertEqual(box.converge(root, "tag", "image", "new", "box", "machine",
                                          apply=True, migrating=True), converge.return_value)

    def test_codex_denials_require_control_and_check_every_path(self):
        def probe(*paths):
            return subprocess.run(["sh", run.HERE / "codex-denials.sh", *paths],
                                  cwd=self.vm.directory, capture_output=True, text=True)

        control = self.vm.directory / "control"
        control.write_text("wrong")
        self.assertEqual(probe("hidden").returncode, 10)
        control.write_text("visible\n")
        self.assertEqual(probe().returncode, 12)
        result = probe("hidden", "also hidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "policy-enforced")

        exposed = self.vm.directory / "readable fixture"
        exposed.write_text("synthetic contents")
        result = probe("hidden", exposed)
        self.assertEqual(result.returncode, 11)
        self.assertNotIn("synthetic contents", result.stdout + result.stderr)
        self.assertNotIn("policy-enforced", result.stdout)
