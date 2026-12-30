"""Offline BB 0.52 controller convergence and managed-file checks."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import controller


ROOT = Path(__file__).resolve().parents[1]
URL = "http://bb.local:38886"
SOURCE = "builtin:browser-automation"
LAUNCHER = "/usr/local/bin/claude-bb"
NOTE = "Managed by bb-docker. Expected value: " + LAUNCHER


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.version = json.loads((ROOT / "controller/package.json").read_text())["dependencies"]["bb-app"].encode() + b"\n"
        self.settings = {"machineServerUrl": None, "telemetryEnabled": False,
                         "idleProviderSessionTimeoutMinutes": 30}
        self.concurrency = {
            "globalLimit": 6,
            "hostOverrides": [{"hostId": "host_fixture", "limit": 6}],
            "hosts": [{"id": "host_fixture", "automaticLimit": 2,
                       "effectiveLimit": 6, "override": 6}],
        }
        self.plugins = [{"id": "owner-plugin", "source": "owner source", "enabled": False}]
        self.variables = [{"name": "OWNER_TOKEN", "secret": True, "value": None, "note": None}]
        self.agent_drift = True
        self.writes = []
        self.keep_url = False
        self.add_foreign_env_on_install = False
        execution = patch.object(controller, "_exec", side_effect=self.execute)
        execution.start()
        self.addCleanup(execution.stop)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_browser_routes_are_explicit_and_untrusted_pages_require_sandbox(self):
        guidance = " ".join((ROOT / "config/worker-agents.md").read_text().split())
        self.assertIn("default to the stock headless backend", guidance)
        self.assertIn("without an explicit machine", guidance)
        self.assertIn("`.thread.environment.hostId` from `bb status --json`", guidance)
        self.assertIn("If BB cannot identify the host, ask the user to select a machine", guidance)
        self.assertIn("--backend local --headless --machine <host-id>", guidance)
        self.assertIn("--backend desktop --machine <host-id> --desktop <instance-id>", guidance)
        self.assertIn("Keep any explicitly requested browser mode or machine", guidance)
        self.assertIn("--no-sandbox", guidance)
        self.assertIn("For untrusted pages use a verified sandboxed browser", guidance)

    def execute(self, label, *args, data=None, user=None, capture=True, **kwargs):
        if args == ("bb", "--version"):
            return self.version
        if args == ("bb", "settings", "show", "--json"):
            return json.dumps({"generalSettings": self.settings}).encode()
        if args == ("bb", "concurrency-limit", "status", "--json"):
            return json.dumps(self.concurrency).encode()
        if args == ("bb", "plugin", "list", "--json"):
            return json.dumps({"plugins": self.plugins}).encode()
        if args == ("bb", "machine", "env", "list", "--json"):
            return json.dumps({"variables": self.variables}).encode()
        if args[:2] == ("node", "-e"):
            self.assertEqual(user, "node")
            self.assertEqual(args[-1], "/home/node/.bb")
            self.assertIn(b"OpenSpec", data)
            output = b"changed" if self.agent_drift else b"current"
            if args[3] == "apply":
                self.writes.append("AGENTS.md")
                self.agent_drift = False
            return output

        self.assertFalse(capture)
        self.writes.append(args)
        if args == ("bb", "settings", "general", "machineServerUrl", URL):
            if not self.keep_url:
                self.settings["machineServerUrl"] = URL
        elif args == ("bb", "settings", "general", "idleProviderSessionTimeoutMinutes", "10"):
            self.settings["idleProviderSessionTimeoutMinutes"] = 10
        elif args[:3] == ("bb", "concurrency-limit", "global"):
            self.concurrency["globalLimit"] = int(args[3])
        elif args[:3] == ("bb", "concurrency-limit", "host"):
            host_id, value = args[3:]
            limit = None if value == "auto" else int(value)
            overrides = self.concurrency["hostOverrides"]
            overrides[:] = [row for row in overrides if row["hostId"] != host_id]
            if limit is not None:
                overrides.append({"hostId": host_id, "limit": limit})
            for host in self.concurrency["hosts"]:
                if host["id"] == host_id:
                    host["override"] = limit
                    host["effectiveLimit"] = limit if limit is not None else host["automaticLimit"]
        elif args == ("bb", "plugin", "install", SOURCE, "--yes"):
            self.plugins.append({"id": "browser-automation", "source": SOURCE, "enabled": False})
            if self.add_foreign_env_on_install:
                self.variables.append({"name": controller.ENV_KEY, "secret": True,
                                       "value": None, "note": None})
        elif args == ("bb", "plugin", "enable", "browser-automation"):
            self.plugins[-1].update(enabled=True, status="running")
        elif args == ("bb", "machine", "env", "set", controller.ENV_KEY, "--note", NOTE):
            self.assertEqual(data, LAUNCHER.encode())
            self.variables.append({"name": controller.ENV_KEY, "secret": True,
                                   "value": None, "note": NOTE})
        else:
            self.fail(f"Unexpected command: {label}")
        return b""

    def converge(self, **kwargs):
        return controller.converge(ROOT, machine_id="host_fixture", **kwargs)

    def test_plan_apply_and_repeat(self):
        self.assertTrue(self.converge())
        self.assertEqual(self.writes, [])
        with self.assertRaisesRegex(RuntimeError, r"drift.*machineServerUrl.*AGENTS.md"):
            self.converge(status=True)
        self.assertTrue(self.converge(apply=True))
        self.assertEqual(len(self.writes), 8)
        self.assertFalse(self.converge(apply=True))
        self.assertFalse(self.converge(status=True))
        self.assertEqual(len(self.writes), 8)
        self.assertEqual(self.settings["idleProviderSessionTimeoutMinutes"], 10)
        self.assertEqual(self.concurrency["globalLimit"], 4)
        self.assertEqual(self.concurrency["hostOverrides"], [{"hostId": "host_fixture", "limit": 4}])
        self.assertEqual(self.plugins[0]["id"], "owner-plugin")
        self.assertEqual(self.variables[0]["name"], "OWNER_TOKEN")
        self.assertFalse(self.settings["telemetryEnabled"])
        self.assertIn("BB masks BB_CLAUDE_CODE_EXECUTABLE", self.output.getvalue())
        self.assertNotIn("OWNER_TOKEN", self.output.getvalue())

    def test_owned_general_setting_drift_is_repaired(self):
        controller.converge(ROOT, apply=True)
        self.settings["machineServerUrl"] = "http://bb.local:38887"
        self.writes.clear()
        self.assertTrue(controller.converge(ROOT))
        self.assertEqual(self.writes, [])
        self.assertTrue(controller.converge(ROOT, apply=True))
        self.assertEqual(self.writes, [("bb", "settings", "general", "machineServerUrl", URL)])

    def test_upgrade_preview_cannot_authorize_writes(self):
        self.version = b"0.52.0\n"
        self.assertTrue(controller.converge(ROOT, expected_version="0.52.0"))
        with self.assertRaisesRegex(RuntimeError, "read-only"):
            controller.converge(ROOT, apply=True, expected_version="0.52.0")
        with self.assertRaisesRegex(RuntimeError, "requires BB"):
            controller.converge(ROOT, apply=True)
        self.assertEqual(self.writes, [])

    def test_incompatible_package_blocks_all_writes(self):
        self.version = b"0.51.0\n"
        with self.assertRaisesRegex(RuntimeError, "requires BB"):
            controller.converge(ROOT, apply=True)
        self.assertEqual(self.writes, [])

    def test_enabled_plugin_must_be_running(self):
        self.plugins.append({"id": "browser-automation", "source": SOURCE,
                             "enabled": True, "status": "error"})
        with self.assertRaisesRegex(RuntimeError, "not running"):
            controller.converge(ROOT, status=True)
        self.assertEqual(self.writes, [])

    def test_optional_plugins_can_change_without_reconciliation(self):
        self.converge(apply=True)
        self.writes.clear()
        required = [p for p in self.plugins if p["id"] == "browser-automation"]
        for optional in ([], [{"id": "bb-sidebar", "source": "personal", "version": "1.0.0",
                                "enabled": True, "status": "running"}],
                         [{"id": "bb-sidebar", "source": "personal", "version": "2.0.0",
                           "enabled": False, "status": "disabled"}]):
            self.plugins = optional + required
            self.assertFalse(self.converge())
            self.assertFalse(self.converge(status=True))
            self.assertFalse(self.converge(apply=True))
            self.assertEqual(self.writes, [])
        self.plugins = []
        with self.assertRaisesRegex(RuntimeError, "drift.*browser-automation"):
            self.converge(status=True)

    def test_foreign_plugin_source_blocks_all_writes(self):
        self.plugins.append({"id": "browser-automation", "source": "private source", "enabled": True})
        with self.assertRaisesRegex(RuntimeError, "unmanaged source") as error:
            controller.converge(ROOT, apply=True)
        self.assertNotIn("private source", str(error.exception))
        self.assertEqual(self.writes, [])

    def test_unmarked_masked_variable_blocks_all_writes(self):
        self.variables.append({"name": controller.ENV_KEY, "secret": True, "value": None, "note": None})
        with self.assertRaisesRegex(RuntimeError, "masked and has no matching"):
            controller.converge(ROOT, apply=True)
        self.assertEqual(self.writes, [])

    def test_failed_write_verification(self):
        self.keep_url = True
        with self.assertRaisesRegex(RuntimeError, "verification failed: machineServerUrl"):
            controller.converge(ROOT, apply=True)

    def test_environment_is_rechecked_after_plugin_install(self):
        self.add_foreign_env_on_install = True
        with self.assertRaisesRegex(RuntimeError, "masked and has no matching"):
            controller.converge(ROOT, apply=True)
        self.assertEqual(self.writes, [
            ("bb", "settings", "general", "machineServerUrl", URL),
            ("bb", "settings", "general", "idleProviderSessionTimeoutMinutes", "10"),
            ("bb", "plugin", "install", SOURCE, "--yes"),
            ("bb", "plugin", "enable", "browser-automation"),
        ])

    def test_new_worker_gets_override_after_enrollment(self):
        self.concurrency = {"globalLimit": None, "hostOverrides": [], "hosts": []}
        controller.converge(ROOT, apply=True)
        self.assertEqual(self.concurrency["globalLimit"], 4)
        self.assertEqual(self.concurrency["hostOverrides"], [])
        self.writes.clear()
        worker = {"id": "host_new", "automaticLimit": 2, "effectiveLimit": 2, "override": None}
        self.concurrency["hosts"].append(worker)
        self.assertTrue(controller.converge(ROOT, machine_id=worker["id"]))
        with self.assertRaisesRegex(RuntimeError, "drift.*concurrency-host:host_new"):
            controller.converge(ROOT, machine_id=worker["id"], status=True)
        self.assertEqual(self.writes, [])
        self.assertTrue(controller.converge(ROOT, machine_id=worker["id"], apply=True))
        self.assertEqual(worker["effectiveLimit"], 4)
        self.assertFalse(controller.converge(ROOT, machine_id=worker["id"], status=True))
        self.assertFalse(controller.converge(ROOT, machine_id=worker["id"]))
        self.assertFalse(controller.converge(ROOT, machine_id=worker["id"], apply=True))
        self.assertEqual(self.writes, [("bb", "concurrency-limit", "host", "host_new", "4")])

    def test_unrelated_overrides_are_not_drift(self):
        self.converge(apply=True)
        self.writes.clear()
        self.concurrency["hostOverrides"].append({"hostId": "host_other", "limit": 1})
        self.concurrency["hosts"].append(
            {"id": "host_other", "automaticLimit": 8, "effectiveLimit": 1, "override": 1})
        self.assertFalse(self.converge())
        self.assertFalse(self.converge(status=True))
        self.assertFalse(self.converge(apply=True))
        self.assertEqual(self.writes, [])

    def test_worker_repair_preserves_unrelated_overrides(self):
        self.concurrency["hostOverrides"].append({"hostId": "host_offline", "limit": 2})
        self.converge(apply=True)
        self.assertCountEqual(self.concurrency["hostOverrides"], [
            {"hostId": "host_fixture", "limit": 4},
            {"hostId": "host_offline", "limit": 2},
        ])
        self.assertFalse(self.converge(status=True))

    def test_idle_timeout_drift_is_repaired_independently(self):
        self.converge(apply=True)
        self.writes.clear()
        self.settings["idleProviderSessionTimeoutMinutes"] = 30
        with self.assertRaisesRegex(RuntimeError, r"drift.*idleProviderSessionTimeoutMinutes"):
            self.converge(status=True)
        self.assertTrue(self.converge(apply=True))
        self.assertEqual(self.writes, [
            ("bb", "settings", "general", "idleProviderSessionTimeoutMinutes", "10"),
        ])
        self.assertFalse(self.converge(status=True))

    def test_global_drift_does_not_rewrite_worker(self):
        self.converge(apply=True)
        self.writes.clear()
        self.concurrency["globalLimit"] = 1
        self.assertTrue(self.converge())
        self.assertTrue(self.converge(apply=True))
        self.assertEqual(self.writes, [("bb", "concurrency-limit", "global", "4")])
        self.assertFalse(self.converge(status=True))

    def test_matching_override_but_wrong_effective_limit_fails_verification(self):
        self.converge(apply=True)
        self.writes.clear()
        self.concurrency["hosts"][0]["effectiveLimit"] = 2
        with self.assertRaisesRegex(RuntimeError, "effective worker limit"):
            self.converge(status=True)
        self.assertEqual(self.writes, [])

    def test_malformed_concurrency_status_blocks_writes(self):
        for value in (
            {"globalLimit": "1", "hostOverrides": [], "hosts": []},
            {"globalLimit": 0, "hostOverrides": [], "hosts": []},
            {"globalLimit": 1, "hostOverrides": [{"limit": 1}], "hosts": []},
            {"globalLimit": 1, "hostOverrides": [], "hosts": [{"automaticLimit": 2}]},
            {"globalLimit": 1, "hostOverrides": [], "hosts": [
                {"automaticLimit": 2, "effectiveLimit": 2, "override": "2"}]},
        ):
            with self.subTest(value=value):
                self.concurrency = value
                with self.assertRaisesRegex(RuntimeError, "concurrency"):
                    self.converge(apply=True)
                self.assertEqual(self.writes, [])

    def test_invalid_controller_configuration_is_rejected_before_writes(self):
        base = json.loads((ROOT / "config/controller.json").read_text())
        cases = []
        for key, value in (("idleProviderSessionTimeoutMinutes", "10"),
                           ("idleProviderSessionTimeoutMinutes", 15),
                           ("idleProviderSessionTimeoutMinutes", True),
                           ("idleProviderSessionTimeoutMinutes", 0.5)):
            config = json.loads(json.dumps(base))
            config["generalSettings"][key] = value
            cases.append(config)
        config = json.loads(json.dumps(base))
        del config["generalSettings"]["idleProviderSessionTimeoutMinutes"]
        cases.append(config)
        for value in (0, -1, "1", True, 1.0):
            config = json.loads(json.dumps(base))
            config["concurrency"]["global"] = value
            cases.append(config)
        config = json.loads(json.dumps(base))
        config["concurrency"]["hosts"] = {"host_fixture": 2}
        cases.append(config)
        config = json.loads(json.dumps(base))
        config["unknown"] = True
        cases.append(config)
        config = json.loads(json.dumps(base))
        config["generalSettings"]["unknown"] = True
        cases.append(config)
        config = json.loads(json.dumps(base))
        config["machineEnvironment"]["unknown"] = "x"
        cases.append(config)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "config").mkdir()
            shutil.copyfile(ROOT / "config/worker-agents.md", src / "config/worker-agents.md")
            for config in cases:
                with self.subTest(config=config):
                    (src / "config/controller.json").write_text(json.dumps(config))
                    with self.assertRaisesRegex(RuntimeError, "Invalid controller"):
                        controller._desired(src)
        # Allowed idle values are accepted.
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "config").mkdir()
            shutil.copyfile(ROOT / "config/worker-agents.md", src / "config/worker-agents.md")
            for value in controller.IDLE_VALUES:
                config = json.loads(json.dumps(base))
                config["generalSettings"]["idleProviderSessionTimeoutMinutes"] = value
                (src / "config/controller.json").write_text(json.dumps(config))
                controller._desired(src)


@unittest.skipUnless(shutil.which("node"), "Node is required for the container file helper")
class AgentsFileTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.file = self.directory / "AGENTS.md"

    def execute(self, mode, body=b"Worker instructions\n"):
        script = controller.AGENTS_SCRIPT
        if not Path("/proc/self/fd").is_dir():
            # macOS lacks Linux's directory anchor. The VM exercises that path.
            script = script.replace('"/proc/self/fd/" + dirfd', 'dir')
        return subprocess.run(
            ["node", "-e", script, mode, controller.BEGIN, controller.END,
             str(controller.MAX_INSTRUCTIONS), str(self.directory)],
            input=body, capture_output=True, timeout=10,
            env=dict(os.environ, BB_DATA_DIR=str(self.directory)),
        )

    def test_insert_replace_and_preserve_owner_bytes_and_mode(self):
        owner = b"\xef\xbb\xbfOwner instructions\r\n"
        self.file.write_bytes(owner)
        self.file.chmod(0o640)
        self.assertEqual(self.execute("check").stdout, b"changed")
        self.assertEqual(self.file.read_bytes(), owner)
        self.assertEqual(self.execute("apply").stdout, b"changed")
        self.assertEqual(self.execute("apply").stdout, b"current")
        suffix = b"Owner tail without newline"
        with self.file.open("ab") as stream:
            stream.write(suffix)
        self.assertEqual(self.execute("apply", b"Revised\n").stdout, b"changed")
        expected = f"{controller.BEGIN}\nRevised\n{controller.END}\n".encode()
        self.assertEqual(self.file.read_bytes(), owner + expected + suffix)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o640)

    def test_unsafe_files_and_ambiguous_markers_are_rejected(self):
        other = self.directory / "owner.md"
        other.write_bytes(b"Owner content")
        self.file.symlink_to(other)
        self.assertNotEqual(self.execute("apply").returncode, 0)
        self.assertTrue(self.file.is_symlink())
        self.assertEqual(other.read_bytes(), b"Owner content")
        self.file.unlink()
        partial = (controller.BEGIN + "\n").encode()
        self.file.write_bytes(partial)
        self.assertNotEqual(self.execute("apply").returncode, 0)
        self.assertEqual(self.file.read_bytes(), partial)

    def test_new_file_is_private(self):
        self.assertEqual(self.execute("apply").stdout, b"changed")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)


class CommandTests(unittest.TestCase):
    def test_errors_and_oversized_output_are_bounded(self):
        start = subprocess.Popen

        def fake_docker(argv, **kwargs):
            return start([sys.executable, "-c", argv[-1]], **kwargs)

        with patch.object(controller.subprocess, "Popen", side_effect=fake_docker):
            with self.assertRaisesRegex(RuntimeError, r"read failed \(exit 7\)") as error:
                controller._exec("read", "import sys; sys.stderr.write('private'); sys.exit(7)")
            self.assertNotIn("private", str(error.exception))
            with patch.object(controller, "MAX_OUTPUT", 8):
                with self.assertRaisesRegex(RuntimeError, "output exceeds limit"):
                    controller._exec("read", "print('x' * 8192)")
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                controller._exec("read", "import time; time.sleep(10)", timeout=0.1)


if __name__ == "__main__":
    unittest.main()
