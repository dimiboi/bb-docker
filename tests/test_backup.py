"""Offline checks for verified backup and full-state restore."""

import gzip
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import archive, host


REPO = Path(__file__).resolve().parents[1]
REV = "a" * 40
PREV = "b" * 40
BOX = "fixture"
WORKER = "1" * 64
BROKEN_WORKER = "6" * 64
BROKEN_WORKER_IMAGE = "sha256:" + "8" * 64
INSTALL = "install-fixture"
MACHINE = "host-fixture"
HOME_VOLUME = f"bbbox-{BOX}-home"
IMAGE_BB = "sha256:" + "1" * 64
IMAGE_SEC = "sha256:" + "2" * 64
IMAGE_POLICY = "sha256:" + "3" * 64
IMAGE_ENGINE = "sha256:" + "4" * 64
IMAGE_WORKER = "sha256:" + "5" * 64


def volume_tar(files, *, mode=0o600, uid=1000, gid=1000):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        root = tarfile.TarInfo(".")
        root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o700, uid, gid
        tar.addfile(root)
        for name, data in sorted(files.items()):
            item = tarfile.TarInfo("./" + name)
            item.size, item.mode, item.uid, item.gid = len(data), mode, uid, gid
            tar.addfile(item, io.BytesIO(data))
    return buffer.getvalue()


def image_tar(rows):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        manifest = json.dumps([{"Config": row["id"].split(":", 1)[1] + ".json",
                                "RepoTags": row["tags"], "Layers": []} for row in rows]).encode()
        item = tarfile.TarInfo("manifest.json")
        item.size = len(manifest)
        tar.addfile(item, io.BytesIO(manifest))
    return buffer.getvalue()


