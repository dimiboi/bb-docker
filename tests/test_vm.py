"""Offline checks for the test VM's targeting and cleanup boundaries."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from scripts import github_login
from vm import cache, check_claude, codex, github_suite, run, suites
from vm.fixtures import box_bundles, claude_github, claude_responder


class BoxServerProbeTests(unittest.TestCase):
    @patch.object(box_bundles.subprocess, "run")
    def test_probe_distinguishes_live_server_versions(self, command):
        old_error = b'unknown_method: plugin "bb-box" has no rpc method "variables.state"'
        command.return_value = subprocess.CompletedProcess([], 1, b"", old_error)
        box_bundles.check_server("0.6.1")
        with self.assertRaisesRegex(SystemExit, "did not execute variables.state"):
            box_bundles.check_server("0.7.1")
        command.return_value = subprocess.CompletedProcess([], 1, b"", b"connection refused")
        with self.assertRaisesRegex(SystemExit, "did not reject variables.state as an unknown method"):
            box_bundles.check_server("0.6.1")
        command.return_value = subprocess.CompletedProcess([], 0, b'{"systemNames":[],"projects":[]}', b"")
        box_bundles.check_server("0.7.1")
        command.assert_called_with(["docker", "exec", "bb", "bb", "plugin", "rpc", "call", "bb-box",
                                    "variables.state", "--json"], capture_output=True, timeout=60)
        with self.assertRaisesRegex(SystemExit, "did not reject variables.state as an unknown method"):
            box_bundles.check_server("0.6.1")
        command.return_value = subprocess.CompletedProcess([], 0, b"{}", b"")
        with self.assertRaisesRegex(SystemExit, "did not execute variables.state"):
            box_bundles.check_server("0.7.1")


class ClaudeTurnTests(unittest.TestCase):
    def test_turn_checks_history_after_idle_including_late_retries(self):
        history = call("thread", "log", "thr_test", "--after-seq", "10", "--all")
        command = {"type": "item/completed", "data": {"item": {"type": "commandExecution"}}}
        report = {"type": "item/completed", "data": {"item": {
            "type": "agentMessage", "text": "verified-thr_test"}}}
        done = {"type": "turn/completed", "seq": 14, "data": {
            "status": "completed", "providerThreadId": "session"}}
        snapshot = [{"type": "turn/started"}, command, report, done]
        for late in (snapshot[0], command, report, done, {"type": "provider/error"}, {"type": "turn/failed"}):
            with self.subTest(late=late), patch.object(
                    check_claude, "bb", side_effect=[None, snapshot, None, snapshot + [late]]) as bb:
                with self.assertRaises(SystemExit):
                    check_claude.turn("project", "resumed", "thr_test", after=10)
                self.assertEqual(bb.call_args_list[1:], [
                    history, call("thread", "wait", "thr_test", "--timeout", "30s"), history])


class ClaudeVMTests(unittest.TestCase):
    engine_query = ("docker", "exec", "-u", "1000:1000", "bb-engine", "docker",
                    "-H", "unix:///run/user/1000/docker.sock", "info", "--format", "{{.ID}}")

    def setUp(self):
        self.worker = "b" * 64
        self.checks = iter((b"0", b"0", b"1", b"1"))
        self.cleanup = []
        self.engine_id = b"  synthetic-engine-id\n"
        self.enterContext(patch.object(Path, "read_text", return_value="bb-docker-test-v1"))
        self.command = self.enterContext(patch.object(check_claude, "command", side_effect=self.execute))
        self.turn = self.enterContext(patch.object(check_claude, "turn", side_effect=[
            ("first", "ordinary-session", 15), ("second", "goal-session", 23), ("second", "goal-session", 40)]))

    def execute(self, *args, data=None):
        if args == self.engine_query:
            return self.engine_id
        if args[-1] == "/etc/bb-sandbox-canary":
            return b"synthetic"
        if args[-1] == "/etc/claude-code/managed-settings.json":
            return b"{}"
        if args[-2:] == ("context", "show"):
            return b"original"
        if args[-1] == "{{json .SecurityOptions}}":
            return b"rootless"
        if args[-1].endswith("/checks"):
            return next(self.checks)
        if args[5:7] == ("project", "create"):
            return b'{"id":"proj_fixture"}'
        if args[5:8] == ("project", "attachment", "upload"):
            return b'{"path":"fixture-upload.txt"}'
        if args[5:7] == ("thread", "stop"):
            self.assertEqual(args[7], "second")
        if args[5:7] == ("project", "delete"):
            self.cleanup.append("project")
        elif args[-1].endswith("/shutdown"):
            self.cleanup.append("server")
        elif args[-2:] == ("use", "original"):
            self.cleanup.append("context")
        elif "rm" in args and args[-1] == check_claude.PROJECT:
            self.cleanup.append("directory")
        return b""

    def test_resume_uses_blocked_session_and_previous_log_boundary(self):
        check_claude.main(self.worker, "machine")
        self.turn.assert_called_with("proj_fixture", "resumed", "second", after=23)
        self.assert_engine_reference_staged()
        self.assertEqual(self.cleanup, ["project", "server", "context", "directory"])

    def test_repeated_evaluation_fails_and_cleans_up(self):
        self.checks = iter((b"0", b"0", b"1", b"2"))
        with self.assertRaisesRegex(AssertionError, "another native Goal evaluation"):
            check_claude.main(self.worker, "machine")
        self.assertEqual(self.cleanup, ["project", "server", "context", "directory"])

    def test_seed_uses_real_project_upload_without_changing_provider_prompt(self):
        with patch.object(Path, "write_text") as save:
            check_claude.main(self.worker, "machine", "seed")
        self.command.assert_any_call("docker", "exec", "-i", "bb", "bb", "project", "attachment",
                                     "upload", "proj_fixture", "--client-file", "/tmp/fixture.txt",
                                     "--json", data=None)
        self.turn.assert_called_with("proj_fixture", "ordinary")
        self.assertEqual(json.loads(save.call_args.args[0]), ["first", "second", "second", "fixture-upload.txt"])
        self.assertNotIn("project", self.cleanup)

    def test_replacement_only_runs_ordinary_probe(self):
        check_claude.main(self.worker, "machine", "ordinary")
        self.turn.assert_called_once_with("proj_fixture", "ordinary")
        self.assert_engine_reference_staged()

    def assert_engine_reference_staged(self):
        self.assertEqual(self.command.call_args_list.count(call(*self.engine_query)), 1)
        self.command.assert_any_call("docker", "exec", "-i", "-u", "box", self.worker, "sh", "-c",
                                     'cat > "$1"', "sh", check_claude.PROJECT + "/engine-id",
                                     data=b"synthetic-engine-id")

    def test_failed_engine_query_prevents_claude_turn(self):
        self.command.side_effect = SystemExit("Claude fixture failed at engine query")
        with self.assertRaisesRegex(SystemExit, "engine query"):
            check_claude.main(self.worker, "machine")
        self.command.assert_called_once_with(*self.engine_query)
        self.turn.assert_not_called()

    def test_blank_engine_id_prevents_claude_turn(self):
        self.engine_id = b" \n"
        with self.assertRaisesRegex(SystemExit, "no daemon ID"):
            check_claude.main(self.worker, "machine")
        self.command.assert_called_once_with(*self.engine_query)
        self.turn.assert_not_called()

    def test_host_fingerprint_only_hashes_a_successful_trimmed_engine_id(self):
        self.assertEqual(check_claude.engine_fingerprint(), hashlib.sha256(b"synthetic-engine-id").hexdigest())
        self.command.assert_called_once_with(*self.engine_query)
        self.engine_id = b" \n"
        with self.assertRaisesRegex(SystemExit, "no daemon ID"):
            check_claude.engine_fingerprint()
        self.command.side_effect = SystemExit("engine query failed")
        with self.assertRaisesRegex(SystemExit, "engine query failed"):
            check_claude.engine_fingerprint()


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

    @patch("vm.run.cache.try_clone", return_value=True)
    def test_ci_and_an_explicit_cold_run_bypass_cache_reuse(self, clone):
        guest = Mock()
        for ci, cold in (("true", False), ("false", True)):
            with self.subTest(ci=ci, cold=cold), patch.dict(os.environ, GITHUB_ACTIONS=ci):
                with run.disposable_guest(guest, "a" * 40, cold=cold) as cloned:
                    self.assertFalse(cloned)
        clone.assert_not_called()
        with patch.dict(os.environ, GITHUB_ACTIONS="false"):
            with run.disposable_guest(guest, "a" * 40) as cloned:
                self.assertTrue(cloned)
        clone.assert_called_once_with(run.VM, guest, "a" * 40)
        self.assertEqual(guest.start.call_count, 3)
        workflow = (run.HERE.parent / ".github/workflows/e2e.yaml").read_text()
        self.assertIn('python3 -m vm.run "${{ matrix.suite }}" --cold', workflow)

    def test_cache_preparation_uses_committed_inputs_after_worktree_edits(self):
        repo = run.HOME / "repo"
        scripts = repo / "vm"
        scripts.mkdir(parents=True)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(repo)
        inputs = {"debian.yaml": self.config.read_bytes(), "provision.sh": b"echo committed provision",
                  "cache-build.sh": b"echo committed build check"}
        for filename, data in inputs.items():
            (scripts / filename).write_bytes(data)
        subprocess.run(["git", "init", "-q"], check=True)
        run.git("add", "vm")
        run.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Prepare cache")
        revision = run.git("rev-parse", "HEAD").decode().strip()
        base = run.VM(cache.BASE)

        def lima(vm, *args, capture=False):
            if args[0] == "start":
                for filename in inputs:
                    (scripts / filename).write_text("mutated during boot")
                template = Path(args[-1]).read_bytes()
                self.assertEqual(template, inputs["debian.yaml"])
                vm.directory.mkdir()
                (vm.directory / "lima.yaml").write_bytes(template)
                (vm.directory / "disk").write_bytes(b"cache disk")
            elif args[0] == "list":
                return json.dumps(dict(name=cache.BASE, status="Stopped"))
            else:
                self.assertEqual(args, ("stop", cache.BASE))

        with patch.object(run, "HERE", scripts), patch.object(run.VM, "lima", lima), \
                patch.object(run.VM, "ssh") as ssh, patch.object(cache.shutil, "disk_usage", return_value=Mock(
                    free=32 * cache.GIB)):
            cache.create(base, revision)
        self.assertIn(call("sudo bash -s -- full", inputs["provision.sh"]), ssh.call_args_list)
        self.assertIn(call("bash -s -- check", inputs["cache-build.sh"]), ssh.call_args_list)
        self.assertEqual(cache.read_receipt(run.HOME / cache.RECEIPT)["inputs"], cache.fingerprint(revision))

    def test_cache_clone_uses_a_stopped_sealed_base_and_a_distinct_disk(self):
        base = run.VM(cache.BASE)
        base.directory.mkdir()
        shutil.copyfile(self.config, base.directory / "lima.yaml")
        (base.directory / "disk").write_bytes(b"cache-only base")
        original = cache.seal(base)
        receipt = run.HOME / cache.RECEIPT
        receipt.write_text(json.dumps(dict(base=cache.BASE, inputs="reviewed", seal=original)))

        def lima(vm, *args, capture=False):
            if capture:
                self.assertEqual((vm.name, args), (cache.BASE, ("list", "--json", cache.BASE)))
                return json.dumps(dict(name=cache.BASE, status="Stopped"))
            self.assertEqual(args, ("clone", "-y", "--start=false", "--ssh-port=0", cache.BASE, vm.name))
            shutil.copytree(base.directory, vm.directory)

        guest = run.VM("bb-e2e-12345678")
        with patch.object(run.VM, "lima", autospec=True, side_effect=lima) as commands, \
                patch.object(cache, "fingerprint", return_value="reviewed"), patch.object(cache, "git", return_value=b""):
            self.assertTrue(cache.try_clone(run.VM, guest, "a" * 40))
            self.assertEqual(cache.seal(base), original)
            self.assertFalse(cache.disk_file(base).samefile(cache.disk_file(guest)))
            with self.assertRaisesRegex(SystemExit, "existing or non-disposable"):
                cache.try_clone(run.VM, guest, "a" * 40)
            with self.assertRaisesRegex(SystemExit, "existing or non-disposable"):
                cache.try_clone(run.VM, self.vm, "a" * 40)
            other = run.VM("bb-e2e-full-23456789")
            with patch.object(cache, "fingerprint", return_value="stale"):
                self.assertFalse(cache.try_clone(run.VM, other, "b" * 40))
            self.assertEqual(commands.call_count, 2)
            (base.directory / "disk").write_bytes(b"changed base")
            self.assertFalse(cache.try_clone(run.VM, other, "a" * 40))
            self.assertEqual(commands.call_count, 3)
            self.assertFalse(other.directory.exists())

    def test_cache_rejects_a_running_base_and_a_clone_with_the_same_disk(self):
        base = run.VM(cache.BASE)
        base.directory.mkdir()
        shutil.copyfile(self.config, base.directory / "lima.yaml")
        disk = base.directory / "disk"
        disk.write_bytes(b"cache-only base")
        (run.HOME / cache.RECEIPT).write_text(
            json.dumps(dict(base=cache.BASE, inputs="reviewed", seal=cache.seal(base))))
        guest = run.VM("bb-e2e-12345678")
        state = "Running"

        def lima(vm, *args, capture=False):
            if capture:
                return json.dumps(dict(name=cache.BASE, status=state))
            self.assertEqual(args[0], "clone")
            vm.directory.mkdir()
            shutil.copyfile(self.config, vm.directory / "lima.yaml")
            os.link(disk, vm.directory / "disk")

        with patch.object(run.VM, "lima", autospec=True, side_effect=lima) as commands, \
                patch.object(cache, "fingerprint", return_value="reviewed"), patch.object(cache, "git", return_value=b""):
            self.assertFalse(cache.try_clone(run.VM, guest, "a" * 40))
            with self.assertRaisesRegex(SystemExit, "unrecognized or running"):
                cache.delete(base)
            self.assertEqual(commands.call_count, 2)
            self.assertFalse(guest.directory.exists())
            state = "Stopped"
            with self.assertRaisesRegex(RuntimeError, "independent Lima clone"):
                cache.try_clone(run.VM, guest, "a" * 40)

    def test_cache_clone_failure_falls_back_only_after_verified_cleanup(self):
        base = run.VM(cache.BASE)
        base.directory.mkdir()
        shutil.copyfile(self.config, base.directory / "lima.yaml")
        base_disk = base.directory / "disk"
        base_disk.write_bytes(b"cache-only base")
        original = cache.seal(base)
        (run.HOME / cache.RECEIPT).write_text(json.dumps(dict(base=cache.BASE, inputs="reviewed", seal=original)))

        for index, kind in enumerate(("absent", "independent", "shared disk", "unmarked", "cleanup failed")):
            token = f"{index:08x}"
            guest = run.VM("bb-e2e-" + token)
            actions = []

            def lima(vm, *args, capture=False):
                if capture:
                    return json.dumps(dict(name=cache.BASE, status="Stopped"))
                actions.append(args[0])
                self.assertEqual(vm.name, guest.name)
                if args[0] == "clone":
                    if kind != "absent":
                        vm.directory.mkdir()
                        marker = run.MARKER if kind != "unmarked" else "plain: true"
                        (vm.directory / "lima.yaml").write_text(marker)
                        disk = vm.directory / "disk"
                        if kind == "shared disk":
                            os.link(base_disk, disk)
                        else:
                            disk.write_bytes(b"clone disk")
                    raise subprocess.CalledProcessError(1, ["limactl", *args])
                if args[0] == "delete":
                    if kind != "cleanup failed":
                        shutil.rmtree(vm.directory)
                elif args[0] == "start":
                    self.assertFalse(cache.exists(vm.directory))
                    self.assertEqual(args[-1], str(run.HERE / "debian.yaml"))
                    vm.directory.mkdir()
                    (vm.directory / "lima.yaml").write_text(run.MARKER)

            with self.subTest(kind=kind), patch.object(run.VM, "lima", lima), \
                    patch.object(run.VM, "script") as script, patch.object(run, "lifecycle") as suite, \
                    patch.object(run.secrets, "token_hex", return_value=token), \
                    patch.object(cache, "fingerprint", return_value="reviewed"), patch.object(cache, "git", return_value=b""), \
                    patch.object(cache.shutil, "disk_usage", return_value=Mock(free=32 * cache.GIB)), \
                    patch.dict(os.environ, GITHUB_ACTIONS="false"):
                if kind in ("absent", "independent"):
                    run.e2e("a" * 40)
                    self.assertEqual(actions, (["clone", "delete"] if kind == "independent" else ["clone"])
                                     + ["start", "delete"])
                    script.assert_called_once_with("provision", "fast")
                    suite.assert_called_once()
                    self.assertFalse(guest.directory.exists())
                else:
                    with self.assertRaisesRegex(RuntimeError, "unverified Lima clone|did not remove"):
                        run.e2e("a" * 40)
                    self.assertEqual(actions, ["clone", "delete"] if kind == "cleanup failed" else ["clone"])
                    self.assertTrue(guest.directory.exists())
                    script.assert_not_called()
                    suite.assert_not_called()
                self.assertEqual(cache.seal(base), original)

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
    @patch("vm.run.lifecycle")
    @patch("vm.run.VM", autospec=True)
    def test_suites_use_one_guest_each_with_distinct_lifecycles(self, vm_factory, fast, full):
        guest = vm_factory.return_value
        guest.directory = run.HOME / "unused"
        guest.name = "disposable-test-guest"
        revision = "a" * 40
        run.e2e(revision)
        run.e2e(revision, full=True)
        fast_guest, full_guest = vm_factory.call_args_list
        self.assertRegex(fast_guest.args[0], r"^bb-e2e-[0-9a-f]{8}$")
        self.assertRegex(full_guest.args[0], r"^bb-e2e-full-[0-9a-f]{8}$")
        self.assertEqual(guest.script.call_args_list,
                         [call("provision", "fast"), call("provision", "full")])
        guest.test.assert_not_called()
        fast.assert_called_once_with(guest, revision)
        full.assert_called_once_with(guest, revision)
        self.assertEqual(guest.stop.call_args_list, [call(destroy=True)] * 2)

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

    @patch.object(run.VM, "ssh")
    def test_box_source_check_uses_the_verified_release_in_the_guest(self, ssh):
        self.vm.verify_box_source()
        ssh.assert_called_once_with("python3 -I /srv/bb/current/vm/fixtures/box_source.py")

    @patch("vm.run.worker_state")
    def test_shared_cold_boot_rechecks_the_worker_and_bundled_source(self, worker_state):
        vm = Mock()
        vm.ssh.side_effect = [subprocess.CompletedProcess([], 0, boot) for boot in (b"old-boot", b"new-boot")]
        before = {"bb": "original-controller", "bbbox": "original-worker"}
        vm.ids.return_value = before
        worker_state.return_value = "original-worker-state"
        run.cold_boot(vm, before, worker_state.return_value)
        worker_state.assert_called_once_with(vm)
        vm.verify_box_source.assert_called_once_with()

    def test_optional_fixture_declares_bb_branding(self):
        manifest = json.loads((run.HERE / "fixtures/optional-plugin/package.json").read_text())
        self.assertTrue(manifest["bb"]["branding"]["icon"])

    def test_fast_source_fixture_has_reviewed_package_and_matching_pins(self):
        root = Path.cwd()
        self.addCleanup(os.chdir, root)
        os.chdir(self.vm.directory)
        paths = ("controller/package.json", "controller/package-lock.json")
        for name in paths:
            path = Path(name)
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes((root / name).read_bytes())
        with patch.object(run, "fixture_commit", return_value="source") as commit:
            self.assertEqual(run.source_fixture(), "source")
        commit.assert_called_once_with(*paths)
        for name in paths:
            self.assertIn("0.52.0", Path(name).read_text())
        packages = json.loads(Path("controller/package-lock.json").read_text())["packages"]
        self.assertEqual(packages[""]["dependencies"], {"bb-app": "0.52.0"})
        app = packages["node_modules/bb-app"]
        self.assertEqual(app["version"], "0.52.0")
        self.assertEqual(app["resolved"], "https://registry.npmjs.org/bb-app/-/bb-app-0.52.0.tgz")
        self.assertEqual(app["integrity"],
                         "sha512-2EwkbNZceNoGGfTqrbJRYrxbsL/iTsPLrALzS29Gxf0AsdGxHLE6FVdqiJuWuMoLbzRwDtO54XdU39361g5R9g==")

    @patch("vm.run.git")
    @patch("vm.run.source_fixture", return_value="source")
    @patch("vm.run.scenarios")
    @patch("vm.run.cold_boot")
    @patch("vm.run.refuse_queued_upgrade")
    @patch("vm.run.fixture_checkout")
    @patch("vm.run.current_release")
    @patch("vm.run.worker_state")
    @patch("vm.run.VM", autospec=True)
    def test_fast_lifecycle_preserves_worker_through_recovery_and_boot(
            self, factory, worker, current, checkout, refuse_queued, boot, scenarios, source, git):
        vm = factory.return_value
        upgraded, failed = ("b" * 40, "c" * 40)
        controller, new_controller, recovered = (dict(bb=value, worker="worker")
                                                   for value in ("original", "new", "recovered"))
        vm.ids.side_effect = [controller, new_controller, new_controller, new_controller, new_controller, recovered]
        checkout.return_value.__enter__.return_value.side_effect = ["intermediate", failed]
        target = json.loads(Path("controller/package.json").read_text())["dependencies"]["bb-app"]
        scenarios.read.side_effect = [b"0.52.0\n", target.encode()]
        rejected = subprocess.CompletedProcess([], 1, b"bb build setup", b"docker compose -p failed")
        def deploy(commit, *args, **kwargs):
            if commit in (failed, upgraded):
                checkout.return_value.__exit__.assert_not_called()
            return rejected if commit == failed else None
        vm.deploy.side_effect = deploy
        run.lifecycle(vm, upgraded)
        source.assert_called_once_with()
        vm.test.assert_called_once_with("source", disposable=True)
        refuse_queued.assert_called_once_with(vm, "intermediate", upgraded)
        git.assert_called_once_with("-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", upgraded)
        self.assertEqual(scenarios.read.call_args_list, [call(vm, "docker exec bb bb --version")] * 2)
        self.assertEqual(scenarios.engine.call_count, 2)
        self.assertEqual(vm.deploy.call_args_list, [
            call("intermediate"), call(failed, capture=True, check=False), call(upgraded, "recover"),
            call(upgraded, "status"), call(upgraded, "status"),
        ])
        scenarios.partial.assert_called_once_with(vm, "source", "intermediate", worker)
        scenarios.missing_upload.assert_called_once_with(vm, upgraded)
        scenarios.cleanup.assert_called_once_with(vm, upgraded)
        vm.ssh.assert_called_with("docker stop bb")
        boot.assert_called_once_with(vm, recovered, worker.return_value)
        self.assertEqual(worker.call_count, 4)
        self.assertEqual(vm.script.call_args_list,
                         [call("check", "seed"), call("check", "persist"), call("check")])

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


def done(code=0, out="", err=""):
    as_bytes = lambda value: value.encode() if isinstance(value, str) else value
    return subprocess.CompletedProcess([], code, as_bytes(out), as_bytes(err))


def text(value):
    return {"type": "text", "text": value}


class GithubProbeTests(unittest.TestCase):
    """The probe that runs in Claude's sandbox, with a fake subprocess and a synthetic login."""
    TOKEN = b"gho_synthetic-probe-" + b"a" * 20
    DIGEST = claude_github.digest(TOKEN)

    def fake(self, *, token=None, password=None, listed=0, push=(1, b"remote: Invalid username or token."),
             view=(1, b"HTTP 401: Bad credentials (https://api.github.com/graphql)")):
        token, password = token or self.TOKEN, password or self.TOKEN

        def run_command(*args, cwd=None, data=None):
            if args[:3] == ("gh", "auth", "token"):
                return done(0, token + b"\n")
            if args[:3] == ("git", "credential", "fill"):
                return done(0, b"protocol=https\nhost=github.com\nusername=x-access-token\npassword=" + password + b"\n")
            if args[:2] == ("git", "ls-remote"):
                return done(listed, b"", b"fatal: unable to access" if listed else b"")
            if "push" in args:
                return done(push[0], b"", push[1])
            if args[:3] == ("gh", "repo", "view"):
                return done(view[0], b"", view[1])
            return done()
        return run_command

    def probe(self, **options):
        with patch.object(claude_github, "run", self.fake(**options)):
            return claude_github.credential(self.DIGEST) or claude_github.remote() or claude_github.push_and_discovery()

    def test_a_worker_login_that_reaches_github_passes(self):
        self.assertIsNone(self.probe())

    def test_a_placeholder_token_fails_both_digest_checks(self):
        self.assertEqual(self.probe(token=b"placeholder"), "gh-token")
        self.assertEqual(self.probe(password=b"placeholder"), "git-credential")

    def test_each_failure_is_one_word_and_no_token_reaches_the_output(self):
        cases = [(dict(listed=128), "ls-remote"),
                 (dict(push=(0, b"")), "push"),
                 (dict(push=(1, b"remote: Repository not found.")), "push"),
                 (dict(view=(0, b"")), "discovery"),
                 (dict(view=(1, b"none of the git remotes point to a known GitHub host")), "discovery"),
                 (dict(view=(1, b"HTTP 500")), "discovery"),
                 (dict(push=(128, b"Could not resolve host: github.com")), "network")]
        for options, word in cases:
            with self.subTest(word=word, options=options):
                self.assertEqual(self.probe(**options), word)

    def test_a_hung_command_is_a_timeout_not_a_missing_fixture(self):
        def hang(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[:1], 120)
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, BB_THREAD_ID="thr_probe"), \
                patch.object(claude_github, "EXPECTED", Path(directory) / "github-digest"), \
                patch.object(claude_github.subprocess, "run", side_effect=hang):
            claude_github.EXPECTED.write_text(self.DIGEST)
            self.assertEqual(claude_github.main(), "timeout")
        self.assertIn("timeout", claude_responder.GITHUB_FAILURES)

    def test_main_prints_only_a_reason_word_or_the_verified_marker(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, BB_THREAD_ID="thr_probe"), \
                patch.object(claude_github, "EXPECTED", Path(directory) / "github-digest"), \
                patch.object(claude_github, "run", self.fake()):
            claude_github.EXPECTED.write_text(self.DIGEST + "\n")
            self.assertEqual(claude_github.main(), "verified-thr_probe")
            claude_github.EXPECTED.write_text("0" * 64)
            self.assertEqual(claude_github.main(), "gh-token")
            claude_github.EXPECTED.unlink()
            self.assertEqual(claude_github.main(), "no-fixture")
        with patch.dict(os.environ, BB_THREAD_ID="nope"):
            self.assertEqual(claude_github.main(), "wrong-thread")


