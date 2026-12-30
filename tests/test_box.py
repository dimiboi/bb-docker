"""Exercise BB Box deployment against the pinned CLI response shapes."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import box, box_pin


ROOT = Path(__file__).resolve().parents[1]
PIN = box_pin.read(ROOT / box_pin.PIN_FILE)
OLD = "1" * 64
NEW = "2" * 64
BOX_ID = "bx-fixture"
MACHINE = "host_fixture"
VOLUME = f"bbbox-{BOX_ID}-home"
OLD_IMAGE = "sha256:" + "a" * 64
IMAGE = "sha256:" + "b" * 64
TAG = "fixture/worker:2"
NAME = "dev-box"
INSTALL = "install-fixture"
SECRET = "private-cli-output"
SECCOMP = {"defaultAction": "SCMP_ACT_ERRNO",
           "syscalls": [{"names": ["read"], "action": "SCMP_ACT_ALLOW"}]}


class Fixture:
    def __init__(self, desired):
        self.plugin = "running"
        self.pin = box.SOURCE
        self.resolved = box.SOURCE
        self.version = PIN["version"]
        self.stored_version = self.version
        self.duplicate_plugin = False
        self.config = dict(deepcopy(desired), revision=8)
        self.config["backends"][0]["fields"]["linux-image"] = TAG
        self.container = OLD
        self.image = OLD_IMAGE
        self.machine = MACHINE
        self.display_name = NAME
        self.running = True
        self.mounted = True
        self.connected = True
        self.install = INSTALL
        self.install_reply = {"installId": INSTALL}
        self.volume_install = INSTALL
        self.volume_box = BOX_ID
        self.volume_options = None
        self.home_label = "true"
        self.worker_box = BOX_ID
        self.home_mount = {"Destination": "/home/box", "Type": "volume", "Name": VOLUME, "RW": True}
        self.actions = []
        self.reads = []
        self.bad_rebuild = False
        self.fail_rebuild = False
        self.change_machine = False
        self.config_race = False
        self.tag_image = IMAGE
        self.tag = TAG
        self.reconnect_after = 0
        self.orphan = False
        self.rebuilt_from = None
        self.options = []
        self.replacement_options = []
        self.host_config = {"Privileged": False}
        self.replacement_mounts = None
        self.rebuild_image = IMAGE
        self.extra_mounts = []
        self.apparmor = "bb-box-nested-v1"
        preset = desired["kinds"]["linux"]["presets"]["small"]
        self.cores = preset["cores"]
        self.memory_gib = preset["memoryMiB"] // 1024
        self.resize_fail = False
        self.resize_wrong_size = False
        self.resize_calls = []
        self.rebuild_resets_size = None
        self.create_wrong_size = False

    def run(self, args, **kwargs):
        raw = self.dispatch(args, kwargs.get("input"))
        if isinstance(raw, subprocess.CompletedProcess):
            return raw
        return subprocess.CompletedProcess(args, 0, raw if isinstance(raw, str) else json.dumps(raw),
                                           SECRET)

    def dispatch(self, args, payload):
        if args[:2] == ("docker", "ps"):
            self.reads.append("containers")
            return self.container or ""
        if args[:2] == ("docker", "inspect"):
            self.reads.append("container")
            assert args[2] == self.container
            return [{
                "Id": self.container,
                "Name": f"/bbbox-{BOX_ID}",
                "Image": self.image,
                "AppArmorProfile": self.apparmor,
                "HostConfig": dict(self.host_config, SecurityOpt=self.options),
                "State": {"Running": self.running, "Status": "running" if self.running else "exited"},
                "NetworkSettings": {"Networks": {"bb_default": {}}},
                "Config": {"Labels": {"bbbox.box": self.worker_box, "bbbox.kind": "linux",
                                      "bbbox.backend": "docker", "bbbox.install": self.install,
                                      "bbbox.name": NAME, "bbbox.rebuild-from": self.rebuilt_from}},
                "Mounts": self.extra_mounts + ([self.home_mount] if self.mounted else []),
            }]
        if args[:3] == ("docker", "volume", "inspect"):
            self.reads.append("volume")
            assert args[3] == VOLUME
            return [{"Name": VOLUME, "Driver": "local", "Options": self.volume_options,
                     "Labels": {"bbbox.box": self.volume_box, "bbbox.home": self.home_label,
                                               "bbbox.install": self.volume_install}}]
        if args[:3] == ("docker", "image", "inspect"):
            self.reads.append("image")
            assert args[3:] == ("--format", "{{.Id}}", self.tag)
            return self.tag_image
        if args[:6] == ("docker", "exec", "-i", "bb", "sh", "-c"):
            self.actions.append("config")
            assert 'bb box config check "$file"' in args[6]
            assert args[6].index("config check") < args[6].index("config apply")
            assert "--replace" not in args[6]
            draft = json.loads(payload)
            assert draft["revision"] == self.config["revision"]
            if self.config_race:
                self.config["revision"] += 1
                return subprocess.CompletedProcess(args, 1, SECRET, SECRET)
            self.config = dict(draft, revision=draft["revision"] + 1)
            return ""
        if args[:7] == ("docker", "exec", "bb", "bb", "box", "machines", "resize"):
            cli = args[4:]
            self.reads.append(cli)
            if "--json" in cli or "--restart" in cli or "--force" in cli:
                return subprocess.CompletedProcess(args, 1, SECRET, SECRET)
            assert cli == ("box", "machines", "resize", BOX_ID,
                           "--cores", "2", "--memory-gib", "3"), args
            self.resize_calls.append(cli)
            self.actions.append("resize")
            if self.resize_fail:
                return subprocess.CompletedProcess(args, 1, SECRET, SECRET)
            if not self.resize_wrong_size:
                self.cores, self.memory_gib = 2, 3
            return "Resized"
        assert args[:4] == ("docker", "exec", "bb", "bb") and args[-1] == "--json", args
        cli = args[4:-1]
        self.reads.append(cli)
        if cli == ("plugin", "list"):
            rows = [] if self.plugin == "missing" else [
                {"id": "bb-box", "enabled": self.plugin != "disabled", "status": self.plugin,
                 "source": self.pin, "version": self.version},
            ]
            return {"plugins": rows * (2 if self.duplicate_plugin else 1)}
        if cli == ("plugin", "source", "bb-box"):
            return {"requested": self.pin, "resolved": self.resolved, "version": self.stored_version}
        if cli == ("plugin", "install", "--yes", box.SOURCE):
            self.actions.append("install")
            self.plugin = "needs-configuration"
            return {"ok": True}
        if cli == ("plugin", "enable", "bb-box"):
            self.actions.append("enable")
            self.plugin = "running"
            return {"ok": True}
        if cli == ("plugin", "reload", "bb-box"):
            self.actions.append("reload")
            self.plugin = "running" if self.config["backends"] else "needs-configuration"
            return {"ok": True}
        if cli == ("box", "config", "show"):
            return self.config
        if cli == ("box", "install-id"):
            return self.install_reply
        if cli == ("machine", "list"):
            if not self.machine:
                return []
            connected = self.connected
            if self.reconnect_after:
                self.reconnect_after -= 1
                connected = False
            return [{"id": self.machine, "name": self.display_name, "machineProviderId": "bb-box",
                     "status": "connected" if connected else "disconnected"}]
        if cli == ("box", "machines"):
            return [self.record()] if self.container or self.orphan else []
        if cli == ("box", "machines", "add", "linux", "--on", "docker",
                   "--size", "small", "--name", NAME):
            self.actions.append("create")
            self.container, self.machine, self.image = NEW, MACHINE, IMAGE
            preset = self.config["kinds"]["linux"]["presets"][
                self.config["kinds"]["linux"]["default"]]
            self.cores = preset["cores"]
            self.memory_gib = preset["memoryMiB"] // 1024
            if self.create_wrong_size:
                self.memory_gib -= 1
            return self.record()
        if cli == ("box", "machines", "rebuild", BOX_ID):
            self.actions.append("rebuild")
            if self.fail_rebuild:
                return subprocess.CompletedProcess(args, 1, SECRET, SECRET)
            before = self.image
            self.rebuilt_from = self.container
            self.container = NEW if self.container != NEW else "4" * 64
            self.image = OLD_IMAGE if self.bad_rebuild else self.rebuild_image
            self.mounted = True
            self.options = self.replacement_options
            if self.replacement_mounts is not None:
                self.host_config["Mounts"] = self.replacement_mounts
            self.reconnect_after = 1
            if self.rebuild_resets_size is not None:
                self.memory_gib = self.rebuild_resets_size
            if self.change_machine:
                self.machine = "host_replacement"
            return {"ok": True, "home": True, "box": {"id": BOX_ID, "name": NAME},
                    "image": {"from": before, "to": self.rebuild_image}}
        if cli == ("box", "start", BOX_ID, "--machine"):
            self.actions.append("start")
            self.running = True
            self.connected = True
            return self.record()
        raise AssertionError(args)

    def record(self):
        return {"id": BOX_ID, "name": NAME, "kind": "linux", "provider": "Docker",
                "state": "ready" if self.running else "stopped",
                "sizeNow": {"cores": self.cores, "memoryGiB": self.memory_gib},
                "enrol": {"hostId": self.machine, "state": "enrolled"}}


class BoxTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.src = Path(sandbox.name)
        path = self.src / "config" / "box.json"
        path.parent.mkdir()
        desired = json.loads((ROOT / "docs" / "box.example.json").read_text())
        path.write_text(json.dumps(desired))
        self.fixture = Fixture(desired)
        command = patch.object(box.subprocess, "run", self.fixture.run)
        command.start()
        self.addCleanup(command.stop)
        sleep = patch.object(box.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        self.output = StringIO()
        capturing = redirect_stdout(self.output)
        capturing.__enter__()
        self.addCleanup(capturing.__exit__, None, None, None)

    def test_manual_install_example_enables_home_volume(self):
        desired = json.loads((self.src / "config" / "box.json").read_text())
        self.assertIs(desired["backends"][0]["fields"]["home-volume"], True)

    def converge(self, *, apply=False, image_id=IMAGE, status=False, reserve=None,
                 recovering=False, saved=MACHINE, expected_seccomp=None, fresh=None):
        worker = self.fixture.container
        return box.converge(self.src, TAG, image_id, worker, BOX_ID if worker else "",
                            saved if worker else "", apply=apply, status=status,
                            reserve=reserve, recovering=recovering,
                            expected_seccomp=expected_seccomp, pin=PIN,
                            fresh=not worker if fresh is None else fresh)

    def assert_blocked(self, pattern, **kwargs):
        with self.assertRaisesRegex(RuntimeError, pattern) as error:
            self.converge(**kwargs)
        self.assertNotIn(SECRET, str(error.exception) + self.output.getvalue())

    def test_create_and_then_apply_same_release(self):
        fake = self.fixture
        fake.plugin = "missing"
        fake.config = {"schema": 1, "revision": 0, "backends": [], "kinds": {}, "general": {}}
        fake.container = fake.machine = None
        self.assertEqual(self.converge(apply=True, reserve=4608), (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["install", "config", "reload", "create"])
        self.assertEqual(fake.config["backends"][0]["fields"]["reserve-memory-mib"], 4608)
        self.assertEqual(fake.config["backends"][0]["fields"]["linux-image"], TAG)
        self.assertEqual(self.converge(apply=True, reserve=4608), (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["install", "config", "reload", "create"])
        self.assertEqual(self.converge(status=True, reserve=4608), (NEW, BOX_ID, MACHINE))

    def test_plan_and_status_are_read_only(self):
        fake = self.fixture
        fake.plugin = "missing"
        fake.container = fake.machine = None
        self.assertEqual(self.converge(image_id=None), (None, "", ""))
        self.assertIn("Would register bundled BB Box plugin", self.output.getvalue())
        self.assertIn("Would create the dev-box BB machine", self.output.getvalue())
        self.assert_blocked("BB Box drift", status=True)
        self.assertEqual(fake.actions, [])
        self.assertNotIn("image", fake.reads)

    def test_existing_worker_refuses_unconfigured_plugin(self):
        self.fixture.plugin = "needs-configuration"
        self.assert_blocked("not running", apply=True)
        self.assertEqual(self.fixture.actions, [])

    def test_creation_resumes_after_configuration_when_reload_was_interrupted(self):
        fake = self.fixture
        fake.plugin = "needs-configuration"
        fake.container = fake.machine = None
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["reload", "create"])

    def test_plan_existing_without_image_and_status_image_drift(self):
        self.assertEqual(self.converge(image_id=None, saved=""), (OLD, BOX_ID, MACHINE))
        self.assertIn("compare the BB Box worker image after the build", self.output.getvalue())
        self.assert_blocked("Rebuild the BB Box worker", status=True)
        self.assertEqual(self.fixture.actions, [])

    def test_seccomp_drift_rebuilds_an_up_to_date_image(self):
        fake = self.fixture
        fake.image = IMAGE
        fake.options = ["seccomp=" + json.dumps({"defaultAction": "SCMP_ACT_ALLOW"})]
        fake.replacement_options = ["seccomp=" + json.dumps(SECCOMP)]
        self.assertEqual(self.converge(image_id=None, expected_seccomp=SECCOMP),
                         (OLD, BOX_ID, MACHINE))
        self.assertIn("rebuild the BB Box worker to apply the expected seccomp policy",
                      self.output.getvalue())
        self.assert_blocked("seccomp", status=True, expected_seccomp=SECCOMP)
        self.assertEqual(fake.actions, [])
        self.assertEqual(self.converge(apply=True, expected_seccomp=SECCOMP),
                         (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["rebuild"])
        self.assertEqual(self.converge(status=True, expected_seccomp=SECCOMP), (NEW, BOX_ID, MACHINE))

    def test_seccomp_comparison_ignores_comments(self):
        fake = self.fixture
        fake.image = IMAGE
        profile = deepcopy(SECCOMP)
        profile["syscalls"][0]["comment"] = "Read fixture"
        fake.options = ["seccomp=" + json.dumps(SECCOMP)]
        self.assertEqual(self.converge(apply=True, expected_seccomp=profile), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, [])
        self.assertEqual(profile["syscalls"][0]["comment"], "Read fixture")

    def test_rejects_replacement_without_expected_seccomp(self):
        self.assert_blocked("seccomp does not match", apply=True, expected_seccomp=SECCOMP)
        self.assertEqual(self.fixture.actions, ["rebuild"])

    def test_unsafe_worker_privileges_refuse_changes(self):
        fake = self.fixture
        for override in ({"Privileged": True}, {"CapAdd": ["SYS_ADMIN"]}, {"PidMode": "host"}):
            with self.subTest(override=override):
                fake.host_config = dict({"Privileged": False}, **override)
                self.assert_blocked("unsafe Docker privileges", apply=True)
        fake.host_config = {"Privileged": False}
        fake.apparmor = "unconfined"
        self.assert_blocked("AppArmor profile", apply=True)
        self.assertEqual(fake.actions, [])

    def test_host_docker_socket_mount_refuses_changes(self):
        for mount in (
            {"Type": "bind", "Source": "/run/docker.sock", "Destination": "/tmp/engine.sock"},
            {"Type": "bind", "Source": "/var/run", "Destination": "/tmp/host-run"},
        ):
            with self.subTest(mount=mount):
                self.fixture.extra_mounts = [mount]
                self.assert_blocked("host Docker socket mount", apply=True)
        self.assertEqual(self.fixture.actions, [])

    def test_preview_requires_ready_connected_or_stopped_enrollment(self):
        fake = self.fixture
        fake.image = IMAGE
        self.assertEqual(self.converge(), (OLD, BOX_ID, MACHINE))
        fake.connected = False
        self.assert_blocked("existing BB machine")
        fake.running = False
        self.assertEqual(self.converge(recovering=True), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, [])

    def test_rebuild_preserves_config_and_waits_for_same_machine(self):
        fake = self.fixture
        config = fake.config
        config["general"] = {"files": [{"path": ".config/example", "content": {"set": True}}]}
        config["backends"].append({"id": "tart", "type": "tart", "enabled": False, "fields": {}})
        config["backends"][0]["fields"].update({"linux-image": "fixture/worker:1", "gpus": False})
        config["kinds"]["linux"]["presets"]["medium"] = {"cores": 4}
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["config", "rebuild"])
        self.assertEqual(fake.config["general"], config["general"])
        self.assertEqual(fake.config["backends"][1], config["backends"][1])
        self.assertIs(fake.config["backends"][0]["fields"]["gpus"], False)
        self.assertEqual(fake.config["kinds"]["linux"]["presets"]["medium"], {"cores": 4})
        self.sleep.assert_called_once_with(2)
        self.assertNotIn(".config/example", self.output.getvalue())

    def test_config_conflict_stops_before_rebuild(self):
        fake = self.fixture
        fake.config_race = True
        self.assert_blocked("revision-guarded", apply=True, reserve=4096)
        self.assertEqual(fake.actions, ["config"])
        self.assertEqual(fake.container, OLD)

    def test_nonlocal_docker_backend_refuses_writes(self):
        self.fixture.config["backends"][0]["fields"]["host"] = "ssh://example.invalid"
        self.assert_blocked("different Docker host", apply=True)
        self.assertEqual(self.fixture.actions, [])

    def test_incompatible_plugin_refuses_preview_and_apply_without_writes(self):
        fake = self.fixture
        for field, value, diagnostic in (
            ("duplicate_plugin", True, "identity is ambiguous"),
            ("pin", f"git:{box_pin.ORIGIN}@{PIN['commit']}", "differs from the bundled path"),
            ("pin", "path:/tmp/bb-box", "differs from the bundled path"),
            ("resolved", "path:/tmp/bb-box", "differs from the bundled path"),
            ("resolved", None, "differs from the bundled path"),
            ("version", "0.6.1", "Running BB Box version differs"),
            ("plugin", "missing", "registration is missing"),
            ("plugin", "disabled", "not running"),
        ):
            with self.subTest(field=field, value=value), patch.object(fake, field, value):
                self.assert_blocked(diagnostic)
                self.assert_blocked(diagnostic, apply=True)
                self.assertEqual(fake.actions, [])
                self.assertEqual(fake.container, OLD)

    def test_nonfresh_empty_worker_may_not_register(self):
        fake = self.fixture
        fake.container = fake.machine = None
        fake.plugin = "missing"
        self.assert_blocked("registration is missing", apply=True, fresh=False)
        self.assertEqual(fake.actions, [])

    def test_stale_registration_version_does_not_override_live_version(self):
        fake = self.fixture
        fake.stored_version = "0.6.1"
        fake.image = IMAGE
        self.assertEqual(self.converge(status=True), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, [])

    def test_conflicting_box_record_refuses_creation_before_config(self):
        fake = self.fixture
        fake.container = fake.machine = None
        fake.orphan = True
        self.assert_blocked("record already uses", apply=True, reserve=4608)
        self.assertEqual(fake.actions, [])

    def test_ordinary_rebuild_refuses_unmounted_home_even_with_volume(self):
        self.fixture.mounted = False
        self.assert_blocked("Preserve the original worker", apply=True)
        self.assertEqual(self.fixture.actions, [])

    def test_machine_rename_preserves_enrollment_during_rebuild(self):
        self.fixture.display_name = "renamed-by-owner"
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))
        self.assertEqual(self.converge(status=True), (NEW, BOX_ID, MACHINE))
        self.assert_blocked("machine ID changed", saved="other-machine")

    def test_recover_stopped_worker_requires_own_home_and_enrollment(self):
        fake = self.fixture
        fake.container, fake.image, fake.running, fake.connected = NEW, IMAGE, False, False
        self.assert_blocked("worker is stopped", apply=True)
        self.assert_blocked("machine ID changed", recovering=True, saved="other", apply=True)
        fake.mounted = False
        self.assert_blocked("home is in its container", recovering=True, apply=True)
        fake.mounted = True
        self.assertEqual(self.converge(recovering=True, apply=True), (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["start"])

    def test_installation_and_home_labels_gate_rebuild_and_recovery(self):
        fake = self.fixture
        cases = (
            ({"install": "foreign", "volume_install": "foreign"}, "does not belong"),
            ({"install_reply": {}}, "Invalid live BB Box installation ID"),
            ({"install_reply": {"installId": 42}}, "Invalid live BB Box installation ID"),
            ({"install_reply": {"installId": "invalid/path"}}, "Invalid live BB Box installation ID"),
            ({"install_reply": subprocess.CompletedProcess([], 1, SECRET, SECRET)}, "installation ID failed"),
            ({"worker_box": "other"}, "container identity"),
            ({"volume_box": "other"}, "ownership labels"),
            ({"home_label": "false"}, "ownership labels"),
            ({"machine": "other"}, "machine ID changed"),
        )
        for running in (True, False):
            fake.running = fake.connected = running
            fake.image = OLD_IMAGE if running else IMAGE
            for changes, error in cases:
                with self.subTest(running=running, changes=changes), patch.multiple(fake, **changes):
                    self.assert_blocked(error, apply=True, recovering=not running)
                    self.assertEqual(fake.actions, [])

    def test_only_an_uncovered_own_writable_home_volume_qualifies(self):
        fake = self.fixture
        for changes, error in (
            ({"mounted": False}, "home is in its container"),
            ({"extra_mounts": [fake.home_mount]}, "own writable BB Box volume"),
            ({"home_mount": dict(fake.home_mount, Type="bind")}, "own writable BB Box volume"),
            ({"home_mount": dict(fake.home_mount, RW=False)}, "own writable BB Box volume"),
            ({"home_mount": dict(fake.home_mount, Name="foreign-home")}, "own writable BB Box volume"),
            ({"extra_mounts": [{"Destination": "/home"}]}, "own writable BB Box volume"),
            ({"extra_mounts": [{"Destination": "/home/box/./cache"}]}, "own writable BB Box volume"),
            ({"host_config": dict(fake.host_config, Tmpfs={"/home/box/cache": ""})},
             "temporary filesystem overlaps"),
        ):
            with self.subTest(changes=changes), patch.multiple(fake, **changes):
                self.assert_blocked(error, apply=True)
                self.assertEqual(fake.actions, [])
        fake.extra_mounts = [{"Destination": "/home/box-tools"}]
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))

    def test_structured_mount_options_reject_a_home_subpath_before_start_or_rebuild(self):
        fake = self.fixture
        home = {"Target": "/home/box", "Type": "volume", "Source": VOLUME}
        sibling = {"Target": "/home/box-tools", "Type": "volume",
                   "VolumeOptions": {"Subpath": "tools"}}
        for running in (True, False):
            fake.running = fake.connected = running
            fake.image = OLD_IMAGE if running else IMAGE
            fake.host_config["Mounts"] = [dict(home, VolumeOptions={"Subpath": "alternate-home"}), sibling]
            with self.subTest(running=running):
                self.assert_blocked("home uses a subdirectory", apply=True, recovering=not running)
                self.assertEqual(fake.actions, [])
            for options in ({}, {"Subpath": "."}, {"Subpath": ""}):
                fake.host_config["Mounts"] = [dict(home, VolumeOptions=options), sibling]
                self.assertEqual(self.converge(recovering=not running), (OLD, BOX_ID, MACHINE))
        self.assertEqual(self.converge(apply=True, recovering=True), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["start"])

    def test_replacement_home_subpath_is_rejected_before_start(self):
        fake = self.fixture
        fake.running = fake.connected = False
        fake.replacement_mounts = [{"Target": "/home/box", "Type": "volume", "Source": VOLUME,
                                    "VolumeOptions": {"Subpath": "alternate-home"}}]
        self.assert_blocked("home uses a subdirectory", apply=True, recovering=True)
        self.assertEqual(fake.actions, ["rebuild"])
        self.assertEqual(fake.container, NEW)
        self.assertFalse(fake.running)

    def test_inherited_home_requires_a_matching_direct_root_before_start_or_rebuild(self):
        fake = self.fixture
        fake.host_config["VolumesFrom"] = ["donor:rw"]
        sibling = {"Target": "/home/box-tools", "Type": "volume",
                   "VolumeOptions": {"Subpath": "tools"}}
        fake.extra_mounts = [{"Destination": "/home/box-tools", "Type": "volume"}]
        for running in (True, False):
            fake.running = fake.connected = running
            fake.image = OLD_IMAGE if running else IMAGE
            for configured in (None, [sibling]):
                with self.subTest(running=running, configured=configured):
                    fake.host_config["Mounts"] = configured
                    self.assert_blocked("inherited BB Box home", apply=True, recovering=not running)
                    self.assertEqual(fake.actions, [])
        fake.host_config["Mounts"] = [sibling, {"Target": "/home/box", "Type": "volume", "Source": VOLUME}]
        self.assertEqual(self.converge(apply=True, recovering=True), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["start"])

    def test_tmpfs_backed_named_volume_refuses_start_and_rebuild(self):
        fake = self.fixture
        fake.volume_options = {"type": "tmpfs", "device": "tmpfs", "o": "size=1g"}
        self.assert_blocked("uses tmpfs.*Preserve its files", apply=True)
        fake.running = fake.connected = False
        fake.image = IMAGE
        self.assert_blocked("uses tmpfs", apply=True, recovering=True)
        self.assertEqual(fake.actions, [])
        fake.volume_options = None
        self.assertEqual(self.converge(apply=True, recovering=True), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["start"])

    def test_size_drift_plan_status_and_idempotent_resize(self):
        fake = self.fixture
        fake.image = IMAGE
        fake.memory_gib = 2
        self.assertEqual(self.converge(image_id=None), (OLD, BOX_ID, MACHINE))
        self.assertIn("Would resize the BB Box worker to 2 cores, 3 GiB memory",
                      self.output.getvalue())
        self.assertEqual(fake.actions, [])
        self.assert_blocked("Resize the BB Box worker", status=True, image_id=IMAGE)
        self.assertEqual(fake.actions, [])
        self.assertEqual(self.converge(apply=True, image_id=IMAGE), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["resize"])
        self.assertEqual((fake.cores, fake.memory_gib), (2, 3))
        self.assertEqual(fake.resize_calls, [
            ("box", "machines", "resize", BOX_ID, "--cores", "2", "--memory-gib", "3")])
        self.assertEqual(self.converge(apply=True, image_id=IMAGE), (OLD, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["resize"])
        self.assertEqual(len(fake.resize_calls), 1)
        self.assertEqual(self.converge(status=True, image_id=IMAGE), (OLD, BOX_ID, MACHINE))

    def test_resize_failure_stops_without_restart_or_force(self):
        fake = self.fixture
        fake.image = IMAGE
        fake.memory_gib = 2
        fake.resize_fail = True
        self.assert_blocked("Resize BB Box machine failed", apply=True, image_id=IMAGE)
        self.assertEqual(fake.actions, ["resize"])
        self.assertEqual(fake.resize_calls, [
            ("box", "machines", "resize", BOX_ID, "--cores", "2", "--memory-gib", "3")])
        self.assertEqual((fake.container, fake.image), (OLD, IMAGE))
        self.assertNotIn("--force", self.output.getvalue())
        self.assertNotIn("--restart", self.output.getvalue())

    def test_resize_readback_mismatch_is_rejected(self):
        fake = self.fixture
        fake.image = IMAGE
        fake.memory_gib = 2
        fake.resize_wrong_size = True
        self.assert_blocked("did not resize the worker to the expected size",
                            apply=True, image_id=IMAGE)
        self.assertEqual(fake.actions, ["resize"])
        self.assertEqual((fake.cores, fake.memory_gib), (2, 2))

    def test_resize_happens_before_rebuild_and_rebuild_verifies_size(self):
        fake = self.fixture
        fake.memory_gib = 2
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))
        self.assertEqual(fake.actions, ["resize", "rebuild"])
        self.assertEqual((fake.cores, fake.memory_gib), (2, 3))
        self.assertIn("BB Box reserve 4608 MiB", self.output.getvalue())

    def test_rebuild_with_wrong_size_is_rejected(self):
        fake = self.fixture
        fake.image = OLD_IMAGE
        fake.rebuild_resets_size = 2
        self.assert_blocked("expected size", apply=True)
        self.assertEqual(fake.actions, ["rebuild"])

    def test_new_machine_is_verified_against_the_preset(self):
        fake = self.fixture
        fake.plugin = "missing"
        fake.config = {"schema": 1, "revision": 0, "backends": [], "kinds": {}, "general": {}}
        fake.container = fake.machine = None
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))
        self.assertEqual((fake.cores, fake.memory_gib), (2, 3))

    def test_new_machine_with_wrong_size_is_rejected(self):
        fake = self.fixture
        fake.plugin = "missing"
        fake.config = {"schema": 1, "revision": 0, "backends": [], "kinds": {}, "general": {}}
        fake.container = fake.machine = None
        fake.create_wrong_size = True
        self.assert_blocked("expected size", apply=True)
        self.assertEqual(fake.actions, ["install", "config", "reload", "create"])

    def test_wrong_volume_labels_refuse_rebuild(self):
        self.fixture.volume_install = "another-install"
        self.assert_blocked("volume ownership labels", apply=True)
        self.assertEqual(self.fixture.actions, [])

    def test_target_tag_must_match_image_before_config_changes(self):
        self.fixture.tag_image = OLD_IMAGE
        self.assert_blocked("tag does not resolve", apply=True, reserve=4608)
        self.assertEqual(self.fixture.actions, [])

    def test_rejects_replacement_running_wrong_image_despite_cli_success(self):
        self.fixture.bad_rebuild = True
        self.assert_blocked("replacement did not match", apply=True)

    def test_rejects_changed_machine_id_after_rebuild(self):
        self.fixture.change_machine = True
        self.assert_blocked("machine ID changed", apply=True, saved="")

    def test_rebuild_failure_keeps_original_for_retry(self):
        fake = self.fixture
        fake.fail_rebuild = True
        self.assert_blocked("Rebuild BB Box machine failed", apply=True)
        self.assertEqual(fake.container, OLD)
        fake.fail_rebuild = False
        self.assertEqual(self.converge(apply=True), (NEW, BOX_ID, MACHINE))


if __name__ == "__main__":
    unittest.main()