class FakeDocker:
    def __init__(self, root):
        self.root = root
        self.events = []
        self.fail_volume = False
        self.fail_sqlite = False
        self.active_threads = False
        self.volume_sizes = {"bbbox-fixture-home": 7_045_000,
                             "bb-engine_data": 15_190_000}
        self.box_config = {
            "schema": 1, "revision": 0,
            "backends": [{"id": "docker", "type": "docker", "enabled": True,
                          "fields": {"home-volume": True}}],
            "kinds": {}, "general": {},
        }
        self.images = {
            IMAGE_BB: {"tags": ["fixture/bb:1"], "size": 2048},
            IMAGE_SEC: {"tags": ["fixture/loader:1"], "size": 1024},
            IMAGE_POLICY: {"tags": ["fixture/policy:1"], "size": 1024},
            IMAGE_ENGINE: {"tags": ["fixture/engine:1"], "size": 1024},
            IMAGE_WORKER: {"tags": ["fixture/worker:1"], "size": 4096},
        }
        self.volumes = {
            HOME_VOLUME: {"Name": HOME_VOLUME,
                          "Labels": {"bbbox.box": BOX, "bbbox.install": INSTALL,
                                     "bbbox.home": "true"},
                          "data": volume_tar({"marker": b"home-state\n"})},
            "bb-engine_data": {"Name": "bb-engine_data", "Labels": {"role": "engine"},
                               "data": volume_tar({"engine": b"engine-state\n"})},
        }
        self.containers = {
            "bb":{
                "Id": "bb" * 32, "Image": IMAGE_BB,
                "Config": {"Labels": {"com.docker.compose.project": "bb",
                                      "com.docker.compose.service": "bb"},
                           "Env": ["BB_APP_URL=http://bb.local"]},
                "State": {"Running": True, "Status": "running", "Paused": False,
                          "Restarting": False, "Pid": 10, "ExitCode": 0},
                "HostConfig": {"Privileged": False}, "Mounts": [],
                "NetworkSettings": {"Networks": {"bb_default": {}}},
            },
            "bb-security": {
                "Id": "cc" * 32, "Image": IMAGE_SEC,
                "Config": {"Labels": {"com.docker.compose.project": "bb",
                                      "com.docker.compose.service": "bb-security"}},
                "State": {"Running": True, "Status": "running", "Paused": False,
                          "Restarting": False, "Pid": 11, "ExitCode": 0},
                "HostConfig": {"Privileged": False}, "Mounts": [],
                "NetworkSettings": {"Networks": {"none": {}}},
            },
            "bb-engine": {
                "Id": "ee" * 32, "Image": IMAGE_ENGINE,
                "Config": {"Labels": {"com.docker.compose.project": "bb-engine",
                                      "com.docker.compose.service": "engine"}},
                "State": {"Running": True, "Status": "running", "Paused": False,
                          "Restarting": False, "Pid": 12, "ExitCode": 0,
                          "Health": {"Status": "healthy"}},
                "HostConfig": {"Privileged": False}, "Mounts": [],
                "NetworkSettings": {"Networks": {"bb_default": {}}},
            },
            "bb-engine-policy": {
                "Id": "dd" * 32, "Image": IMAGE_POLICY,
                "Config": {"Labels": {"com.docker.compose.project": "bb-engine",
                                      "com.docker.compose.service": "policy"}},
                "State": {"Running": True, "Status": "running", "Paused": False,
                          "Restarting": False, "Pid": 13, "ExitCode": 0},
                "HostConfig": {"Privileged": False}, "Mounts": [],
                "NetworkSettings": {"Networks": {"none": {}}},
            },
            WORKER: {
                "Id": WORKER, "Image": IMAGE_WORKER, "Name": f"/bbbox-{BOX}",
                "AppArmorProfile": "bb-box-nested-v1",
                "Config": {"Labels": {"bbbox.box": BOX, "bbbox.install": INSTALL,
                                      "bbbox.name": "dev-box", "bbbox.kind": "linux",
                                      "bbbox.backend": "docker", "bbbox.thread": "operator"}},
                "State": {"Running": True, "Status": "running", "Paused": False,
                          "Restarting": False, "Pid": 14, "ExitCode": 0},
                "HostConfig": {"Privileged": False, "NetworkMode": "bb_default", "Tmpfs": None},
                "NetworkSettings": {"Networks": {"bb_default": {}}},
                "Mounts": [{"Destination": "/home/box", "Type": "volume",
                            "Name": HOME_VOLUME, "RW": True}],
            },
        }

    def worker(self):
        return self.containers[WORKER]

    def lookup(self, name):
        if name in self.containers:
            return self.containers[name]
        for item in self.containers.values():
            if item.get("Id") == name or item.get("Name") == "/" + name:
                return item
        return None

    def run(self, args, **kwargs):
        assert args[0] == "docker", args
        command = list(args[1:])
        stdout_target = kwargs.get("stdout")
        stdin_source = kwargs.get("stdin")

        def emit(data):
            if stdout_target is not None and hasattr(stdout_target, "write"):
                stdout_target.write(data)
                return b""
            return data

        text_mode = kwargs.get("encoding") is not None or kwargs.get("text") is True

        def result(stdout=b"", stderr=b"", code=0):
            if isinstance(stdout, str):
                stdout = stdout.encode()
            if isinstance(stderr, str):
                stderr = stderr.encode()
            if text_mode:
                stdout = stdout.decode()
                stderr = stderr.decode()
            return subprocess.CompletedProcess(list(args), code, stdout, stderr)

        if command[:2] == ["ps", "-a"] and "--format" in command:
            names = [name for name in self.containers if name != WORKER]
            return result(("\n".join(names)).encode())
        if command[:2] == ["ps", "-aq"]:
            if WORKER in self.containers and any(
                    arg in ("label=bbbox.box", "label=bbbox.box=" + BOX)
                    for arg in command):
                return result((self.worker()["Id"] + "\n").encode())
            return result(b"")
        if command[0] == "inspect":
            item = self.lookup(command[1])
            if item is None:
                return result(stderr=b"no such container", code=1)
            return result(json.dumps([item]).encode())
        if command[0] == "stop":
            item = self.lookup(command[-1])
            if item is None:
                return result(stderr=b"no such container", code=1)
            item["State"].update(Running=False, Status="exited", Pid=0)
            self.events.append("stop:" + ("worker" if item is self.worker() else
                                          "engine" if item is self.containers.get("bb-engine") else
                                          command[-1]))
            return result()
        if command[0] == "start":
            item = self.lookup(command[-1])
            if item is None:
                return result(stderr=b"no such container", code=1)
            item["State"].update(Running=True, Status="running", Pid=20)
            self.events.append("start:" + ("worker" if item is self.worker() else
                                          "engine" if item is self.containers.get("bb-engine") else
                                          command[-1]))
            return result()
        if command[:2] == ["network", "ls"]:
            return result(b"bb_default\n")
        if command[0] == "compose":
            if "up" in command:
                service = command[-1]
                tags = {"bb": "fixture/bb:1", "setup": "fixture/bb:1",
                        "bb-security": "fixture/loader:1", "policy": "fixture/policy:1",
                        "engine": "fixture/engine:1"}
                names = {"bb": "bb", "bb-security": "bb-security",
                         "policy": "bb-engine-policy", "engine": "bb-engine"}
                tag = tags[service]
                image_id = next(key for key, value in self.images.items()
                                if tag in value["tags"])
                item = self.containers[names[service]]
                item["Image"] = image_id
                item["State"].update(Running=True, Status="running", Pid=30)
                if service == "engine":
                    item["State"].setdefault("Health", {})["Status"] = "healthy"
                self.events.append("compose-up:" + service)
                return result()
            if "config" in command:
                return result()
            raise AssertionError(command)
        if command[:2] == ["image", "tag"]:
            image_id, tag = command[2], command[3]
            for value in self.images.values():
                value["tags"] = [name for name in value["tags"] if name != tag]
            self.images.setdefault(image_id, {"tags": [], "size": 1024})["tags"].append(tag)
            return result()
        if command[0] == "volume":
            action = command[1]
            if action == "inspect":
                name = command[2]
                if name not in self.volumes:
                    return result(stderr=b"Error: no such volume", code=1)
                volume = dict(self.volumes[name])
                volume.pop("data")
                volume["Mountpoint"] = "/unreadable/volume/mountpoint"
                return result(json.dumps([volume]).encode())
            if action == "create":
                labels, name = {}, command[-1]
                for index, token in enumerate(command):
                    if token == "--label":
                        key, value = command[index + 1].split("=", 1)
                        labels[key] = value
                self.volumes[name] = {"Name": name, "Labels": labels,
                                      "data": volume_tar({})}
                self.events.append("volume-create:" + name)
                return result(name.encode())
        if command[0] == "run":
            mount = command[command.index("--mount") + 1]
            volume = mount.split("source=", 1)[1].split(",", 1)[0]
            script = command[-1]
            if "du -sb" in script:
                if self.fail_volume:
                    return result(stderr=b"volume helper failed", code=1)
                size = self.volume_sizes.get(volume, len(self.volumes[volume]["data"]))
                return result(emit(f"{size}\t.\n".encode()))
            if "tar -czf" in script:
                if self.fail_volume:
                    return result(stderr=b"volume helper failed", code=1)
                self.events.append("volume-read:" + volume)
                data = gzip.compress(self.volumes[volume]["data"])
                return result(emit(data))
            if "tar -xzf" in script:
                self.events.append("volume-restore:" + volume)
                data = stdin_source.read() if hasattr(stdin_source, "read") else b""
                self.volumes[volume]["data"] = gzip.decompress(data)
                return result()
            raise AssertionError(command)
        if command[0] == "save":
            output = Path(command[command.index("-o") + 1])
            refs = command[command.index("-o") + 2:]
            rows, seen = [], set()
            for ref in refs:
                image_id = ref if ref.startswith("sha256:") else next(
                    key for key, value in self.images.items() if ref in value["tags"])
                if image_id in seen:
                    continue
                seen.add(image_id)
                rows.append({"id": image_id, "tags": self.images[image_id]["tags"]})
            output.write_bytes(image_tar(rows))
            self.events.append("images-save")
            return result()
        if command[:2] == ["image", "inspect"]:
            if "--format" in command:
                ref = command[-1]
                if ref.startswith("sha256:") and ref in self.images:
                    image_id = ref
                else:
                    image_id = next((key for key, value in self.images.items()
                                     if ref in value["tags"]), None)
                if image_id is None:
                    return result(stderr=b"no such image", code=1)
                return result(image_id.encode())
            ref = command[2]
            if ref not in self.images:
                return result(stderr=b"no such image", code=1)
            image = self.images[ref]
            return result(json.dumps([{"Id": ref, "RepoTags": image["tags"],
                                      "Size": image["size"]}]).encode())
        if command[0] == "load":
            path = Path(command[command.index("-i") + 1])
            with tarfile.open(path, "r:*") as tar:
                rows = json.loads(tar.extractfile("manifest.json").read())
            self.events.append("images-load")
            for row in rows:
                name = row["Config"].split("/")[-1]
                image_id = "sha256:" + (name[:-5] if name.endswith(".json") else name)
                tags = row.get("RepoTags") or []
                for existing in self.images.values():
                    existing["tags"] = [tag for tag in existing["tags"] if tag not in tags]
                self.images.setdefault(image_id, {"tags": [], "size": 1024})
                self.images[image_id]["tags"] = sorted(set(self.images[image_id]["tags"]) | set(tags))
            return result()
        if command[0] == "exec":
            return self.exec(command, result, kwargs)
        raise AssertionError(command)

    def exec(self, command, result, kwargs):
        if command[1] in self.containers:
            if not self.containers[command[1]]["State"]["Running"]:
                return result(stderr=b"container not running", code=1)
        if command[:5] == ["exec", "-i", "bb", "sh", "-c"]:
            assert self.containers["bb"]["State"]["Running"]
            payload = kwargs.get("input")
            if isinstance(payload, bytes):
                payload = payload.decode()
            draft = json.loads(payload)
            self.box_config = dict(draft, revision=draft["revision"] + 1)
            self.events.append("box-config-apply")
            return result()
        if command[:3] == ["exec", "bb", "curl"]:
            return result()
        if command[:3] == ["exec", "bb-security", "/entrypoint.sh"]:
            return result()
        if command[:3] == ["exec", "bb-engine-policy", "/entrypoint.sh"]:
            return result()
        worker_id = self.worker()["Id"]
        if command[:3] == ["exec", "-u", "box"] and len(command) >= 5:
            if command[3] != worker_id:
                raise AssertionError(command)
            if not self.worker()["State"]["Running"]:
                return result(stderr=b"worker stopped", code=1)
            if command[4] == "curl":
                return result()
            if command[4] == "/usr/bin/docker":
                return result(b"rootless")
        if command[:3] == ["exec", "bb", "node"]:
            if self.fail_sqlite:
                return result(stderr=b"integrity failed", code=1)
            self.events.append("sqlite-check")
            return result()
        if command[:4] == ["exec", "bb", "bb", "thread"]:
            rows = [{"status": "running"}] if self.active_threads else []
            return result(json.dumps(rows).encode())
        if command[:4] == ["exec", "bb", "bb", "access"]:
            return result(b'{"requireSignIn":true}')
        if command[:4] == ["exec", "bb", "bb", "plugin"]:
            if command[4] == "list":
                return result(json.dumps({"plugins": [
                    {"id": "bb-box", "enabled": True, "status": "running"}]}).encode())
            if command[4] == "source":
                pin = "35585411761f25219d5031abb72f880705bbaea2"
                return result(json.dumps({
                    "requested": "git:https://github.com/dimiboi/bb-box.git@" + pin,
                    "resolved": "https://github.com/dimiboi/bb-box.git@" + pin + " (" + pin[:12] + ")",
                }).encode())
        if command[:5] == ["exec", "bb", "bb", "box", "config"]:
            return result(json.dumps(self.box_config).encode())
        if command[:5] == ["exec", "bb", "bb", "box", "machines"]:
            if len(command) > 5 and command[5] == "rebuild":
                worker = self.worker()
                old_id, old_image = worker["Id"], worker["Image"]
                tag = self.box_config["backends"][0]["fields"]["linux-image"]
                image_id = next(key for key, value in self.images.items()
                                if tag in value["tags"])
                worker["Id"] = "7" * 64
                worker["Image"] = image_id
                worker["Config"]["Labels"]["bbbox.rebuild-from"] = old_id
                self.events.append("worker-rebuild")
                return result(json.dumps({
                    "ok": True, "home": True,
                    "box": {"id": BOX, "name": "dev-box"},
                    "image": {"from": old_image, "to": image_id},
                }).encode())
            running = self.worker()["State"]["Running"]
            rows = [{"id": BOX, "name": "dev-box", "kind": "linux", "provider": "Docker",
                     "state": "ready" if running else "stopped",
                     "sizeNow": {"cores": 2, "memoryGiB": 3},
                     "enrol": {"hostId": MACHINE, "state": "enrolled"}}]
            return result(json.dumps(rows).encode())
        if command[:5] == ["exec", "bb", "bb", "machine", "list"]:
            running = self.worker()["State"]["Running"]
            return result(json.dumps([{"id": MACHINE, "name": "dev-box",
                                       "machineProviderId": "bb-box",
                                       "status": "connected" if running else "disconnected"}]).encode())
        if command[:5] == ["exec", "bb", "bb", "box", "stop"]:
            self.worker()["State"].update(Running=False, Status="exited", Pid=0)
            self.events.append("stop:worker")
            return result(b'{"ok":true}')
        if command[:5] == ["exec", "bb", "bb", "box", "start"]:
            self.worker()["State"].update(Running=True, Status="running", Pid=20)
            self.events.append("start:worker")
            return result(b'{"ok":true}')
        raise AssertionError(command)


class BackupTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        (self.root / "data").mkdir()
        (self.root / "data" / "bb.db").write_text("controller state\n")
        (self.root / "data" / "backups").mkdir()
        (self.root / "data" / "backups" / "skip.txt").write_text("skip")
        (self.root / "data" / "migrations").mkdir()
        (self.root / "data" / "migrations" / "skip.txt").write_text("skip")
        (self.root / "data" / "maintenance").mkdir()
        (self.root / "data" / "maintenance" / "skip.txt").write_text("skip")
        (self.root / "config").mkdir(mode=0o700)
        (self.root / "config" / "bb.env").write_text("BB_TOKEN=private-value\n")
        (self.root / "config" / "bb.env").chmod(0o600)
        (self.root / "config" / "engine.env").write_text("EXTRA_BLOCKED_CIDRS=\n")
        (self.root / "config" / "engine.env").chmod(0o600)
        (self.root / "engine" / "server").mkdir(parents=True)
        (self.root / "engine" / "issuer").mkdir(parents=True)
        (self.root / "engine" / "server" / "ca.pem").write_text("private tls\n")
        (self.root / "engine" / "server" / "server.pem").write_text("private tls\n")
        (self.root / "engine" / "server" / "server-key.pem").write_text("private tls\n")
        (self.root / "engine" / "issuer" / "ca.key").write_text("private ca\n")
        for revision in (REV, PREV):
            directory = self.root / "releases" / revision
            directory.mkdir(parents=True)
            (directory / "Dockerfile").write_text("FROM fixture\n")
            for name in ("docker-compose.yaml", "engine/docker-compose.yaml",
                         "scripts/box.py", "config/box.json", "security/seccomp.json",
                         "security/browser-clone.json"):
                target = directory / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO / name, target)
            record = self.root / "releases" / (revision + ".json")
            record.write_text(json.dumps({
                "images": {"bb": IMAGE_BB, "bb-security": IMAGE_SEC},
                "worker": {"image": IMAGE_WORKER, "tag": "fixture/worker:1"},
            }))
            record.chmod(0o600)
        (self.root / "docker.sock").touch()
        (self.root / "current").symlink_to("releases/" + REV)
        (self.root / "previous").symlink_to("releases/" + PREV)
        self.fake = FakeDocker(self.root)
        self.fake.containers[WORKER]["HostConfig"]["SecurityOpt"] = [
            "seccomp=" + json.dumps(host.browser_profile(REPO))]
        self.output = io.StringIO()
        original_run = subprocess.run
        self.original_run = original_run
        self.real_run = original_run

        def run(args, **kwargs):
            if args and args[0] == "docker":
                return self.fake.run(args, **kwargs)
            return original_run(args, **kwargs)

        patches = [
            patch.object(host.subprocess, "run", side_effect=run),
            patch.object(host, "_gnu_tar", return_value=False),
            patch.object(host, "SOCKET", str(self.root / "docker.sock")),
            patch.object(host.time, "sleep"),
            patch("sys.stdout", self.output),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def backup(self, reason="manual", sha=REV, **kwargs):
        return host._create_backup(self.root, reason=reason, sha=sha, **kwargs)

    def backup_dir(self, backup_id):
        return self.root / "backups" / backup_id

    def mutate_broken_state(self):
        (self.root / "data" / "bb.db").write_text("broken state\n")
        (self.root / "config" / "bb.env").write_text("BB_TOKEN=broken\n")
        (self.root / "engine" / "server" / "server-key.pem").write_text("broken tls\n")
        current = self.root / "current"
        current.unlink()
        current.symlink_to("releases/" + PREV)
        self.fake.volumes[HOME_VOLUME]["data"] = volume_tar({"marker": b"broken-home\n"})
        self.fake.images = {
            IMAGE_BB: {"tags": [], "size": 2048},
            "sha256:" + "9" * 64: {"tags": ["fixture/bb:broken"], "size": 2048},
            IMAGE_SEC: {"tags": ["fixture/loader:1"], "size": 1024},
            IMAGE_POLICY: {"tags": ["fixture/policy:1"], "size": 1024},
            IMAGE_ENGINE: {"tags": ["fixture/engine:1"], "size": 1024},
            IMAGE_WORKER: {"tags": ["fixture/worker:1"], "size": 4096},
        }
        self.fake.containers["bb"]["Image"] = "sha256:" + "9" * 64
        self.fake.images[IMAGE_WORKER]["tags"] = []
        self.fake.images[BROKEN_WORKER_IMAGE] = {"tags": ["fixture/worker:1"], "size": 4096}
        self.fake.containers[WORKER]["Image"] = BROKEN_WORKER_IMAGE

    def test_backup_manifest_checksums_exclusions_and_order(self):
        backup_id = self.backup()
        self.assertRegex(backup_id, r"^\d{8}T\d{6}Z-manual$")
        directory = self.backup_dir(backup_id)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        for item in directory.iterdir():
            self.assertEqual(stat.S_IMODE(item.stat().st_mode), 0o600)
        manifest = host._validate_backup(directory, backup_id)
        self.assertEqual(manifest["id"], backup_id)
        self.assertEqual(manifest["revision"], REV)
        self.assertEqual(manifest["releases"], {"current": REV, "previous": PREV})
        self.assertEqual(manifest["worker"]["box"], BOX)
        self.assertEqual(manifest["worker"]["machine"], MACHINE)
        self.assertEqual(manifest["worker"]["volume"], HOME_VOLUME)
        self.assertTrue(manifest["engine"]["present"])
        self.assertEqual(manifest["engine"]["volume"], "bb-engine_data")
        self.assertTrue((directory / "SHA256SUMS").is_file())
        self.assertIn("A full restore discards", (directory / "RESTORE.md").read_text())
        for record in manifest["components"].values():
            self.assertTrue(record["file"].endswith(".tar.gz"), record["file"])
        self.assertTrue((directory / "data.tar.gz").read_bytes().startswith(b"\x1f\x8b"))
        self.assertTrue((directory / "worker-home.tar.gz").read_bytes().startswith(b"\x1f\x8b"))
        self.assertTrue((directory / "images.tar.gz").read_bytes().startswith(b"\x1f\x8b"))
        self.assertNotIn("private-value", (directory / "manifest.json").read_text())
        self.assertNotIn("private tls", (directory / "manifest.json").read_text())
        self.assertNotIn("private ca", (directory / "manifest.json").read_text())
        with (directory / "data.tar.gz").open("rb") as stream:
            entries, _ = archive._read_archive(stream, require_root=False)
        for name in ("data/bb.db", "data"):
            self.assertIn(name, entries)
        for name in entries:
            self.assertNotIn("backups", name)
            self.assertNotIn("migrations", name)
            self.assertNotIn("maintenance", name)
        names = [event for event in self.fake.events if event.startswith(("stop:", "start:"))]
        self.assertEqual(names, ["stop:worker", "stop:engine", "stop:bb",
                                 "start:bb", "start:worker", "start:engine"])

    def test_archive_metadata_xattr_acl_and_ugos_exception(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
            root = tarfile.TarInfo(".")
            root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o750, 1000, 1002
            tar.addfile(root)
            item = tarfile.TarInfo("./file")
            item.mode, item.uid, item.gid = 0o640, 1000, 1002
            item.size = 4
            item.pax_headers = {"SCHILY.xattr.user.test": "value",
                                "SCHILY.acl.access": "user:1000:rwx"}
            tar.addfile(item, io.BytesIO(b"data"))
        buffer.seek(0)
        entries, anchors = archive._read_archive(buffer)
        expected = archive._manifest(entries, anchors, {})
        self.assertEqual(expected["file"][1], (1000, 1002, 0o640))
        self.assertIn(("SCHILY.xattr.user.test", "value"), expected["file"][3])
        self.assertIn(("SCHILY.acl.access", "user:1000:rwx"), expected["file"][3])
        flag = {"SCHILY.xattr.ug.archive_bit": "\x13\0\0\0"}
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
            root = tarfile.TarInfo(".")
            root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o750, 1000, 1002
            tar.addfile(root)
            item = tarfile.TarInfo("./file")
            item.mode, item.uid, item.gid = 0o640, 1000, 1002
            item.size = 4
            item.pax_headers = {"SCHILY.xattr.user.test": "value",
                                "SCHILY.acl.access": "user:1000:rwx", **flag}
            tar.addfile(item, io.BytesIO(b"data"))
        buffer.seek(0)
        restored = archive._manifest(*archive._read_archive(buffer), {})
        self.assertTrue(archive._matches_restore(expected, restored))
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
            root = tarfile.TarInfo(".")
            root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o750, 1000, 1002
            tar.addfile(root)
            item = tarfile.TarInfo("./file")
            item.mode, item.uid, item.gid = 0o600, 1000, 1002
            item.size = 4
            item.pax_headers = {"SCHILY.xattr.user.test": "value",
                                "SCHILY.acl.access": "user:1000:rwx"}
            tar.addfile(item, io.BytesIO(b"data"))
        buffer.seek(0)
        wrong = archive._manifest(*archive._read_archive(buffer), {})
        self.assertFalse(archive._matches_restore(expected, wrong))

    def re_sign(self, directory, filename, data):
        (directory / filename).write_bytes(data)
        (directory / filename).chmod(0o600)
        manifest_path = directory / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        import hashlib
        digest = hashlib.sha256(data).hexdigest()
        for record in manifest["components"].values():
            if record["file"] == filename:
                record["size"] = len(data)
                record["sha256"] = digest
        host._write_private(manifest_path, (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode())
        names = [name for name in (directory / "SHA256SUMS").iterdir()] if False else None
        files = {path.name for path in directory.iterdir()} - {"SHA256SUMS"}
        host._write_private(directory / "SHA256SUMS", host._checksum_text(directory, files))

    def test_backup_rejects_corrupt_checksum_truncated_tar_and_unsafe_path(self):
        backup_id = self.backup()
        directory = self.backup_dir(backup_id)
        original = (directory / "data.tar.gz").read_bytes()
        (directory / "data.tar.gz").write_bytes(original + b"corrupt")
        with self.assertRaisesRegex((RuntimeError, SystemExit), "checksum"):
            host._validate_backup(directory, backup_id)
        self.re_sign(directory, "data.tar.gz", original[:max(1, len(original) // 2)])
        with self.assertRaisesRegex((RuntimeError, SystemExit), "archive"):
            host._validate_backup(directory, backup_id)
        unsafe = io.BytesIO()
        with tarfile.open(fileobj=unsafe, mode="w") as tar:
            item = tarfile.TarInfo("../escape")
            item.size = 1
            tar.addfile(item, io.BytesIO(b"x"))
        self.re_sign(directory, "data.tar.gz", unsafe.getvalue())
        with self.assertRaisesRegex((RuntimeError, SystemExit), "unsafe path"):
            host._validate_backup(directory, backup_id)

    def test_backup_failure_restarts_services_and_cleans_staging(self):
        self.fake.fail_volume = True
        with self.assertRaisesRegex((RuntimeError, SystemExit), "volume helper"):
            self.backup()
        self.assertFalse(self.root.joinpath("backups").exists()
                         and any(path.name.startswith(".staging-")
                                 for path in (self.root / "backups").iterdir()))
        self.assertEqual(self.fake.containers["bb"]["State"]["Running"], True)
        self.assertEqual(self.fake.containers[WORKER]["State"]["Running"], True)
        self.assertEqual(self.fake.containers["bb-engine"]["State"]["Running"], True)
        self.assertEqual([event for event in self.fake.events
                          if event.startswith(("start:", "stop:"))], [])

    def test_manual_backup_preflight_rejects_active_threads_before_backup(self):
        self.fake.active_threads = True
        with self.assertRaisesRegex((RuntimeError, SystemExit), "Active or queued threads"):
            host.backup_action(self.root, REV, "manual")
        self.assertFalse((self.root / "backups").exists())

    def test_restore_validates_preserves_broken_state_and_verifies(self):
        backup_id = self.backup()
        original_home = self.fake.volumes[HOME_VOLUME]["data"]
        original_engine = self.fake.volumes["bb-engine_data"]["data"]
        self.mutate_broken_state()
        self.fake.events.clear()
        snapshot_id = host.restore_action(self.root, backup_id, REV)
        self.assertRegex(snapshot_id, r"^\d{8}T\d{6}Z-pre-restore-")
        self.assertIn("WARNING: A full restore", self.output.getvalue())
        self.assertIn("Restored " + backup_id, self.output.getvalue())
        self.assertEqual((self.root / "data" / "bb.db").read_text(), "controller state\n")
        self.assertEqual((self.root / "config" / "bb.env").read_text(),
                         "BB_TOKEN=private-value\n")
        self.assertEqual((self.root / "engine" / "server" / "server-key.pem").read_text(),
                         "private tls\n")
        self.assertEqual((self.root / "current").resolve().name, REV)
        self.assertEqual((self.root / "previous").resolve().name, PREV)
        self.assertEqual(self.fake.volumes[HOME_VOLUME]["data"], original_home)
        self.assertEqual(self.fake.volumes["bb-engine_data"]["data"], original_engine)
        self.assertIn("fixture/bb:1", self.fake.images[IMAGE_BB]["tags"])
        self.assertEqual(self.fake.containers["bb"]["Image"], IMAGE_BB)
        self.assertEqual(self.fake.containers["bb-security"]["Image"], IMAGE_SEC)
        self.assertEqual(self.fake.containers["bb-engine"]["Image"], IMAGE_ENGINE)
        self.assertEqual(self.fake.containers["bb-engine-policy"]["Image"], IMAGE_POLICY)
        self.assertEqual(self.fake.containers[WORKER]["Image"], IMAGE_WORKER)
        self.assertNotEqual(self.fake.containers[WORKER]["Id"], WORKER)
        self.assertIn("worker-rebuild", self.fake.events)
        self.assertIn("compose-up:bb", self.fake.events)
        self.assertEqual(self.fake.containers[WORKER]["State"]["Running"], True)
        self.assertEqual(self.fake.containers["bb-engine"]["State"]["Running"], True)
        self.assertIn("images-load", self.fake.events)
        self.assertIn("volume-restore:" + HOME_VOLUME, self.fake.events)
        self.assertIn("volume-restore:bb-engine_data", self.fake.events)
        self.assertIn("sqlite-check", self.fake.events)
        snapshot = self.root / "backups" / snapshot_id
        snapshot_manifest = host._validate_backup(snapshot, snapshot_id)
        self.assertEqual(snapshot_manifest["id"], snapshot_id)
        with (snapshot / "data.tar.gz").open("rb") as stream:
            entries, _ = archive._read_archive(stream, require_root=False)
        self.assertIn("data/bb.db", entries)
        # The preserved snapshot contains the broken state, not the restored backup.
        extract = Path(tempfile.mkdtemp(dir=self.root))
        try:
            host._extract_host_archive(snapshot / "data.tar.gz", extract)
            self.assertEqual((extract / "data" / "bb.db").read_text(), "broken state\n")
        finally:
            shutil.rmtree(extract)

    def test_restore_recreates_absent_volume_with_recorded_labels(self):
        backup_id = self.backup()
        del self.fake.volumes["bb-engine_data"]
        snapshot_id = host.restore_action(self.root, backup_id, REV)
        self.assertTrue(snapshot_id)
        volume = self.fake.volumes["bb-engine_data"]
        self.assertEqual(volume["Labels"], {"role": "engine"})
        self.assertIn("volume-create:bb-engine_data", self.fake.events)

    def test_restore_invalid_id_and_snapshot_failure_fail_closed(self):
        backup_id = self.backup()
        self.mutate_broken_state()
        self.fake.events.clear()
        with self.assertRaisesRegex((RuntimeError, SystemExit), "Invalid backup ID"):
            host.restore_action(self.root, "../escape", REV)
        self.assertEqual(self.fake.events, [])
        self.fake.fail_volume = True
        with self.assertRaisesRegex((RuntimeError, SystemExit), "volume helper"):
            host.restore_action(self.root, backup_id, REV)
        self.assertEqual((self.root / "data" / "bb.db").read_text(), "broken state\n")
        self.assertEqual((self.root / "config" / "bb.env").read_text(), "BB_TOKEN=broken\n")
        self.assertEqual(stat.S_IMODE(self.backup_dir(backup_id).stat().st_mode), 0o700)
        self.assertEqual([event for event in self.fake.events
                          if event.startswith(("start:", "stop:"))], [])

    def test_restore_mid_failure_keeps_snapshot_backup_and_reports_paths(self):
        backup_id = self.backup()
        self.mutate_broken_state()
        self.fake.events.clear()
        self.fake.fail_sqlite = True
        with self.assertRaisesRegex((RuntimeError, SystemExit), "Restore failed") as error:
            host.restore_action(self.root, backup_id, REV)
        message = str(error.exception)
        self.assertIn(backup_id, message)
        self.assertIn("pre-restore-", message)
        snapshot_dirs = [path for path in (self.root / "backups").iterdir()
                         if "-pre-restore-" in path.name]
        self.assertEqual(len(snapshot_dirs), 1)
        host._validate_backup(snapshot_dirs[0], snapshot_dirs[0].name)
        host._validate_backup(self.backup_dir(backup_id), backup_id)
        self.assertFalse(self.fake.containers[WORKER]["State"]["Running"])
        self.assertFalse(self.fake.containers["bb"]["State"]["Running"])
        self.assertFalse(self.fake.containers["bb-engine"]["State"]["Running"])

    def test_backup_estimate_measures_volumes_through_read_only_helper(self):
        import types
        estimate = host._backup_estimate(
            self.root, [], {"volume": HOME_VOLUME}, {"volume": "bb-engine_data"}, IMAGE_WORKER)
        self.assertGreaterEqual(
            estimate, self.fake.volume_sizes[HOME_VOLUME] + self.fake.volume_sizes["bb-engine_data"])
        self.assertTrue(self.fake.volumes[HOME_VOLUME].get("Mountpoint") is None)
        stdout = io.StringIO()
        with patch.object(host.shutil, "disk_usage", return_value=types.SimpleNamespace(free=1)):
            with self.assertRaisesRegex((RuntimeError, SystemExit), "free space"):
                self.backup()
        self.assertEqual([event for event in self.fake.events
                          if event.startswith(("start:", "stop:"))], [])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the SQLite helper")
    def test_sqlite_integrity_accepts_both_controller_module_layouts(self):
        script = host.SQLITE_INTEGRITY
        self.assertIn("/opt/bb/node_modules/better-sqlite3", script)
        self.assertIn("/usr/local/lib/node_modules/bb-app/node_modules/better-sqlite3", script)
        with tempfile.TemporaryDirectory() as isolated:
            base = Path(isolated)
            database = base / "data"
            database.mkdir()
            (database / "bb.db").write_bytes(b"")
            module = base / "node_modules/better-sqlite3"
            module.mkdir(parents=True)
            (module / "index.js").write_text(
                "module.exports = class { pragma() { return [{integrity_check: 'ok'}]; } close() {} };\n")
            first = base / "first" / "node_modules/better-sqlite3"
            second = base / "second" / "node_modules/better-sqlite3"
            first.mkdir(parents=True)
            shutil.rmtree(first)
            second.mkdir(parents=True)
            shutil.rmtree(second)
            for existing in (first, second):
                if existing == second:
                    shutil.copytree(module, existing)
                else:
                    existing.mkdir(parents=True)
                    (existing / "index.js").write_text((module / "index.js").read_text())
                candidate = script.replace('"/opt/bb/node_modules/better-sqlite3"', json.dumps(str(first)))
                candidate = candidate.replace(
                    '"/usr/local/lib/node_modules/bb-app/node_modules/better-sqlite3"',
                    json.dumps(str(second)))
                candidate = candidate.replace('"/home/node/.bb"', json.dumps(str(database)))
                if existing == second:
                    shutil.rmtree(first)
                result = self.real_run(["node", "-e", candidate], capture_output=True,
                                       text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