class GithubResponderTests(unittest.TestCase):
    def test_the_github_phase_runs_its_probe_once_and_reports_its_result(self):
        prompt = [{"role": "user", "content": [text("fixture-github")]}]
        self.assertEqual(claude_responder.reply(prompt), ("tool_use", "github"))
        result = {"type": "tool_result", "tool_use_id": "toolu_github", "content": "verified-thr_test"}
        for value in ("verified-thr_test", *sorted(claude_responder.GITHUB_FAILURES)):
            answered = prompt + [{"role": "user", "content": [dict(result, content=value)]}]
            self.assertEqual(claude_responder.reply(answered), ("text", value), value)
        unknown = prompt + [{"role": "user", "content": [dict(result, content="gho_leaked")]}]
        self.assertEqual(claude_responder.reply(unknown), ("text", "tool-failed"))

    def test_the_command_is_the_github_probe_and_the_checker_knows_its_reasons(self):
        self.assertTrue(claude_responder.GITHUB_COMMAND.endswith("/claude_github.py "))
        self.assertIn("claude_probe.py", claude_responder.TOOL_COMMAND)
        source = Path(check_claude.__file__).read_text()
        for reason in claude_responder.GITHUB_FAILURES - {"wrong-thread"}:
            self.assertIn(f'"{reason}"', source)


