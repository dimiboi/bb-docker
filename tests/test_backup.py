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

from scripts import archive, box, host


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
        directories = set()
        for name, data in sorted(files.items()):
            parts = name.split("/")
            for depth in range(1, len(parts)):
                directory = "./" + "/".join(parts[:depth])
                if directory not in directories:
                    directories.add(directory)
                    item = tarfile.TarInfo(directory)
                    item.type, item.mode, item.uid, item.gid = tarfile.DIRTYPE, 0o700, uid, gid
                    tar.addfile(item)
            item = tarfile.TarInfo("./" + name)
            item.size, item.mode, item.uid, item.gid = len(data), mode, uid, gid
            tar.addfile(item, io.BytesIO(data))
    return buffer.getvalue()


def archive_name(name):
    return name[2:] if name.startswith("./") else name


def tar_entries(data):
    entries = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for member in tar:
            payload = tar.extractfile(member).read() if member.isfile() else None
            entries.append((member, payload))
    return entries


def build_tar(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for member, payload in entries:
            if member.isfile():
                member.size = len(payload)
                tar.addfile(member, io.BytesIO(payload))
            else:
                tar.addfile(member)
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
        self.fail_box_start_once = False
        self.worker_disconnected = False
        self.engine_has_workloads = True
        self.active_threads = False
        self.box_source = {"requested": box.SOURCE, "resolved": f"{box.REPO}@{box.PIN} ({box.PIN[:12]})"}
        self.source_unavailable = False
        self.machines_unavailable = False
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
            HOME_VOLUME: {"Name": HOME_VOLUME, "Driver": "local", "Options": None,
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
        if command[:3] == ["network", "inspect", "bb_default"]:
            return result(json.dumps([{
                "Id": "fixture-network", "Driver": "bridge",
                "IPAM": {"Config": [{"Subnet": "172.20.0.0/16"}]}}]).encode())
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
            if "containers/*/config.v2.json" in script:
                return result(b"yes\n" if self.engine_has_workloads else b"no\n")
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
            if "tar -cf" in script:
                if self.fail_volume:
                    return result(stderr=b"volume helper failed", code=1)
                self.events.append("volume-read:" + volume)
                entries = tar_entries(self.volumes[volume]["data"])
                if "for pattern in " in script:
                    import re
                    match = re.search(r"for pattern in ([^;]+); do", script)
                    patterns = match.group(1).split() if match else []
                    entries = [(member, payload) for member, payload in entries
                               if member.name == "." or any(
                                   host._is_excluded(archive_name(member.name), [pattern])
                                   for pattern in patterns)]
                    return result(emit(build_tar(entries) if entries else b""))
                import shlex as _shlex
                tokens = _shlex.split(script)
                patterns = [archive_name(token.split("=", 1)[1])
                            for token in tokens if token.startswith("--exclude=")]
                entries = [(member, payload) for member, payload in entries
                           if member.name == "." or not host._is_excluded(
                               archive_name(member.name), patterns)]
                return result(emit(build_tar(entries)))
            if "tar -xzf" in script:
                self.events.append("volume-restore:" + volume)
                data = stdin_source.read() if hasattr(stdin_source, "read") else b""
                self.volumes[volume]["data"] = gzip.decompress(data)
                return result()
            if "tar -xf" in script:
                self.events.append("volume-restore-preserved:" + volume)
                data = stdin_source.read() if hasattr(stdin_source, "read") else b""
                current = tar_entries(self.volumes[volume]["data"])
                seen = {member.name for member, _ in current}
                for member, payload in tar_entries(data):
                    if member.name not in seen:
                        current.append((member, payload))
                        seen.add(member.name)
                self.volumes[volume]["data"] = build_tar(current)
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
                self.events.append("plugin-source")
                if self.source_unavailable:
                    return result(code=1, stderr=b"private CLI error")
                return result(json.dumps(self.box_source).encode())
        if command == ["exec", "bb", "bb", "box", "install-id", "--json"]:
            return result(json.dumps({"installId": self.worker()["Config"]["Labels"]["bbbox.install"]}).encode())
        if command[:5] == ["exec", "bb", "bb", "box", "config"]:
            return result(json.dumps(self.box_config).encode())
        if command[:5] == ["exec", "bb", "bb", "box", "machines"]:
            if self.machines_unavailable:
                return result(code=1, stderr=b"private CLI error")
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
            connected = running and not self.worker_disconnected
            return result(json.dumps([{"id": MACHINE, "name": "dev-box",
                                       "machineProviderId": "bb-box",
                                       "status": "connected" if connected else "disconnected"}]).encode())
        if command[:5] == ["exec", "bb", "bb", "box", "stop"]:
            self.worker()["State"].update(Running=False, Status="exited", Pid=0)
            self.events.append("stop:worker")
            return result(b'{"ok":true}')
        if command[:5] == ["exec", "bb", "bb", "box", "start"]:
            if self.fail_box_start_once:
                self.fail_box_start_once = False
                return result(stderr=b"unknown_command", code=1)
            self.worker()["State"].update(Running=True, Status="running", Pid=20)
            self.events.append("start:worker")
            return result(b'{"ok":true}')
        raise AssertionError(command)


class BackupTest(unittest.TestCase):
    def setUp(self):
        # A BB worker running the tests may select a box outside FakeDocker.
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("BB_BOX_ID", None)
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
                         "config/controller.json", "security/codex-policy/requirements.toml",
                         "worker/codex_guard.py", "security/browser-clone.json"):
                target = directory / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO / name, target)
            record = self.root / "releases" / (revision + ".json")
            record.write_text(json.dumps({
                "archive": host.digest(host.files(directory)),
                "images": {"bb": IMAGE_BB, "bb-security": IMAGE_SEC},
                "worker": {"image": IMAGE_WORKER, "tag": "fixture/worker:1"},
                **({"bbBoxSource": {"origin": box.REPO, "commit": box.PIN}} if revision == REV else {}),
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
            patch.object(host, "codex_inventory", return_value={
                "homes": {"bb.local-38886": True}, "locked": True,
                "policy": host.codex_target(REPO)["policy"]}),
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

    def declare_source(self, revision, source):
        path = self.root / "releases" / (revision + ".json")
        record = json.loads(path.read_text())
        if source is None:
            record.pop("bbBoxSource", None)
        else:
            record["bbBoxSource"] = source
        path.write_text(json.dumps(record))

    def test_capture_binds_complete_observation_to_current_instead_of_candidate_or_previous(self):
        self.declare_source(PREV, {"origin": box.REPO, "commit": "5" * 40})
        backup_id = self.backup(sha="c" * 40)
        directory = self.backup_dir(backup_id)
        manifest = host._validate_backup(directory, backup_id)
        self.assertEqual(manifest["schema"], 1)
        self.assertEqual(manifest["bbBoxCompatibility"], {"release": REV, "status": "match"})
        self.assertEqual(manifest["worker"]["machine"], MACHINE)
        self.assertIn("scripts/deploy.py restore", (directory / "RESTORE.md").read_text())
        start = self.fake.events.index("plugin-source")
        self.assertEqual(self.fake.events[start + 1], "stop:worker")
        raw = (directory / "manifest.json").read_text()
        self.assertNotIn(box.SOURCE, raw)
        self.assertNotIn(self.fake.box_source["resolved"], raw)
        self.assertIn("manifest.json", (directory / "SHA256SUMS").read_text())
        (directory / "manifest.json").write_text(raw.replace('"status": "match"', '"status": "unknown"'))
        with self.assertRaisesRegex(SystemExit, "checksum"):
            host._validate_backup(directory, backup_id)

    def test_incompatible_pre_deploy_backup_verifies_and_reports_manual_recovery(self):
        self.declare_source(REV, {"origin": box.REPO, "commit": "5" * 40})
        backup_id = self.backup(reason="pre-deploy-ccccccc", sha="c" * 40, automatic=True)
        directory = self.backup_dir(backup_id)
        self.assertEqual(host._validate_backup(directory, backup_id)["bbBoxCompatibility"],
                         {"release": REV, "status": "mismatch"})
        guide = (directory / "RESTORE.md").read_text()
        self.assertIn("Manual recovery only", guide)
        self.assertIn("Manual recovery only", self.output.getvalue())
        self.assertNotIn("scripts/deploy.py restore", guide)
        self.assertTrue(self.fake.worker()["State"]["Running"])

    def test_incomplete_observations_are_unknown(self):
        for scenario in ("unavailable CLI", "incomplete fields", "missing declaration", "changed pointer"):
            with self.subTest(scenario=scenario):
                def switch_pointer(*args, **kwargs):
                    outcome = observe(*args, **kwargs)
                    if scenario == "changed pointer":
                        (self.root / "current").unlink()
                        (self.root / "current").symlink_to("releases/" + PREV)
                    return outcome

                observe = host._observe_bb_box_source
                with patch.object(host, "_observe_bb_box_source", side_effect=switch_pointer), patch.object(
                        self.fake, "source_unavailable", scenario == "unavailable CLI"), patch.dict(
                        self.fake.box_source, **({"resolved": None} if scenario == "incomplete fields" else {})):
                    if scenario == "missing declaration":
                        self.declare_source(REV, None)
                    if scenario == "changed pointer":
                        self.declare_source(REV, {"origin": box.REPO, "commit": box.PIN})
                    backup_id = self.backup()
                manifest = host._validate_backup(self.backup_dir(backup_id), backup_id)
                self.assertEqual(manifest["bbBoxCompatibility"],
                                 {"release": PREV if scenario == "changed pointer" else REV, "status": "unknown"})
                self.assertNotIn("private CLI error", self.output.getvalue())

    def test_source_matched_backup_without_enrollment_is_manual_only(self):
        self.fake.worker()["State"].update(Running=False, Status="exited", Pid=0)
        with patch.object(self.fake, "machines_unavailable", True):
            backup_id = host.backup_action(self.root, REV, "manual")
        directory = self.backup_dir(backup_id)
        manifest = host._validate_backup(directory, backup_id)
        self.assertEqual(manifest["bbBoxCompatibility"], {"release": REV, "status": "match"})
        self.assertEqual(manifest["worker"]["machine"], "")
        guide = (directory / "RESTORE.md").read_text()
        self.assertIn("verified BB machine enrollment. Manual recovery only.", guide)
        self.assertNotIn("scripts/deploy.py restore", guide)

        events = list(self.fake.events)
        paths = set(self.root.rglob("*"))
        data = (self.root / "data" / "bb.db").read_bytes()
        volume = self.fake.volumes[HOME_VOLUME]["data"]
        with patch.object(host, "_create_backup") as snapshot, patch.object(host, "docker") as docker:
            with self.assertRaisesRegex(SystemExit, r"verified BB machine enrollment\. Manual recovery only"):
                host.restore_action(self.root, backup_id, REV)
            snapshot.assert_not_called()
            docker.assert_not_called()
        self.assertEqual(self.fake.events, events)
        self.assertFalse(self.fake.worker()["State"]["Running"])
        self.assertEqual(self.fake.volumes[HOME_VOLUME]["data"], volume)
        self.assertEqual(set(self.root.rglob("*")), paths)
        self.assertEqual((self.root / "data" / "bb.db").read_bytes(), data)
        self.assertEqual(host.pointer(self.root, "current"), REV)
        self.assertEqual(host.pointer(self.root, "previous"), PREV)

    def test_source_matched_backup_without_worker_home_is_manual_only(self):
        volume = self.fake.volumes.pop(HOME_VOLUME)
        with self.assertRaisesRegex(SystemExit, "home volume is missing"):
            host.backup_action(self.root, REV, "manual")
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertEqual(self.fake.events, [])
        self.fake.worker()["State"].update(Running=False, Status="exited", Pid=0)
        backup_id = host.backup_action(self.root, REV, "manual")
        directory = self.backup_dir(backup_id)
        manifest = host._validate_backup(directory, backup_id)
        self.assertEqual(manifest["bbBoxCompatibility"], {"release": REV, "status": "match"})
        self.assertEqual(manifest["worker"]["machine"], MACHINE)
        self.assertIs(manifest["worker"]["volumePresent"], False)
        self.assertFalse((directory / "worker-home.tar.gz").exists())
        guide = (directory / "RESTORE.md").read_text()
        self.assertIn("does not include the worker home volume. Manual recovery only.", guide)
        self.assertNotIn("scripts/deploy.py restore", guide)

        self.fake.volumes[HOME_VOLUME] = volume
        contents = volume["data"] = volume_tar({"marker": b"newer home\n"})
        events = list(self.fake.events)
        tree = set(self.root.rglob("*"))
        with patch.object(host, "_create_backup") as snapshot, patch.object(host, "docker") as docker:
            with self.assertRaisesRegex(SystemExit, r"worker home volume\. Manual recovery only"):
                host.restore_action(self.root, backup_id, REV)
            snapshot.assert_not_called()
            docker.assert_not_called()
        self.assertEqual(self.fake.events, events)
        self.assertEqual(volume["data"], contents)
        self.assertEqual(set(self.root.rglob("*")), tree)
        self.assertEqual((self.root / "data/bb.db").read_text(), "controller state\n")
        self.assertEqual(host.pointer(self.root, "current"), REV)
        self.assertEqual(host.pointer(self.root, "previous"), PREV)

    def test_restore_refuses_invalid_or_unbound_source_before_touching_live_state(self):
        backup_id = self.backup()
        directory = self.backup_dir(backup_id)
        original = json.loads((directory / "manifest.json").read_text())
        events = list(self.fake.events)
        data = (self.root / "data" / "bb.db").read_bytes()
        for evidence in (None, [], {"release": PREV, "status": "match"},
                         {"release": REV, "status": ["match"]},
                         {"release": REV, "status": "mismatch"},
                         {"release": REV, "status": "unknown"}):
            with self.subTest(evidence=evidence):
                manifest = original.copy()
                manifest.pop("bbBoxCompatibility")
                if evidence is not None:
                    manifest["bbBoxCompatibility"] = evidence
                self.re_sign(directory, "manifest.json", json.dumps(manifest).encode())
                with patch.object(host, "_create_backup") as snapshot:
                    with self.assertRaisesRegex(SystemExit, "Manual recovery only"):
                        host.restore_action(self.root, backup_id, REV)
                    snapshot.assert_not_called()
                self.assertEqual(self.fake.events, events)
                self.assertEqual((self.root / "data" / "bb.db").read_bytes(), data)
                self.assertEqual(host.pointer(self.root, "current"), REV)
                self.assertEqual(host.pointer(self.root, "previous"), PREV)
                self.assertTrue(directory.is_dir())

    def test_restore_without_worker_or_current_reaches_snapshot_without_source_record(self):
        backup_id = self.backup()
        directory = self.backup_dir(backup_id)
        original = json.loads((directory / "manifest.json").read_text())
        original.pop("bbBoxCompatibility")
        for fields in ({"worker": {"present": False}}, {"releases": {"current": None, "previous": None}}):
            with self.subTest(fields=fields):
                self.re_sign(directory, "manifest.json", json.dumps({**original, **fields}).encode())
                with patch.object(host, "_create_backup", side_effect=RuntimeError("snapshot reached")):
                    with self.assertRaisesRegex(RuntimeError, "snapshot reached"):
                        host.restore_action(self.root, backup_id, REV)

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
        self.assertFalse((directory / "images.tar.gz").exists())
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

    def test_backup_refuses_tmpfs_backing_before_stopping_or_mounting_the_home(self):
        volume = self.fake.volumes[HOME_VOLUME]
        contents = volume["data"]
        volume["Options"] = {"type": "tmpfs", "device": "tmpfs", "o": "size=1g"}
        with patch.object(host, "_volume_helper") as helper:
            with self.assertRaisesRegex(RuntimeError, "uses tmpfs.*Preserve its files"):
                self.backup()
            helper.assert_not_called()
        self.assertEqual(self.fake.events, [])
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertEqual(volume["data"], contents)
        self.assertFalse((self.root / "backups").exists())
        volume["Options"] = None
        backup_id = self.backup()
        self.assertIn("worker_home", host._validate_backup(self.backup_dir(backup_id), backup_id)["components"])

    def test_backup_refuses_inherited_home_before_stopping_worker(self):
        self.fake.worker()["HostConfig"]["VolumesFrom"] = ["donor:rw"]
        with self.assertRaisesRegex(RuntimeError, "inherited BB Box home"):
            self.backup()
        self.assertEqual(self.fake.events, [])
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertFalse((self.root / "backups").exists())

    def test_archive_metadata_xattr_acl_and_ugos_exception(self):
        attributes = {"SCHILY.xattr.user.test": "value",
                      "SCHILY.acl.access": "user:1000:rwx"}
        key = "SCHILY.xattr.ug.archive_bit"
        flag = {key: "\x13\0\0\0"}

        def manifest(*, attrs=attributes, uid=1000, mode=0o640, content=b"data",
                     file="file", link="link", hardlink=True):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
                root = tarfile.TarInfo(".")
                root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o750, 1000, 1002
                tar.addfile(root)
                item = tarfile.TarInfo(file)
                item.mode, item.uid, item.gid = mode, uid, 1002
                item.size = len(content)
                item.pax_headers = attrs
                tar.addfile(item, io.BytesIO(content))
                item = tarfile.TarInfo(link)
                item.mode, item.uid, item.gid = mode, uid, 1002
                if hardlink:
                    item.type, item.linkname = tarfile.LNKTYPE, file
                    tar.addfile(item)
                else:
                    item.size, item.pax_headers = len(content), attrs
                    tar.addfile(item, io.BytesIO(content))
            return archive._manifest(*archive._read_archive(buffer))

        expected = manifest()
        self.assertEqual(expected["file"][1], (1000, 1002, 0o640))
        self.assertEqual(expected["file"], expected["link"])
        self.assertEqual(dict(expected["file"][3]), attributes)
        self.assertTrue(archive._matches_restore(
            expected, manifest(attrs={**attributes, **flag}, file="link", link="file")))
        for changes in (
            {"uid": 2}, {"mode": 0o600}, {"content": b"changed"}, {"hardlink": False},
            {"attrs": flag}, {"attrs": {**attributes, key: "unexpected"}},
            {"attrs": {**attributes, **flag, "SCHILY.xattr.security.capability": "extra"}},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(archive._matches_restore(expected, manifest(**changes)))
        self.assertFalse(archive._matches_restore(
            manifest(attrs={**attributes, key: "original"}), manifest(attrs={**attributes, **flag})))
        self.assertFalse(archive._matches_restore(manifest(attrs={**attributes, **flag}), expected))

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

    def test_backup_retries_transient_unknown_box_start_after_restart(self):
        self.fake.fail_box_start_once = True
        backup_id = self.backup()
        host._validate_backup(self.backup_dir(backup_id), backup_id)
        self.assertTrue(self.fake.containers[WORKER]["State"]["Running"])
        self.assertEqual([event for event in self.fake.events
                          if event.startswith(("stop:", "start:"))],
                         ["stop:worker", "stop:engine", "stop:bb",
                          "start:bb", "start:worker", "start:engine"])

    def test_verified_backup_is_published_when_restart_verification_fails(self):
        self.fake.worker_disconnected = True
        with self.assertRaisesRegex((RuntimeError, SystemExit), "was verified"):
            self.backup()
        backups = sorted(path for path in (self.root / "backups").iterdir()
                         if not path.name.startswith("."))
        self.assertEqual(len(backups), 1)
        host._validate_backup(backups[0], backups[0].name)
        self.assertTrue(self.fake.containers[WORKER]["State"]["Running"])
        self.assertTrue(self.fake.containers["bb"]["State"]["Running"])
        self.assertTrue(self.fake.containers["bb-engine"]["State"]["Running"])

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
        for name in ("bb", WORKER):
            self.fake.containers[name]["State"].update(Running=False, Status="exited")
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
        self.assertNotIn("images-load", self.fake.events)
        self.assertIn("volume-restore:" + HOME_VOLUME, self.fake.events)
        self.assertIn("volume-restore:bb-engine_data", self.fake.events)
        self.assertIn("sqlite-check", self.fake.events)
        snapshot = self.root / "backups" / snapshot_id
        snapshot_manifest = host._validate_backup(snapshot, snapshot_id)
        self.assertEqual(snapshot_manifest["id"], snapshot_id)
        self.assertEqual(snapshot_manifest["bbBoxCompatibility"], {"release": PREV, "status": "unknown"})
        self.assertIn("Manual recovery only", (snapshot / "RESTORE.md").read_text())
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
        self.fake.worker()["State"].update(Running=False, Status="exited", Pid=0)
        home = self.fake.volumes.pop(HOME_VOLUME)
        del self.fake.volumes["bb-engine_data"]
        snapshot_id = host.restore_action(self.root, backup_id, REV)
        snapshot = self.backup_dir(snapshot_id)
        manifest = host._validate_backup(snapshot, snapshot_id)
        self.assertIs(manifest["worker"]["volumePresent"], False)
        self.assertEqual(manifest["bbBoxCompatibility"], {"release": REV, "status": "match"})
        self.assertFalse((snapshot / "worker-home.tar.gz").exists())
        self.assertIn("Manual recovery only", (snapshot / "RESTORE.md").read_text())
        self.assertIn("volume-create:" + HOME_VOLUME, self.fake.events)
        self.assertEqual(self.fake.volumes[HOME_VOLUME]["Labels"], home["Labels"])
        self.assertEqual(self.fake.volumes[HOME_VOLUME]["data"], home["data"])
        self.assertTrue(self.fake.worker()["State"]["Running"])
        volume = self.fake.volumes["bb-engine_data"]
        self.assertEqual(volume["Labels"], {"role": "engine"})
        self.assertIn("volume-create:bb-engine_data", self.fake.events)

    def test_offline_worker_restart_requires_an_owned_home(self):
        for item in (self.fake.worker(), self.fake.containers["bb"]):
            item["State"].update(Running=False, Status="exited", Pid=0)
        worker = {"present": True, "box": BOX, "container": WORKER}

        def start():
            host._start_runtime(worker, {}, start_controller=False, start_worker=True,
                                start_engine=False, verify_services=False, strict=False)

        home = self.fake.volumes.pop(HOME_VOLUME)
        with self.assertRaisesRegex(SystemExit, "home volume is missing"):
            start()
        self.fake.volumes[HOME_VOLUME] = home
        with patch.dict(home["Labels"], {"bbbox.home": "false"}):
            with self.assertRaisesRegex(SystemExit, "home volume labels"):
                start()
        self.assertEqual(self.fake.events, [])
        self.assertFalse(self.fake.worker()["State"]["Running"])
        start()
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertEqual(self.fake.events, ["start:worker"])

    def test_restore_refuses_tmpfs_destination_before_snapshot_or_volume_writes(self):
        backup_id = self.backup()
        volume = self.fake.volumes[HOME_VOLUME]
        contents = volume["data"]
        self.fake.events.clear()
        data = (self.root / "data/bb.db").read_bytes()
        volume["Options"] = {"type": "tmpfs", "device": "tmpfs"}
        with patch.object(host, "_create_backup") as snapshot, patch.object(host, "_volume_helper") as helper:
            with self.assertRaisesRegex(RuntimeError, "uses tmpfs"):
                host.restore_action(self.root, backup_id, REV)
            snapshot.assert_not_called()
            helper.assert_not_called()
        self.assertEqual(self.fake.events, [])
        self.assertEqual((self.root / "data/bb.db").read_bytes(), data)
        self.assertEqual(volume["data"], contents)
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertEqual(host.pointer(self.root, "current"), REV)
        self.assertEqual(host.pointer(self.root, "previous"), PREV)
        self.assertTrue(self.backup_dir(backup_id).is_dir())

    def test_restore_write_rechecks_home_storage(self):
        volume = self.fake.volumes[HOME_VOLUME]
        volume["Options"] = {"type": "tmpfs"}
        with patch.object(host, "_volume_helper") as helper:
            with self.assertRaisesRegex(RuntimeError, "uses tmpfs"):
                host._restore_volume(HOME_VOLUME, volume["Labels"], IMAGE_WORKER,
                                     self.root / "unused.tar.gz", self.root, worker_home=True)
            helper.assert_not_called()
        self.assertEqual(self.fake.events, [])

    def test_restore_refuses_an_unsafe_live_home_after_the_snapshot_before_stops(self):
        backup_id = self.backup()
        self.fake.events.clear()
        volume = self.fake.volumes[HOME_VOLUME]

        def snapshot(*args, **kwargs):
            volume["Options"] = {"type": "tmpfs"}
            return backup_id

        with patch.object(host, "_create_backup", side_effect=snapshot):
            with self.assertRaisesRegex(RuntimeError, "uses tmpfs"):
                host.restore_action(self.root, backup_id, REV)
        self.assertEqual(self.fake.events, [])
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertEqual(host.pointer(self.root, "current"), REV)

    def test_restore_failure_cleanup_leaves_tmpfs_worker_running(self):
        self.fake.volumes[HOME_VOLUME]["Options"] = {"type": "tmpfs"}
        host._emergency_stop()
        self.assertTrue(self.fake.worker()["State"]["Running"])
        self.assertNotIn("stop:worker", self.fake.events)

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

    def test_backup_scoped_excludes_engine_volume_and_reports(self):
        extra = []
        for name in ("data/.bb/plugins/cache/pkg.py", "data/.npm/cache", "data/.bb/logs/log"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("excluded\n")
            extra.append(name)
        worker_data = volume_tar({
            "marker": b"home-state\n",
            "projects/app/notes.txt": b"unpushed work\n",
            ".ssh/authorized_keys": b"key\n",
            ".ssh/id_ed25519": b"private-key\n",
            ".bb-machines/bb.local/config.json": b"machine config\n",
            ".bb-machines/bb.local/thread-storage/thread.json": b"thread state\n",
            ".npm/_cacache/cache": b"cache\n",
            "stocktmp/debug.log": b"debug\n",
            ".codex/packages/standalone/pkg": b"package\n",
            ".local/share/claude/version": b"runtime\n",
            ".cache/cache": b"cache\n",
            ".bb-machines/bb.local/plugins/plugin.js": b"plugin\n",
        })
        self.fake.volumes[HOME_VOLUME]["data"] = worker_data
        self.fake.engine_has_workloads = False
        self.fake.events.clear()
        backup_id = self.backup()
        manifest = host._validate_backup(self.backup_dir(backup_id), backup_id)
        output = self.output.getvalue()
        self.assertIn("Backup projected payload:", output)
        self.assertIn("image archives: skipped", output)
        self.assertIn("engine volume: skipped (no containers or volumes)", output)
        self.assertIn("services stopped ", output)
        self.assertIn("size ", output)
        self.assertEqual(manifest["includeImages"], False)
        self.assertEqual(manifest["automatic"], False)
        self.assertEqual(manifest["excludes"]["data"], list(host.DATA_BACKUP_EXCLUDES))
        self.assertEqual(manifest["excludes"]["workerHome"], list(host.WORKER_HOME_EXCLUDES))
        self.assertFalse(manifest["engine"]["volumeIncluded"])
        self.assertEqual(manifest["engine"]["volumeSkipped"], "no containers or volumes")
        directory = self.backup_dir(backup_id)
        self.assertFalse((directory / "engine-data.tar.gz").exists())
        self.assertFalse((directory / "images.tar.gz").exists())
        with (directory / "data.tar.gz").open("rb") as stream:
            entries, _ = archive._read_archive(stream, require_root=False)
        for name in extra:
            if name == "data/.bb/plugins/cache/pkg.py":
                self.assertIn(name, entries)
            else:
                self.assertNotIn(name, entries)
        self.assertIn("data/bb.db", entries)
        with (directory / "worker-home.tar.gz").open("rb") as stream:
            entries, _ = archive._read_archive(stream, require_root=True)
        for name in (".npm/_cacache/cache", "stocktmp/debug.log",
                     ".codex/packages/standalone/pkg", ".local/share/claude/version",
                     ".cache/cache", ".bb-machines/bb.local/plugins/plugin.js"):
            self.assertNotIn(name, entries)
        for name in ("projects/app/notes.txt", ".ssh/id_ed25519",
                     ".bb-machines/bb.local/config.json",
                     ".bb-machines/bb.local/thread-storage/thread.json"):
            self.assertIn(name, entries)
        stop_events = [event for event in self.fake.events if event.startswith("stop:")]
        self.assertEqual(stop_events, ["stop:worker", "stop:bb"])

    def test_restore_preserves_excluded_live_worker_home_paths(self):
        self.fake.volumes[HOME_VOLUME]["data"] = volume_tar({
            "marker": b"backup-home\n",
            "projects/app/notes.txt": b"backup-work\n",
            ".npm/_cacache/cache": b"backup-cache\n",
            "stocktmp/debug.log": b"backup-debug\n",
        })
        self.fake.engine_has_workloads = False
        backup_id = self.backup()
        self.fake.volumes[HOME_VOLUME]["data"] = volume_tar({
            "marker": b"broken-home\n",
            ".npm/_cacache/cache": b"live-cache\n",
            "stocktmp/debug.log": b"live-debug\n",
            "projects/app/notes.txt": b"broken-work\n",
        })
        engine_data = self.fake.volumes["bb-engine_data"]["data"]
        self.fake.events.clear()
        host.restore_action(self.root, backup_id, REV)
        restored = {archive_name(member.name): payload or b""
                    for member, payload in tar_entries(self.fake.volumes[HOME_VOLUME]["data"])
                    if member.name != "."}
        self.assertEqual(restored["projects/app/notes.txt"], b"backup-work\n")
        self.assertEqual(restored[".npm/_cacache/cache"], b"live-cache\n")
        self.assertEqual(restored["stocktmp/debug.log"], b"live-debug\n")
        self.assertEqual(self.fake.volumes["bb-engine_data"]["data"], engine_data)
        self.assertIn("volume-restore-preserved:" + HOME_VOLUME, self.fake.events)
        self.assertNotIn("volume-restore:bb-engine_data", self.fake.events)

    def test_optional_compressed_image_archive(self):
        backup_id = self.backup(include_images=True)
        manifest = host._validate_backup(self.backup_dir(backup_id), backup_id)
        self.assertTrue(manifest["includeImages"])
        images = self.backup_dir(backup_id) / "images.tar.gz"
        self.assertTrue(images.is_file())
        self.assertTrue(images.read_bytes().startswith(b"\x1f\x8b"))
        self.assertIn("images.tar.gz", manifest["components"]["images"]["file"])
        self.fake.events.clear()
        self.mutate_broken_state()
        restored_id = host.restore_action(self.root, backup_id, REV)
        self.assertTrue(restored_id)
        self.assertIn("images-load", self.fake.events)

    def test_restore_requires_local_image_when_archive_skipped(self):
        missing = "sha256:" + "f" * 64
        with self.assertRaisesRegex(RuntimeError, "image archives were not included"):
            host._restore_images({"images": [{"id": missing, "tags": ["fixture/missing:1"]}]},
                                 None)

    def test_automatic_backup_retention_preserves_manual_and_pre_restore(self):
        manual = self.backup(reason="manual", id_override="20261223T000000Z-manual")
        snapshot = self.backup(reason="pre-restore", automatic=False,
                               id_override="20261223T000000Z-pre-restore-old")
        auto = []
        for index in range(1, 5):
            with patch.object(self.fake, "source_unavailable", index % 2 == 1):
                backup_id = self.backup(reason="pre-deploy-aaaaaaa", automatic=True,
                                        id_override=f"20261223T00000{index}Z-pre-deploy-aaaaaaa")
            auto.append(backup_id)
        backups = {path.name for path in (self.root / "backups").iterdir()
                   if not path.name.startswith(".")}
        self.assertIn(manual, backups)
        self.assertIn(snapshot, backups)
        self.assertNotIn(auto[0], backups)
        self.assertEqual(set(auto[1:]) & backups, set(auto[1:]))
        self.assertEqual(len([name for name in backups if "pre-deploy" in name]), 3)
        self.assertIn("Pruned automatic backup", self.output.getvalue())

    def test_backup_estimate_measures_volumes_through_read_only_helper(self):
        import types
        estimate = host._backup_estimate(
            self.root, [], {"present": True, "volume": HOME_VOLUME},
            {"present": True, "volume": "bb-engine_data", "volumeIncluded": True},
            IMAGE_WORKER, include_images=False)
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
