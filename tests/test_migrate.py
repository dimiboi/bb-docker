"""Offline checks for the stopped worker home migration protocol."""

import copy
import io
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import migrate


ROOT = Path(__file__).resolve().parents[1]
WORKER = "1" * 64
REPLACEMENT = "4" * 64
IMAGE = "sha256:" + "2" * 64
OLD_IMAGE = "sha256:" + "3" * 64
BOX = "bxlegacy"
VOLUME = f"bbbox-{BOX}-home"
INSTALL = "install-test"
MACHINE = "host_fixture"
PRIVATE = b"private-credential-test-fixture"


def home_archive(*, restored=False, changed=None, additional=(), linked_bin=False, attrs=None):
    """Two tar writers can choose opposite anchors for the same hard links."""
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        def add(name, kind, mode, *, data=None, link="", uid=1000, gid=1002):
            item = tarfile.TarInfo(name)
            item.type, item.mode, item.uid, item.gid = kind, mode, uid, gid
            item.pax_headers = dict(attrs or {})
            item.linkname = link
            if data is not None:
                item.size = len(data)
            archive.addfile(item, None if data is None else io.BytesIO(data))

        for directory in (".", "./.local", "./.local/bin", "./.npm-global", "./.npm-global/bin",
                          "./.bb-machines", "./checkout"):
            if linked_bin and directory == "./.local/bin":
                add(directory, tarfile.SYMTYPE, 0o777, link="/somewhere")
            else:
                add(directory, tarfile.DIRTYPE, 0o750 if directory == "." else 0o700)
        add("./.bb-machines/auth.json", tarfile.REGTYPE, 0o600 if changed != "mode" else 0o640,
            data=PRIVATE if changed != "content" else b"altered",
            uid=500 if changed == "owner" else 1000, gid=0 if changed == "group" else 1002)
        first, second = ("./checkout/two", "./checkout/one") if restored else (
            "./checkout/one", "./checkout/two")
        add(first, tarfile.REGTYPE, 0o6750, data=b"project files")
        if changed == "hardlink":
            add(second, tarfile.REGTYPE, 0o6750, data=b"project files")
        else:
            add(second, tarfile.LNKTYPE, 0o6750, link=first)
        add("./checkout/pointer", tarfile.SYMTYPE, 0o777,
            link="one" if changed != "symlink" else "two")
        for path in migrate.OPEN_SPEC_LINKS:
            if linked_bin and path.startswith(".local/bin/"):
                continue
            suffix = migrate.QUARANTINE_SUFFIX if restored else ""
            add("./" + path + suffix, tarfile.SYMTYPE, 0o777, link="../legacy-openspec")
        for name, kind, link in additional:
            add(name, kind, 0o777, link=link)
    return output.getvalue()


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.directory = self.root / "migrations" / BOX
        self.receipt = self.directory / "receipt.json"
        self.worker = {
            "Id": WORKER, "Name": f"/bbbox-{BOX}", "Image": OLD_IMAGE, "RestartCount": 0,
            "Config": {"Labels": {"bbbox.install": INSTALL, "bbbox.box": BOX,
                                  "bbbox.backend": "docker", "bbbox.thread": "operator"}},
            "HostConfig": {"Tmpfs": None}, "Mounts": [],
            "State": {"Status": "running", "Running": True, "Paused": False,
                      "Restarting": False, "Pid": 37, "StartedAt": "initial start",
                      "FinishedAt": "initial stop"},
        }
        self.volume = None
        self.attachment = False
        self.failure = None
        self.source = home_archive()
        self.readback = home_archive(restored=True)
        self.actions = []
        self.moves = None
        self.real_run = subprocess.run
        invoke = patch("scripts.migrate.subprocess.run", side_effect=self.docker)
        invoke.start()
        self.addCleanup(invoke.stop)

    def prepare(self, machine=MACHINE):
        migrate.prepare(self.root, WORKER, BOX, IMAGE, machine)

    def replace_worker(self, status="exited"):
        self.worker.update(Id=REPLACEMENT, Image=IMAGE,
                           Mounts=[{"Destination": "/home/box", "Type": "volume",
                                    "Name": VOLUME, "RW": True}])
        self.worker["Config"]["Labels"]["bbbox.rebuild-from"] = WORKER
        running = status == "running"
        self.worker["State"].update(Status=status, Running=running, Pid=38 if running else 0)

    def resume(self):
        return migrate.verify_resume(self.root, REPLACEMENT, BOX, IMAGE)

    def docker(self, command, *, stdin, stdout, stderr, timeout, check):
        self.assertEqual(command[0], "docker")
        self.assertFalse(check)
        self.assertIn(stderr, (subprocess.DEVNULL, subprocess.PIPE))
        args = command[1:]
        data, status = b"", 0
        if args == ["exec", "bb", "bb", "box", "install-id", "--json"]:
            data = json.dumps({"installId": INSTALL}).encode()
        elif args == ["ps", "-aq", "--no-trunc", "--filter", f"label=bbbox.box={BOX}"]:
            data = (self.worker["Id"] + "\n").encode()
        elif args == ["container", "inspect", self.worker["Id"]]:
            data = json.dumps([self.worker]).encode()
        elif args == ["image", "inspect", "--format", "{{.Id}}", IMAGE]:
            data = (IMAGE + "\n").encode()
        elif args == ["volume", "inspect", VOLUME]:
            if self.volume is None:
                return subprocess.CompletedProcess(command, 1, b"", b"Error: no such volume")
            data = json.dumps([self.volume]).encode()
        elif args == ["ps", "-aq", "--no-trunc", "--filter", f"volume={VOLUME}"]:
            data = b"helper-id\n" if self.attachment else b""
            if any(mount.get("Name") == VOLUME for mount in self.worker["Mounts"]):
                data += (self.worker["Id"] + "\n").encode()
        elif args == ["exec", "bb", "bb", "box", "stop", BOX, "--machine"]:
            self.actions.append("stop")
            self.assertEqual(stdout, subprocess.DEVNULL)
            if self.failure == "stop":
                status = 1
            elif self.worker["State"]["Running"]:
                self.worker["State"].update(Status="exited", Running=False, Pid=0, FinishedAt="stopped")
        elif args == ["cp", WORKER + ":/home/box/.", "-"]:
            self.actions.append("backup")
            self.assertFalse(self.worker["State"]["Running"])
            self.assertEqual(timeout, migrate.COPY_TIMEOUT)
            stdout.write(self.source if self.failure != "backup" else self.source[:2048])
            if self.failure == "backup":
                status = 1
            if self.failure == "restarted":
                self.worker["State"].update(StartedAt="restarted", FinishedAt="stopped again")
        elif args[:2] == ["volume", "create"]:
            self.actions.append("create")
            self.assertIsNone(self.volume)
            self.assertEqual(args[-1], VOLUME)
            labels = {}
            for flag, label in zip(args[2:-1:2], args[3:-1:2]):
                self.assertEqual(flag, "--label")
                key, value = label.split("=", 1)
                labels[key] = value
            self.assertEqual(labels["bbbox.install"], INSTALL)
            self.assertEqual(labels["bbbox.box"], BOX)
            self.assertEqual(labels["bbbox.home"], "true")
            self.assertRegex(labels[migrate.MIGRATION_LABEL], r"^[a-f0-9]{32}$")
            self.volume = dict(Name=VOLUME, CreatedAt="now", Driver="local", Scope="local",
                               Options=None, Labels=labels)
        elif args[0] == "run":
            self.assertIn("--rm", args)
            self.assertIn("--read-only", args)
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertEqual(args[args.index("--log-driver") + 1], "none")
            self.assertEqual(args[args.index("--pull") + 1], "never")
            self.assertEqual(args[args.index("--user") + 1], "0:0")
            self.assertEqual(args[args.index("--entrypoint") + 2], IMAGE)
            self.assertTrue(args[args.index("--mount") + 1].startswith(
                f"type=volume,source={VOLUME},target=/migration,volume-nocopy"))
            self.assertFalse(self.worker["State"]["Running"])
            if "restore-home" in args:
                self.actions.append("restore")
                self.assertFalse(args[args.index("--mount") + 1].endswith(",readonly"))
                self.assertEqual(stdin.read(), self.source)
                self.assertEqual(stdout, subprocess.DEVNULL)
                self.assertTrue(list(self.directory.glob("home-*.tar")))
                self.moves = args[args.index("restore-home") + 1:]
                if self.failure == "restore":
                    self.attachment = True
                    status = 137
            else:
                self.actions.append("readback")
                self.assertTrue(args[args.index("--mount") + 1].endswith(",readonly"))
                stdout.write(self.readback)
        else:
            self.fail(f"Unexpected Docker arguments {args!r}")
        return subprocess.CompletedProcess(command, status, data, PRIVATE if status else b"")

    def test_backup_restore_and_revalidate_completed_migration(self):
        self.prepare()
        self.assertEqual(self.actions, ["stop", "backup", "create", "restore", "readback"])
        self.assertFalse(self.worker["State"]["Running"])
        self.assertEqual(tuple(self.moves), migrate.OPEN_SPEC_LINKS)
        receipt = json.loads(self.receipt.read_text())
        backup = self.directory / f"home-{receipt['token']}.tar"
        self.assertEqual(backup.read_bytes(), self.source)
        self.assertEqual(receipt["worker"], WORKER)
        self.assertEqual(receipt["machine_id"], MACHINE)
        self.assertEqual(receipt["image"], IMAGE)
        for directory in (self.directory, self.directory.parent):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        for file in (backup, self.receipt):
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)

        original_receipt = self.receipt.read_bytes()
        self.actions.clear()
        self.prepare()
        self.assertEqual(self.actions, ["backup", "readback"])
        self.assertEqual(self.receipt.read_bytes(), original_receipt)

    def test_ugos_adds_archive_flag_on_restore(self):
        self.readback = home_archive(restored=True, attrs={"SCHILY.xattr.ug.archive_bit": "\x13\0\0\0"})
        self.prepare()
        self.assertTrue(self.receipt.exists())

    def test_archive_flag_exception_preserves_other_checks(self):
        key = "SCHILY.xattr.ug.archive_bit"
        flag = {key: "\x13\0\0\0"}
        for original, restored, changed in (
            ({}, flag, "mode"), ({}, flag, "content"), ({}, {key: "unexpected"}, None),
            ({key: "original"}, flag, None), (flag, {}, None),
            ({}, {**flag, "SCHILY.xattr.security.capability": "extra"}, None),
            ({"SCHILY.acl.access": "original"}, flag, None),
        ):
            with self.subTest(original=original, restored=restored, changed=changed):
                source = io.BytesIO(home_archive(attrs=original))
                copy = io.BytesIO(home_archive(restored=True, attrs=restored, changed=changed))
                self.assertFalse(migrate._matches_restore(
                    migrate._summaries(source)[2], migrate._manifest(*migrate._read_archive(copy), {})))

    def test_interrupted_backup_preserves_partial_copy_for_manual_review(self):
        self.failure = "backup"
        with self.assertRaisesRegex(RuntimeError, "stopped home backup") as exception:
            self.prepare()
        self.assertNotIn(PRIVATE.decode(), str(exception.exception))
        self.assertFalse(self.receipt.exists())
        self.assertIsNone(self.volume)
        partial, = self.directory.glob(".copy-*")
        self.assertEqual(partial.read_bytes(), self.source[:2048])
        self.actions.clear()
        self.failure = None
        with self.assertRaisesRegex(RuntimeError, "Manual review is required"):
            self.prepare()
        self.assertEqual(self.actions, [])
        self.assertEqual(partial.read_bytes(), self.source[:2048])

        # A reviewed copy is set aside privately. The original remains stopped.
        partial.rename(self.root / "backup-for-review")
        self.prepare()
        self.assertEqual(self.actions, ["backup", "create", "restore", "readback"])
        self.assertTrue(self.receipt.exists())

    def test_interrupted_restore_preserves_backup_and_refuses_unverified_volume(self):
        self.failure = "restore"
        with self.assertRaisesRegex(RuntimeError, "Preserve the volume independently") as exception:
            self.prepare()
        self.assertNotIn(PRIVATE.decode(), str(exception.exception))
        self.assertFalse(self.receipt.exists())
        volume = copy.deepcopy(self.volume)
        backup, = self.directory.glob("home-*.tar")
        self.assertEqual(backup.read_bytes(), self.source)
        self.actions.clear()
        self.failure = None
        self.attachment = False
        with self.assertRaisesRegex(RuntimeError, "no matching verified migration"):
            self.prepare()
        self.assertEqual(self.actions, [])
        self.assertEqual(self.volume, volume)
        self.assertEqual(backup.read_bytes(), self.source)

    def test_readback_mismatch_blocks_receipt(self):
        for changed in ("content", "mode", "owner", "group", "hardlink", "symlink"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as isolated:
                self.root = Path(isolated).resolve()
                self.directory = self.root / "migrations" / BOX
                self.receipt = self.directory / "receipt.json"
                self.volume = None
                self.readback = home_archive(restored=True, changed=changed)
                with self.assertRaisesRegex(RuntimeError, "no matching verified migration"):
                    self.prepare()
                self.assertFalse(self.receipt.exists())

    def test_retry_rejects_source_changes_and_replaced_or_attached_volume(self):
        self.prepare()
        self.actions.clear()
        self.attachment = True
        with self.assertRaisesRegex(RuntimeError, "no matching verified migration"):
            self.prepare()
        self.assertEqual(self.actions, [])
        self.attachment = False
        self.volume["CreatedAt"] = "recreated"
        with self.assertRaisesRegex(RuntimeError, "no matching verified migration"):
            self.prepare()
        self.assertEqual(self.actions, [])
        self.volume["CreatedAt"] = "now"
        self.source = home_archive(changed="content")
        with self.assertRaisesRegex(RuntimeError, "worker home has changed.*To rebaseline"):
            self.prepare()
        self.assertEqual(self.actions, ["backup"])

    def test_retry_rejects_different_stable_machine(self):
        self.prepare()
        self.actions.clear()
        receipt = self.receipt.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "different source, machine or target image"):
            self.prepare("host_changed")
        self.assertEqual(self.actions, [])
        self.assertEqual(self.receipt.read_bytes(), receipt)

    def test_resume_returns_saved_machine_for_stopped_and_running_replacement(self):
        self.prepare()
        self.actions.clear()
        receipt = self.receipt.read_bytes()
        for status in ("exited", "created", "running"):
            with self.subTest(status=status):
                self.replace_worker(status=status)
                self.assertEqual(self.resume(), MACHINE)
                self.assertEqual(self.actions, [])
                self.assertEqual(self.receipt.read_bytes(), receipt)

    def test_resume_refuses_modified_backup_and_incomplete_receipt(self):
        self.prepare()
        self.replace_worker()
        self.actions.clear()
        receipt = json.loads(self.receipt.read_text())
        backup = self.directory / f"home-{receipt['token']}.tar"
        backup.write_bytes(PRIVATE)
        with self.assertRaisesRegex(RuntimeError, "backup failed its integrity check") as exception:
            self.resume()
        self.assertNotIn(PRIVATE.decode(), str(exception.exception))
        self.assertEqual(backup.read_bytes(), PRIVATE)

        receipt.pop("machine_id")
        self.receipt.write_text(json.dumps(receipt))
        incomplete = self.receipt.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "receipt is incomplete.*Manual review"):
            self.resume()
        self.assertEqual(self.receipt.read_bytes(), incomplete)
        self.assertEqual(self.actions, [])

    def test_resume_refuses_wrong_mount_lineage_image_install_and_volume_identity(self):
        self.prepare()
        self.replace_worker(status="running")
        self.actions.clear()
        worker, volume = self.worker, self.volume
        cases = (
            (worker, "Image", OLD_IMAGE, "image or rebuild lineage"),
            (worker["Config"]["Labels"], "bbbox.rebuild-from", REPLACEMENT, "image or rebuild lineage"),
            (worker["Config"]["Labels"], "bbbox.install", "wrong", "expected managed BB Box"),
            (worker["Mounts"][0], "Name", "foreign", "expected writable BB Box home volume"),
            (worker["Mounts"][0], "RW", False, "expected writable BB Box home volume"),
            (volume["Labels"], migrate.MIGRATION_LABEL, "f" * 32, "Manual review"),
            (volume, "CreatedAt", "recreated", "Manual review"),
        )
        for mapping, field, changed, message in cases:
            with self.subTest(field=field), patch.dict(mapping, {field: changed}):
                with self.assertRaisesRegex(RuntimeError, message):
                    self.resume()
        self.assertEqual(self.actions, [])

    def test_no_copy_when_stop_is_refused_or_worker_is_restarted(self):
        self.failure = "stop"
        with self.assertRaisesRegex(RuntimeError, "BB Box stop") as exception:
            self.prepare()
        self.assertNotIn(PRIVATE.decode(), str(exception.exception))
        self.assertEqual(self.actions, ["stop"])
        self.failure = "restarted"
        with self.assertRaisesRegex(RuntimeError, "worker changed"):
            self.prepare()
        self.assertIsNone(self.volume)

    def test_preflight_leaves_foreign_volume_or_mounted_home_alone(self):
        self.volume = {"Name": VOLUME, "Labels": {}}
        with self.assertRaisesRegex(RuntimeError, "no matching verified migration"):
            self.prepare()
        self.assertEqual(self.actions, [])
        self.volume = None
        for destination in ("/home/box", "/home/box/checkout", "/home"):
            with self.subTest(destination=destination):
                self.worker["Mounts"] = [{"Destination": destination}]
                with self.assertRaisesRegex(RuntimeError, "writable layer"):
                    self.prepare()
        self.assertEqual(self.actions, [])

    def test_invalid_archive_creates_no_volume(self):
        variants = [
            (home_archive()[:3000], "incomplete"),
            (home_archive() + b"hidden after end", "incomplete"),
            (home_archive(additional=(("../escape", tarfile.DIRTYPE, ""),)), "unsafe path"),
            (home_archive(additional=(("./checkout/pointer/child", tarfile.DIRTYPE, ""),)),
             "beneath a non-directory"),
            (home_archive(additional=(("./.local/bin/openspec.bbbox-legacy", tarfile.SYMTYPE, "mine"),)),
             "quarantine path is already occupied"),
            (home_archive(linked_bin=True), "OpenSpec search directory is a symlink"),
        ]
        for self.source, message in variants:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as isolated:
                self.root = Path(isolated).resolve()
                self.directory = self.root / "migrations" / BOX
                self.receipt = self.directory / "receipt.json"
                with self.assertRaisesRegex(RuntimeError, message):
                    self.prepare()
                self.assertIsNone(self.volume)

    def test_archive_fallback_loads_when_repository_package_is_unavailable(self):
        with tempfile.TemporaryDirectory() as isolated:
            directory = Path(isolated)
            shutil.copyfile(ROOT / "scripts/migrate.py", directory / "migrate.py")
            shutil.copyfile(ROOT / "scripts/archive.py", directory / "archive.py")
            code = (
                "import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('migrate_fallback', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
                "print(module.HOME, module._archive.__name__)\n"
            )
            result = self.real_run(
                [sys.executable, "-I", "-c", code, str(directory / "migrate.py")],
                cwd=isolated, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "/home/box bb_docker_archive")

    def test_symlinked_migration_directory_is_refused(self):
        (self.root / "migrations").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "private deployment"):
            self.prepare()
        self.assertEqual(self.actions, [])
        self.assertFalse((self.root / BOX).exists())


if __name__ == "__main__":
    unittest.main()