class GithubClaudeModeTests(unittest.TestCase):
    worker = "b" * 64

    def setUp(self):
        self.commands = []
        self.enterContext(patch.object(Path, "read_text", return_value="bb-docker-test-v1"))
        self.enterContext(patch.object(check_claude, "command", side_effect=self.execute))
        self.turn = self.enterContext(patch.object(check_claude, "turn", return_value=("thread", "session", 1)))

    def execute(self, *args, data=None):
        self.commands.append((args, data))
        if args[-1] == "/etc/bb-sandbox-canary":
            return b"synthetic"
        if args[-1] == "/etc/claude-code/managed-settings.json":
            return b"{}"
        if args[-1].endswith("/checks"):
            return b"0"
        if args[5:7] == ("project", "create"):
            return b'{"id":"proj_fixture"}'
        return b""

    def test_the_mode_needs_a_digest_and_runs_one_github_turn_without_the_engine(self):
        with self.assertRaisesRegex(SystemExit, "SHA-256 digest"):
            check_claude.main(self.worker, "machine", "github", "not-a-digest")
        digest = "a" * 64
        check_claude.main(self.worker, "machine", "github", digest)
        self.turn.assert_called_once_with("proj_fixture", "github")
        flat = [" ".join(args) for args, _ in self.commands]
        self.assertFalse([c for c in flat if "bb-engine" in c or "context" in c])
        self.assertIn(("docker", "exec", "-i", "-u", "box", self.worker, "sh", "-c", 'cat > "$1"', "sh",
                       check_claude.PROJECT + "/github-digest"), [args for args, data in self.commands if data == digest.encode()])
        self.assertTrue([1 for args, _ in self.commands if args[-1].endswith("claude_github.py") or "claude_github.py" in args[-1]])
        self.assertTrue(any("rm" in args and args[-1] == check_claude.PROJECT for args, _ in self.commands))


