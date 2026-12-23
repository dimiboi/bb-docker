"""Offline deployment lifecycle through the client and the streamed host script."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
import zlib


REPO = Path(__file__).resolve().parents[1]
FIRST, SECOND, THIRD = ("a" * 40, "b" * 40, "c" * 40)
WORKER = "1" * 64
SERVICES = {"bb-security": "bb-security", "setup": "bb-setup", "bb": "bb"}
TAGS = {"bb-security": "fixture/loader:1", "setup": "fixture/bb:1", "bb": "fixture/bb:1"}


def stat_mode(path):
    import stat
    return stat.S_IMODE(path.stat().st_mode)


def fake_command(executable, args):
    """Simulate git inputs, SSH's argv/stdin handoff and a persistent Docker daemon."""
    work = Path(os.environ["DEPLOY_FIXTURE"])
    if executable == "git":
        if args[0] == "rev-parse":
            print((work / "revision").read_text())
        elif args[0] == "show":
            sys.stdout.write((work / args[1].split(":", 1)[1]).read_text())
        elif args[0] == "archive":
            sys.stdout.buffer.write((work / "release.tar").read_bytes())
        else:
            assert args[0] in ("status", "ls-tree"), args
        return
    if executable == "ssh":
        python, flag, program, *remote = shlex.split(args[-1])
        assert (python, flag) == ("python3", "-c"), args[:-1]
        # Substitute the host-only socket path. Everything else runs in a new interpreter.
        match = re.search(r"b64decode\('([^']+)'\)", program)
        if match:
            source = zlib.decompress(base64.b64decode(match.group(1))).decode()
            source = source.replace('SOCKET = "/var/run/docker.sock"',
                                    f'SOCKET = {str(work / "docker.sock")!r}')
            encoded = base64.b64encode(zlib.compress(source.encode(), 9)).decode()
            program = ("import base64,zlib;exec(zlib.decompress("
                       f"base64.b64decode({encoded!r})))")
        else:
            program = program.replace('SOCKET = "/var/run/docker.sock"',
                                      f'SOCKET = {str(work / "docker.sock")!r}')
        os.execv(sys.executable, [sys.executable, "-c", program, *remote])

    assert executable == "docker", executable
    state_file = work / "docker.json"
    state = json.loads(state_file.read_text())
    containers, tags = state["containers"], state["tags"]
    if args[0] == "exec" and args[1] in containers:
        assert containers[args[1]]["State"]["Running"]
    if args[:2] == ["compose", "version"]:
        return
    if args[0] == "compose":
        assert args[1:3] == ["-p", "bb"], args
        assert args[3:7:2] == ["--env-file", "-f"], args
        assert args[6] == "docker-compose.yaml" and Path(args[6]).is_file(), args
        words = args[9:] if args[7] == "-f" else args[7:]
        action, *options = words
        data = str(work / "host/data")
        assert os.environ["BB_DATA_DIR"] == data
        environment = {"BB_APP_URL": "http://bb.local",
                       "BB_BOX_ID": os.environ.get("BB_BOX_ID", "")}
        policy = Path("security/loader/policy")
        seccomp = Path("security/seccomp.json")
        if action == "config":
            if options == ["--format", "json"]:
                model = {s: {"image": tag} for s, tag in TAGS.items()}
                for service in ("bb", "setup"):
                    model[service]["volumes"] = [{"target": "/home/node", "source": data, "type": "bind"}]
                model["setup"]["build"] = {"context": str(Path.cwd())}
                model["bb-security"].update(
                    pids_limit=16, network_mode="none", read_only=True, cap_drop=["ALL"],
                    cap_add=["MAC_ADMIN"], security_opt=["no-new-privileges:true"],
                    volumes=[dict(target="/aa/.load", source="/sys/kernel/security/apparmor/.load",
                                  type="bind")])
                model["bb"].update(environment=environment, cap_drop=["ALL"],
                                   security_opt=["no-new-privileges:true"],
                                   ports=[dict(target=38886, published="38886", host_ip="127.0.0.1")])
                print(json.dumps({"services": model}))
            else:
                assert options == ["-q"], args
            return
        service = options[-1]
        state["actions"].append(words)
        if action == "build":
            tags[TAGS[service]] = "sha256:" + str(len(state["actions"])).zfill(64)
        else:
            assert action == "up" and "--no-build" in options and "--no-deps" in options, args
            if service == state["fail_up"]:
                state_file.write_text(json.dumps(state))
                sys.exit(1)
            if service == "setup":
                (Path(data) / "bootstrap").write_text("initialized")
            if service == "bb":
                state["network"] = "fixture-network"
            containers[SERVICES[service]] = {
                "Id": str(len(state["actions"])), "Image": tags[TAGS[service]],
                "HostConfig": {"PidsLimit": state.get("applied_pids", 16), "NetworkMode": "bb_default",
                               "MaskedPaths": ["/proc/kcore"], "ReadonlyPaths": ["/proc/sys"],
                               "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges=true"],
                               "PortBindings": {"38886/tcp": [dict(HostIp="127.0.0.1", HostPort="38886")]}},
                "Config": {"Labels": {"com.docker.compose.project": "bb",
                                      "com.docker.compose.service": service},
                           "Env": [f"{k}={v}" for k, v in environment.items()]},
                "State": {"Status": "exited" if service == "setup" else "running",
                          "Running": service != "setup", "ExitCode": 0},
                "Mounts": [{"Destination": "/home/node", "Source": data, "Type": "bind", "RW": True}],
                "NetworkSettings": {"Networks": {"bb_default": {}}},
                "policy": policy.read_text(), "seccomp": seccomp.read_text(),
                "recovery": state.get("bad_mount") or Path("security/recover.sh").read_text(),
            }
            if service == "bb-security":
                loader = containers[service]
                loader["HostConfig"].update(NetworkMode="none", ReadonlyRootfs=True,
                                            CapAdd=["CAP_MAC_ADMIN"], PortBindings={})
                loader["NetworkSettings"]["Networks"] = {"none": {}}
                loader["Mounts"] = [dict(Destination="/aa/.load", Type="bind", RW=True,
                                         Source="/sys/kernel/security/apparmor/.load")]
    elif args[:2] == ["image", "inspect"]:
        if len(args) >= 3 and args[2] == "--format":
            print(tags[args[-1]])
        else:
            image_id = args[2]
            if not image_id.startswith("sha256:"):
                image_id = tags[image_id]
            repo_tags = [tag for tag, value in tags.items() if value == image_id]
            print(json.dumps([{"Id": image_id, "RepoTags": repo_tags, "Size": 1024}]))
    elif args[0] == "save":
        assert args[1] == "-o", args
        if state.get("fail_save"):
            state_file.write_text(json.dumps(state))
            sys.exit(1)
        output = Path(args[2])
        rows, seen = [], set()
        for reference in args[3:]:
            image_id = reference if reference.startswith("sha256:") else tags[reference]
            if image_id in seen:
                continue
            seen.add(image_id)
            hex_id = image_id.split(":", 1)[1]
            rows.append({"Config": hex_id + ".json",
                         "RepoTags": [tag for tag, value in tags.items() if value == image_id],
                         "Layers": []})
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
            manifest_bytes = json.dumps(rows).encode()
            item = tarfile.TarInfo("manifest.json")
            item.size = len(manifest_bytes)
            archive.addfile(item, io.BytesIO(manifest_bytes))
            for row in rows:
                config = b"{}"
                item = tarfile.TarInfo(row["Config"])
                item.size = len(config)
                archive.addfile(item, io.BytesIO(config))
        output.write_bytes(buffer.getvalue())
    elif args[:2] == ["volume", "inspect"]:
        name = args[2]
        if name != "bbbox-fixture-home" or WORKER not in containers:
            sys.stderr.write("Error: no such volume\n")
            sys.exit(1)
        labels = containers[WORKER]["Config"]["Labels"]
        print(json.dumps([{"Name": name, "Labels": {
            "bbbox.box": labels["bbbox.box"], "bbbox.install": labels["bbbox.install"],
            "bbbox.home": "true"}}]))
    elif args[:2] == ["volume", "create"]:
        return
    elif args[0] == "run":
        if state.get("fail_backup"):
            state_file.write_text(json.dumps(state))
            sys.exit(1)
        if "du -sb" in args[-1]:
            sys.stdout.buffer.write(b"1024\t.\n")
        else:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
                root = tarfile.TarInfo(".")
                root.type, root.mode, root.uid, root.gid = tarfile.DIRTYPE, 0o700, 1000, 1000
                archive.addfile(root)
                data = b"worker-home\n"
                item = tarfile.TarInfo("./marker")
                item.size, item.mode, item.uid, item.gid = len(data), 0o600, 1000, 1000
                archive.addfile(item, io.BytesIO(data))
            sys.stdout.buffer.write(buffer.getvalue())
    elif args[0] == "stop":
        container = containers.get(args[-1])
        if container:
            container["State"]["Running"] = False
            container["State"]["Status"] = "exited"
    elif args[0] == "start":
        container = containers.get(args[-1])
        if container:
            container["State"]["Running"] = True
            container["State"]["Status"] = "running"
    elif args[:2] == ["image", "tag"]:
        _, _, image, tag = args
        assert image in tags.values() or any(c.get("Image") == image for c in containers.values())
        tags[tag] = image
        state["actions"].append(args)
    elif args[:2] == ["ps", "-a"]:
        print("\n".join(name for name in containers if name != WORKER))
    elif args[:2] == ["ps", "-aq"]:
        print(WORKER if WORKER in containers else "")
    elif args[:2] == ["network", "ls"]:
        print("bb_default" if state["network"] else "")
    elif args[:3] == ["network", "inspect", "bb_default"]:
        print(json.dumps([{"Id": state["network"], "Driver": "bridge",
                           "IPAM": {"Config": [{"Subnet": "172.20.0.0/16"}]}}]))
    elif args[0] == "inspect":
        print(json.dumps([containers[args[1]]]))
    elif args[:5] == ["exec", "bb", "bb", "thread", "list"]:
        print(json.dumps(state["threads"].get(args[-1], [])))
    elif args[:6] == ["exec", "bb", "bb", "box", "machines", "--json"]:
        rows = [] if WORKER not in containers else [{
            "id": "fixture", "name": "dev-box", "kind": "linux", "provider": "Docker",
            "state": "ready", "enrol": {"hostId": "host-fixture", "state": "enrolled"},
            "sizeNow": {"cores": 2, "memoryGiB": 3}}]
        print(json.dumps(rows))
    elif args[:6] == ["exec", "bb", "bb", "machine", "list", "--json"]:
        print(json.dumps([{"id": "host-fixture", "name": "dev-box",
                           "machineProviderId": "bb-box", "status": "connected"}]))
    elif args[:6] == ["exec", "bb", "bb", "box", "stop", "fixture"]:
        assert containers["bb"]["State"]["Running"]
        if WORKER in containers:
            containers[WORKER]["State"].update(Running=False, Status="exited")
    elif args[:6] == ["exec", "bb", "bb", "box", "start", "fixture"]:
        assert containers["bb"]["State"]["Running"]
        if WORKER in containers:
            containers[WORKER]["State"].update(Running=True, Status="running")
    elif args[:5] == ["exec", "bb", "bb", "access", "require-sign-in"]:
        print('{"requireSignIn":true}')
    elif args[:3] == ["exec", "bb", "cat"]:
        print(containers["bb"]["seccomp"])
    elif args == ["exec", "bb", "sha256sum", "/etc/bb-box/recover.sh"]:
        print(hashlib.sha256(containers["bb"]["recovery"].encode()).hexdigest())
    elif args == ["exec", "bb-security", "cat", "/policy"]:
        print(containers["bb-security"]["policy"])
    elif args[:3] == ["exec", "bb-security", "/entrypoint.sh"]:
        assert containers["bb-security"]["State"]["Running"]
    elif args[:3] == ["exec", "bb", "curl"]:
        assert containers["bb"]["State"]["Running"]
    elif args[:5] == ["exec", "-u", "box", WORKER, "curl"]:
        assert containers[WORKER]["State"]["Running"]
    else:
        raise AssertionError(args)
    state_file.write_text(json.dumps(state))


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.host = self.work / "host"
        self.host.mkdir(mode=0o700)
        (self.host / "data").mkdir()
        (self.work / "docker.sock").touch()
        (self.work / ".deploy.env").write_text(
            f"DEPLOY_HOST=offline-fixture\nDEPLOY_ROOT={self.host}\n"
        )
        scripts = self.work / "scripts"
        scripts.mkdir()
        for name in ("deploy.py", "archive.py", "host.py"):
            shutil.copyfile(REPO / "scripts" / name, scripts / name)
        for name in ("git", "ssh", "docker"):
            stub = self.work / name
            stub.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} "
                            f"{shlex.quote(str(Path(__file__).resolve()))} {name} \"$@\"\n")
            stub.chmod(0o700)
        self.env = {"PATH": str(self.work), "DEPLOY_FIXTURE": str(self.work)}
        self.docker = self.work / "docker.json"
        self.set_state({"containers": {}, "tags": {}, "actions": [], "network": None,
                        "threads": {}, "fail_up": None})

    def state(self):
        return json.loads(self.docker.read_text())

    def set_state(self, state):
        self.docker.write_text(json.dumps(state))

    def revision(self, sha, *, change_loader=False, unsafe=False):
        (self.work / "revision").write_text(sha)
        with tarfile.open(self.work / "release.tar", "w", format=tarfile.PAX_FORMAT) as release:
            for name in ("docker-compose.yaml", "entrypoint.sh", "security/seccomp.json", "security/recover.sh",
                         "security/loader/policy", "security/loader/entrypoint.sh"):
                content = (REPO / name).read_bytes()
                if name == "entrypoint.sh" or change_loader and name == "security/loader/entrypoint.sh":
                    content += f"\n# fixture {sha}\n".encode()
                item = tarfile.TarInfo(name)
                item.size = len(content)
                release.addfile(item, io.BytesIO(content))
            if unsafe:
                member = tarfile.TarInfo("data/fixture")
                release.addfile(member, io.BytesIO())

    def run_action(self, action, error=None, *extra):
        result = subprocess.run([sys.executable, "scripts/deploy.py", action, *extra], cwd=self.work,
                                env=self.env, capture_output=True, text=True, timeout=30)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stderr)
        return result.stdout

    def pointer(self, name):
        return (self.host / name).readlink().as_posix().split("/")[-1]

    def add_worker(self):
        state = self.state()
        image = "sha256:" + "d" * 64
        state["tags"]["fixture/worker:1"] = image
        state["containers"][WORKER] = {
            "Id": WORKER, "Image": image,
            "Config": {"Labels": {"bbbox.box": "fixture", "bbbox.install": "install-fixture",
                                  "bbbox.name": "dev-box", "bbbox.kind": "linux",
                                  "bbbox.backend": "docker"}},
            "Name": "/bbbox-fixture", "State": {"Status": "running", "Running": True},
            "AppArmorProfile": "bb-box-nested-v1",
            "HostConfig": {"Privileged": False, "NetworkMode": "bb_default"},
            "NetworkSettings": {"Networks": {"bb_default": {}}},
            "Mounts": [{"Destination": "/home/box", "Type": "volume",
                        "Name": "bbbox-fixture-home", "RW": True}],
        }
        self.set_state(state)

    def test_plan_deploy_repeat_and_rollback_preserve_state(self):
        self.revision(FIRST)
        self.assertIn("Apply: bb-security bb", self.run_action("plan"))
        self.assertFalse((self.host / "releases").exists())
        self.assertEqual(self.state()["actions"], [])
        self.run_action("deploy")
        self.add_worker()
        # Establish the saved release with the provisioned worker identity.
        self.run_action("deploy")
        before = self.state()
        (self.host / "data/bootstrap").write_text("existing state")
        self.assertIn("Apply: no service changes", self.run_action("deploy"))
        self.assertEqual(before, self.state())

        self.revision(SECOND)
        self.run_action("deploy")
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertEqual(self.pointer("previous"), FIRST)
        after = self.state()
        self.assertEqual([cmd[-1] for cmd in after["actions"][len(before["actions"]):]
                          if cmd[0] in ("build", "up")], ["setup", "bb"])
        self.assertNotEqual(after["containers"]["bb"]["Image"], before["containers"]["bb"]["Image"])
        status = self.run_action("status")
        self.assertIn(f"current {SECOND} previous {FIRST}", status)
        self.assertIn("worker: present", status)
        self.assertIn("Health checks passed", status)
        self.run_action("rollback")
        self.assertEqual(self.pointer("current"), FIRST)
        self.assertEqual(self.pointer("previous"), SECOND)
        result = self.state()
        for name in ("bb-setup", "bb-security", WORKER):
            self.assertEqual(result["containers"][name], before["containers"][name])
        self.assertEqual(result["containers"]["bb"]["Image"], before["containers"]["bb"]["Image"])
        self.assertEqual(result["network"], before["network"])
        self.assertEqual((self.host / "data/bootstrap").read_text(), "existing state")

    def test_failed_apply_keeps_successful_pointers_and_allows_retry(self):
        for sha in (FIRST, SECOND):
            self.revision(sha)
            self.run_action("deploy")
        self.revision(THIRD, change_loader=True)
        state = self.state()
        state["fail_up"] = "bb"
        self.set_state(state)
        self.run_action("deploy", error="failed (1)")
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertEqual(self.pointer("previous"), FIRST)
        self.assertFalse((self.host / "releases" / f"{THIRD}.json").exists())
        result = self.state()
        self.assertNotEqual(result["containers"]["bb-security"]["Id"],
                            state["containers"]["bb-security"]["Id"])
        self.assertEqual(result["containers"]["bb"], state["containers"]["bb"])
        status = self.run_action("status", error="bb-security image differs")
        self.assertNotIn("Health checks passed", status)
        result["fail_up"] = None
        self.set_state(result)
        self.run_action("recover")
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertEqual(self.pointer("previous"), FIRST)
        self.assertEqual(self.state()["containers"]["bb-security"]["Image"],
                         state["containers"]["bb-security"]["Image"])
        self.run_action("status")
        self.run_action("deploy")
        self.assertEqual(self.pointer("current"), THIRD)
        self.assertEqual(self.pointer("previous"), SECOND)

    def test_rollback_repairs_stale_mount_even_when_image_matches(self):
        self.revision(FIRST)
        self.run_action("deploy")
        # A second commit with identical service inputs reuses the first image.
        (self.work / "revision").write_text(SECOND)
        self.run_action("deploy")
        state = self.state()
        state["containers"]["bb"]["recovery"] = state["bad_mount"] = "stale mount"
        self.set_state(state)
        self.run_action("status", error="Recovery script differs")
        self.assertIn("Apply: bb", self.run_action("plan"))
        self.run_action("rollback", error="Recovery script differs after apply")
        self.assertEqual(self.pointer("current"), SECOND)
        state = self.state()
        del state["bad_mount"]
        self.set_state(state)
        self.run_action("rollback")
        self.assertEqual(self.pointer("current"), FIRST)
        self.assertEqual(self.state()["containers"]["bb"]["recovery"],
                         (REPO / "security/recover.sh").read_text())

    def test_rollback_corrects_limits_even_when_image_matches(self):
        for sha in (FIRST, SECOND):
            self.revision(sha)
            self.run_action("deploy")
        state = self.state()
        state["containers"]["bb-security"]["HostConfig"]["PidsLimit"] = 32
        state["applied_pids"] = 32
        self.set_state(state)
        self.run_action("status", error="Service drift: bb-security")
        self.run_action("rollback", error="bb-security pids_limit differs after apply")
        self.assertEqual(self.pointer("current"), SECOND)
        state = self.state()
        del state["applied_pids"]
        self.set_state(state)
        self.assertIn("Apply: bb-security bb", self.run_action("rollback"))
        loader = self.state()["containers"]["bb-security"]
        self.assertEqual(loader["HostConfig"]["PidsLimit"], 16)
        self.assertEqual(loader["Image"], state["containers"]["bb-security"]["Image"])

    def test_stopped_replacement_is_restored_before_cli_checks(self):
        for rev in FIRST, SECOND:
            self.revision(rev)
            self.run_action("deploy")
        for action, expected in (("recover", SECOND), ("rollback", FIRST)):
            state = self.state()
            state["containers"]["bb"]["State"].update(Running=False, Status="created")
            self.set_state(state)
            self.run_action("deploy", error="bb stopped")
            self.run_action(action)
            self.assertEqual(self.pointer("current"), expected)
            self.run_action("status")

    def test_loader_extra_mount_and_capability(self):
        self.revision(FIRST)
        self.run_action("deploy")
        baseline = self.state()
        for field in ("cap_add", "mount destinations"):
            state = self.state()
            loader = state["containers"]["bb-security"]
            if field == "cap_add":
                loader["HostConfig"]["CapAdd"].append("CAP_SYS_ADMIN")
            else:
                loader["Mounts"].append(dict(Destination="/host", Type="bind", Source="/", RW=True))
            self.set_state(state)
            self.run_action("status", error="Service drift: bb-security")
            plan = self.run_action("plan")
            self.assertIn("Apply: bb-security", plan)
            self.assertIn("bb-security drift: " + field, plan)
            self.assertEqual(self.state(), state)
            self.set_state(baseline)

    def test_controller_drift_repaired_including_missing_worker_id(self):
        self.revision(FIRST)
        self.run_action("deploy")
        self.add_worker()
        self.run_action("deploy")
        for field in ("PortBindings", "CapDrop", "SecurityOpt", "BB_BOX_ID"):
            with self.subTest(field=field):
                state = self.state()
                item = state["containers"]["bb"]
                if field == "BB_BOX_ID":
                    item["Config"]["Env"].remove("BB_BOX_ID=fixture")
                elif field == "PortBindings":
                    item["HostConfig"][field]["38886/tcp"][0]["HostIp"] = "0.0.0.0"
                else:
                    item["HostConfig"][field] = []
                self.set_state(state)
                self.run_action("status", error="Service drift: bb")
                self.assertIn("Apply: bb", self.run_action("plan"))
                self.assertEqual(state, self.state())
                self.run_action("deploy")
                self.assertNotEqual(item["Id"], self.state()["containers"]["bb"]["Id"])
        self.run_action("status")

    def test_resume_successful_setup_only_for_same_release(self):
        self.revision(FIRST)
        self.set_state(dict(self.state(), fail_up="bb"))
        self.run_action("deploy", error="failed (1)")
        setup = self.state()["containers"]["bb-setup"]
        self.set_state(dict(self.state(), fail_up=None))
        self.revision(SECOND)
        self.run_action("deploy", error="Setup does not match")
        self.revision(FIRST)
        self.assertIn("Resume after successful setup", self.run_action("plan"))
        self.run_action("deploy")
        self.assertEqual(self.state()["containers"]["bb-setup"], setup)
        self.assertFalse((self.host / "releases/setup.json").exists())
        self.run_action("status")

    def test_interrupted_publication_uses_recorded_predecessor(self):
        for sha in (FIRST, SECOND):
            self.revision(sha)
            self.run_action("deploy")
        self.revision(THIRD)
        path = self.work / "scripts/host.py"
        driver = path.read_text()
        path.write_text(driver.replace("link.replace(root / name)",
                                       "link.replace(root / name)\n            raise SystemExit('interrupted')"))
        self.run_action("deploy", error="interrupted")
        path.write_text(driver)
        self.assertEqual(self.pointer("current"), THIRD)
        self.assertEqual(self.pointer("previous"), FIRST)
        status = self.run_action("status", error="reconcile the previous link")
        self.assertIn(f"previous {SECOND}", status)
        self.assertIn("Release drift", self.run_action("plan"))
        self.assertEqual(self.pointer("previous"), FIRST)
        self.run_action("recover")
        self.assertEqual(self.pointer("previous"), SECOND)
        self.run_action("status")
        self.run_action("rollback")
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertEqual(self.pointer("previous"), THIRD)

    def test_deploy_backup_gate_noop_manual_and_failure_abort(self):
        self.revision(FIRST)
        self.run_action("plan")
        self.assertFalse((self.host / "backups").exists())
        self.run_action("deploy")
        backups = sorted((self.host / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        backup = backups[0]
        self.assertRegex(backup.name, r"^\d{8}T\d{6}Z-pre-deploy-aaaaaaa$")
        self.assertEqual(stat_mode(backup), 0o700)
        manifest = json.loads((backup / "manifest.json").read_text())
        self.assertIs(manifest["automatic"], True)
        self.assertIs(manifest["includeImages"], False)
        self.assertFalse((backup / "images.tar.gz").exists())
        for name in ("manifest.json", "SHA256SUMS", "RESTORE.md"):
            self.assertTrue((backup / name).is_file())
            self.assertEqual(stat_mode(backup / name), 0o600)
        self.run_action("status")
        self.assertEqual(sorted((self.host / "backups").iterdir()), backups)
        self.run_action("deploy")
        self.assertEqual(sorted((self.host / "backups").iterdir()), backups)
        self.add_worker()
        self.run_action("deploy")
        backups = sorted((self.host / "backups").iterdir())
        self.assertEqual(len(backups), 2)
        self.run_action("deploy")
        self.assertEqual(sorted((self.host / "backups").iterdir()), backups)
        self.run_action("backup", None, "My Reason")
        names = sorted(path.name for path in (self.host / "backups").iterdir())
        self.assertEqual(len(names), 3)
        self.assertRegex(names[-1], r"^\d{8}T\d{6}Z-my-reason$")
        self.run_action("restore", "restore requires one exact backup ID", "../escape")

        self.revision(SECOND, change_loader=True)
        baseline = self.state()
        state = self.state()
        state["fail_backup"] = True
        self.set_state(state)
        self.run_action("deploy", "Backup volume helper failed")
        after = self.state()
        self.assertEqual(after["containers"], baseline["containers"])
        self.assertEqual(self.pointer("current"), FIRST)
        self.assertFalse((self.host / "releases" / SECOND).exists())
        self.assertNotIn(".staging-", " ".join(
            path.name for path in (self.host / "backups").iterdir()))

    def test_old_release_box_module_without_actions_out_is_supported(self):
        from scripts import host
        calls = []

        def converge(src, tag, image_id, worker, box_id, machine_id, *, apply,
                     reserve=None, status=False, migrating=False, recovering=False,
                     expected_seccomp=None):
            calls.append((src, apply, status))
            return worker, box_id, machine_id

        actions = []
        result = host.boxes_preview(
            types.SimpleNamespace(converge=converge), Path("release"),
            "tag", None, "worker", "box", "machine", apply=False, reserve=4608,
            status=True, expected_seccomp=None, actions_out=actions)
        self.assertEqual(result, ("worker", "box", "machine"))
        self.assertEqual(calls, [(Path("release"), False, True)])
        self.assertEqual(actions, [])

    def test_refuses_active_second_page_and_private_archive(self):
        self.revision(FIRST)
        self.run_action("deploy")
        state = self.state()
        state["threads"] = {"0": [{"status": "idle"}] * 200,
                            "200": [{"status": "idle", "queuedWork": "queued"}]}
        self.set_state(state)
        self.revision(SECOND)
        self.run_action("deploy", error="Active or queued threads")
        self.revision(SECOND, unsafe=True)
        self.run_action("deploy", error="State or private configuration in archive")
        self.assertEqual(self.state(), state)
        self.assertEqual(self.pointer("current"), FIRST)
        self.assertFalse((self.host / "releases" / SECOND).exists())


if __name__ == "__main__":
    fake_command(sys.argv[1], sys.argv[2:])