class FakeGuest:
    """Just enough of the guest to exercise the suite: a worker login, a controller copy and a plugin."""

    def __init__(self, *, leak=False, stale=False, rewrites=False, plugin="ok"):
        self.events = []
        self.argv = []      # every command line the suite issued
        self.worker_login = self.controller_login = None
        self.leak, self.stale, self.rewrites, self.plugin = leak, stale, rewrites, plugin
        self.stamp_number = 5
        self.claude = []

    def worker(self):
        return "w" * 64

    def deploy(self, revision, action="deploy", **options):
        self.events.append(("deploy", action))
        self.argv.append(f"deploy {action} {revision}")
        if action == "deploy":
            if not (self.stale and self.controller_login):
                self.controller_login = self.worker_login
            if self.rewrites:
                self.stamp_number += 1
        state = ("missing login" if self.worker_login is None
                 else "match" if self.controller_login == self.worker_login else "differs")
        out = f"controller login: {state}\n" + (f"debug {self.worker_login}\n" if self.leak else "")
        return done(0, out)

    def claude_github(self, revision, token_digest):
        self.events.append(("claude", token_digest))
        self.argv.append(f"claude {revision} {token_digest}")
        self.claude.append(token_digest)

    def ssh(self, command, data=b"", *, capture=False, check=True, interactive=False):
        self.argv.append(command)
        if "hosts.yml" in command and "cat >" in command:
            self.worker_login = re.search(r"oauth_token: (\S+)", data.decode())[1]
            self.events.append(("sign-in", ""))
        elif "rm -f" in command and "hosts.yml" in command:
            self.worker_login = None
            self.events.append(("sign-out", ""))
        elif "gh auth token" in command:
            login = self.worker_login if "-u box" in command else self.controller_login
            if login is None:
                return done(1, "", "no oauth token found for github.com\n")
            return done(0, login + "\n")
        elif "gh --version" in command:
            return done(0, "gh version 2.106.1 (2026-01-01)\nhttps://github.com/cli/cli\n")
        elif "stat -c" in command:
            return done(0, "missing\n" if self.controller_login is None
                        else f"{self.stamp_number} 7 {github_suite.digest(self.controller_login)}  -\n")
        elif command.startswith("docker logs"):
            return done(0, "")
        elif "plugin search" in command:
            return done(0, json.dumps([{"pluginId": "github"}]))
        elif "plugin list" in command:
            detail = "GitHub CLI not found" if self.plugin == "missing" else None
            return done(0, json.dumps({"plugins": [{"id": "github", "status": "running", "statusDetail": detail}]}))
        return done()


REVISION = "a" * 40


class GithubSuiteTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(github_suite.time, "sleep"))
        self.issued = []

        def issue():
            login = "gho_vmsynthetic" + str(len(self.issued)).rjust(32, "0")
            self.issued.append(login)
            return login
        self.enterContext(patch.object(github_suite, "synthetic_login", issue))

    def suite(self, **options):
        self.guest = FakeGuest(**options)
        return github_suite.GithubChecks(self.guest, REVISION)

    def test_a_full_pass_runs_in_order_and_tests_the_sandbox_with_the_first_login(self):
        checks = self.suite()
        checks.run()
        events = self.guest.events
        self.assertEqual(events[0], ("deploy", "status"))  # signed out first
        self.assertLess(events.index(("sign-in", "")), events.index(("deploy", "deploy")))
        self.assertEqual(self.guest.claude, [github_suite.digest(self.issued[0])])
        # The sandbox check follows the repeat deployment and precedes the rotation.
        deploys = [i for i, e in enumerate(events) if e == ("deploy", "deploy")]
        claude = events.index(("claude", github_suite.digest(self.issued[0])))
        self.assertLess(deploys[1], claude)
        self.assertLess(claude, deploys[2])
        self.assertEqual(len(self.issued), 3)
        self.assertEqual(events.count(("sign-out", "")), 1)

    def test_finish_removes_the_login_and_the_controller_copy(self):
        checks = self.suite()
        checks.run()
        checks.survives(REVISION)
        checks.finish(REVISION)
        self.assertIsNone(self.guest.worker_login)
        self.assertIsNone(self.guest.controller_login)
        self.assertEqual(self.guest.events[-2:], [("sign-out", ""), ("deploy", "deploy")])

    def test_logins_only_travel_on_stdin_and_never_on_a_command_line(self):
        checks = self.suite()
        checks.run()
        self.assertEqual(len(self.issued), 3)
        for login in self.issued:
            self.assertFalse([a for a in self.guest.argv if login in a], "A synthetic login reached a command line")
        self.assertRegex(github_suite.secrets.token_hex(16), "[0-9a-f]{32}")

    def test_a_login_in_deployment_output_fails_the_suite(self):
        with self.assertRaisesRegex(SystemExit, "reached deployment output or a log"):
            self.suite(leak=True).run()

    def test_a_controller_that_keeps_the_old_login_fails_the_suite(self):
        with self.assertRaises(SystemExit):
            self.suite(stale=True).run()

    def test_a_repeat_deployment_that_rewrites_the_controller_file_fails(self):
        with self.assertRaisesRegex(SystemExit, "repeat deployment rewrote"):
            self.suite(rewrites=True).run()

    def test_the_plugin_must_not_report_the_cli_missing(self):
        with self.assertRaisesRegex(SystemExit, "still reports the GitHub CLI as missing"):
            self.suite(plugin="missing").run()

    def test_survival_needs_an_unchanged_controller_file(self):
        checks = self.suite()
        checks.run()
        checks.survives(REVISION)
        self.guest.stamp_number += 1  # something wrote the file again
        with self.assertRaisesRegex(SystemExit, "login file was rewritten"):
            checks.survives(REVISION)

    def test_the_sign_out_message_matches_the_deployer(self):
        self.assertEqual(github_login.SIGNED_OUT, "no oauth token found")


class GithubWiringTests(unittest.TestCase):
    def test_the_full_suite_runs_the_checks_and_survives_recovery_and_cold_boot(self):
        source = (run.HERE / "run.py").read_text()
        self.assertEqual(source.count("github_suite.github_checks("), 1)
        self.assertEqual(source.count("login.survives(upgraded)"), 2)
        self.assertEqual(source.count("login.finish(upgraded)"), 1)
        self.assertLess(source.index("github_suite.github_checks("), source.index("login.survives(upgraded)"))
        self.assertLess(source.rindex("login.survives(upgraded)"), source.index("login.finish(upgraded)"))
        fast = source[source.index("def lifecycle("):source.index("class WorkerState")]
        self.assertNotIn("github_suite", fast)
