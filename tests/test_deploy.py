"""Offline deployment lifecycle through the client and the streamed host script."""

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
from unittest.mock import patch

# The fake tools below also run this file directly in a minimal environment.
if __name__ != "__main__":
    from scripts import box, host
    from test_box import BOX_ID, IMAGE, INSTALL, MACHINE, NEW, OLD, OLD_IMAGE, VOLUME, Fixture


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
        python, *remote = shlex.split(args[-1])
        assert python == "python3" and remote[:2] == ["-I", "-c"]
        os.execv(sys.executable, [sys.executable, *remote])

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
            if state.get("fail_build") == service:
                state_file.write_text(json.dumps(state))
                sys.exit(1)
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
        state["actions"].append(["stop", args[-1]])
        container = containers.get(args[-1])
        if container:
            container["State"]["Running"] = False
            container["State"]["Status"] = "exited"
    elif args[0] == "start":
        state["actions"].append(["start", args[-1]])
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
        (self.work / "worker").mkdir()
        shutil.copyfile(REPO / "worker/codex_guard.py", self.work / "worker/codex_guard.py")
        for name in ("deploy.py", "archive.py", "box.py", "host.py", "ssh.py"):
            shutil.copyfile(REPO / "scripts" / name, scripts / name)
        driver = scripts / "host.py"
        driver.write_text(driver.read_text().replace("/var/run/docker.sock", str(self.work / "docker.sock"), 1))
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

    def test_compose_builds_before_backup_and_failed_build_has_no_backup_or_stop(self):
        self.revision(FIRST)
        self.run_action("deploy")
        baseline = self.state()
        self.revision(SECOND, change_loader=True)
        self.run_action("deploy")
        actions = self.state()["actions"][len(baseline["actions"]):]
        tag_index = next(i for i, action in enumerate(actions) if action[:2] == ["image", "tag"])
        build_index = next(i for i, action in enumerate(actions)
                           if action == ["build", "bb-security"])
        stop_index = next(i for i, action in enumerate(actions) if action[0] == "stop")
        self.assertLess(tag_index, build_index)
        self.assertLess(build_index, stop_index)

        baseline = self.state()
        backups_before = sorted(path.name for path in (self.host / "backups").iterdir())
        self.revision(THIRD, change_loader=True)
        state = self.state()
        state["fail_build"] = "bb-security"
        self.set_state(state)
        self.run_action("deploy", error="failed (1)")
        after = self.state()
        self.assertEqual(after["containers"], baseline["containers"])
        self.assertEqual(sorted(path.name for path in (self.host / "backups").iterdir()),
                         backups_before)
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertFalse((self.host / "releases" / THIRD).exists())
        failed_actions = after["actions"][len(baseline["actions"]):]
        self.assertIn(["build", "bb-security"], failed_actions)
        self.assertFalse(any(action[0] in ("stop", "start", "up") for action in failed_actions))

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

    def test_retired_worker_action_is_rejected_at_client_and_host_boundaries(self):
        self.run_action("migrate-worker", error="invalid choice")
        with self.assertRaisesRegex(SystemExit, "^Invalid action or revision$"):
            host.main("migrate-worker", str(self.host), FIRST)
        self.assertEqual(self.state()["actions"], [])
        self.assertFalse((self.host / "releases").exists())


class UpstreamDeploymentTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(scratch).resolve()
        self.releases = self.root / "releases"
        self.releases.mkdir()
        (self.root / "data").mkdir()
        self.baseline = self.releases / FIRST
        self.copy_release(self.baseline)
        desired = json.loads((REPO / "config/box.json").read_text())
        self.box = Fixture(desired)
        self.policy = host.browser_profile(REPO)
        self.box.options = self.box.replacement_options = [f"seccomp={json.dumps(self.policy)}"]
        self.model = {
            "bb": {"image": "fixture/bb:1", "environment": {"BB_BOX_ID": BOX_ID}},
            "setup": {"image": "fixture/bb:1"},
            "bb-security": {"image": "fixture/loader:1"},
            "policy": {"image": "fixture/policy:1"},
            "engine": {"image": "fixture/engine:1", "environment": {"EXTRA_BLOCKED_CIDRS": ""}},
        }
        self.live = {service: {"Id": service, "Image": "sha256:" + str(i) * 64, "State": {"Running": True}}
                     for i, service in enumerate(("bb-security", "bb", "policy", "engine"), 1)}
        (self.root / "config").mkdir()
        self.bb_env = self.root / "config/bb.env"
        self.bb_env.touch(mode=0o600)
        (self.root / "config/engine.env").write_text("EXTRA_BLOCKED_CIDRS=\n")
        for path in ("engine/server/ca.pem", "engine/server/server.pem",
                     "engine/server/server-key.pem", "engine/issuer/ca.key"):
            key_file = self.root / path
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.touch(mode=0o600)
        (self.root / "config/engine.env").chmod(0o600)
        socket = self.root / "socket"
        socket.touch()
        self.other_worker = None
        self.tags = {self.model[s]["image"]: item["Image"] for s, item in self.live.items()}
        self.events = []
        self.controller = types.SimpleNamespace(converge=lambda *a, **kw: False)
        self.output = self.enterContext(patch("sys.stdout", new=io.StringIO()))
        self.save_release(FIRST)
        (self.root / "current").symlink_to("releases/" + FIRST)
        self.enterContext(patch.dict(os.environ))
        self.enterContext(patch.object(box.subprocess, "run", new=self.run_box))
        self.enterContext(patch.object(box.time, "sleep"))
        self.enterContext(patch.multiple(
            host, SOCKET=str(socket), docker=self.docker,
            command=self.command, inventory=lambda *a, **kw: self.live,
            bridge=lambda: "network", engine_volume=lambda *a: None,
            check_state=lambda *a: None, check_codex=self.check_codex,
            release_module=lambda *a: self.controller, _wait_box_cli=lambda: None,
            recovery_matches=lambda _: True, check_auth=lambda: None, verify=lambda *a: None,
            firewall_policy=lambda *a: "firewall", check_engine_policies=lambda *a: None,
            inputs=lambda *a, **kw: {s: "input" for s in self.live},
            worker_inputs=lambda src: "d" * 64 if (src / "baseline-fixture").exists() else "e" * 64,
            unpack=self.copy_release, limit_mismatch=lambda *a: False,
            runtime_mismatch=lambda *a: None, idle=lambda: self.events.append(("idle",)),
            _create_backup=lambda *a, **kw: self.events.append(("backup",)) or "verified"))

    def copy_release(self, destination):
        for name in ("scripts", "config", "security"):
            shutil.copytree(REPO / name, destination / name, ignore=shutil.ignore_patterns("__pycache__"))

    def save_release(self, revision, *, pin=None):
        src = self.releases / revision
        if revision == FIRST:
            (src / "baseline-fixture").touch()
        key = ("d" if revision == FIRST else "e") * 64
        tag = "bb-deploy/worker:" + key
        image = OLD_IMAGE if revision == FIRST else IMAGE
        self.tags[tag] = image
        record = self.releases / (revision + ".json")
        record.write_text(json.dumps(dict(
            archive=host.digest(host.files(src)), network="network", box=BOX_ID, firewall="firewall",
            previous=None if revision == FIRST else FIRST, inputs={s: "input" for s in self.live},
            images={s: item["Image"] for s, item in self.live.items()},
            bbBoxSource={"origin": box.REPO, "commit": pin or box.PIN},
            worker=dict(inputs=key, image=image, tag=tag, machine=MACHINE))))
        record.chmod(0o600)

    def run_box(self, args, **kwargs):
        if args[:4] == ("docker", "exec", "bb", "bb"):
            self.assertTrue(self.live["bb"]["State"]["Running"])
        count = len(self.box.actions)
        result = self.box.run(args, **kwargs)
        self.events.extend(("box", action) for action in self.box.actions[count:])
        if not kwargs.get("encoding"):
            result.stdout = result.stdout.encode()
            result.stderr = result.stderr.encode()
        return result

    def check_codex(self, *args, **kwargs):
        self.assertTrue(self.live["bb"]["State"]["Running"])

    def docker(self, *args, **kwargs):
        if args[:2] == ("compose", "version"):
            return ""
        if args[:2] == ("network", "ls"):
            return host.NETWORK
        if args[:3] == ("ps", "-aq", "--no-trunc"):
            workers = {BOX_ID: self.box.container}
            if self.other_worker:
                workers["other-box"] = self.other_worker
            selector = args[-1].split("=", 2)
            ids = [workers[selector[2]]] if len(selector) == 3 else workers.values()
            return "\n".join(ids)
        if args == ("inspect", self.box.container):
            return json.dumps(self.box.dispatch(("docker", *args), None))
        if args[0] == "compose":
            if "config" in args:
                group = ("policy", "engine") if args[2] == "bb-engine" else ("bb-security", "bb", "setup")
                return json.dumps({"services": {s: self.model[s] for s in group},
                                   "volumes": {"data": {"name": "bb-engine_data"}}})
            self.assertIn("up", args)
            name = args[-1]
            self.events.append(("up", name))
            self.live[name] = {"Id": name + "-restored", "Image": self.tags[self.model[name]["image"]],
                               "State": {"Running": True}}
            return ""
        if args[:2] == ("image", "inspect"):
            return self.tags[args[-1]]
        if args[:2] == ("image", "tag"):
            self.events.append(args)
            self.tags[args[-1]] = args[-2]
            return ""
        if args[-1] == "/etc/bb-box/browser-seccomp.json":
            return json.dumps(self.policy)
        raise AssertionError(args)

    def command(self, *args, **kwargs):
        if args == (sys.executable, "-I", "generate.py"):
            return ""
        self.assertEqual(args[:2], ("bash", "worker/build.sh"))
        self.events.append(("build",))
        self.box.tag = args[-1]
        self.tags[self.box.tag] = IMAGE

    def deploy(self, action):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            host.deploy(self.root, action, SECOND, Path(tmp))

    def test_compatible_worker_update_preserves_home_installation_and_enrollment(self):
        self.deploy("plan")
        self.assertIn("compare the BB Box worker image after the build", self.output.getvalue())
        self.assertEqual(self.box.container, OLD)
        self.assertEqual(self.box.actions, [])
        self.assertEqual(self.events, [])
        self.assertFalse((self.releases / SECOND).exists())
        self.deploy("deploy")
        self.assertEqual(self.box.actions, ["config", "rebuild"])
        self.assertLess(self.events.index(("backup",)), self.events.index(("box", "rebuild")))
        self.assertIn(("idle",), self.events[self.events.index(("backup",)):])
        worker = box._inspect_worker(NEW, BOX_ID)
        self.assertEqual((worker.install, worker.home, worker.image, worker.rebuilt_from),
                         (INSTALL, VOLUME, IMAGE, OLD))
        self.assertEqual(self.box.machine, MACHINE)
        self.assertEqual(self.box.pin, box.SOURCE)
        self.assertEqual((self.root / "current").readlink().name, SECOND)
        self.assertEqual((self.root / "previous").readlink().name, FIRST)
        published = host._release_metadata(self.releases, SECOND)
        self.assertEqual(published["bbBoxSource"], {"origin": box.REPO, "commit": box.PIN})
        self.events.clear()
        self.deploy("deploy")
        self.assertEqual(set(self.events), {("idle",)})
        self.assertEqual(self.box.actions, ["config", "rebuild"])

    def test_unverified_candidate_cannot_publish_its_source(self):
        self.box.fail_rebuild = True
        with self.assertRaisesRegex(RuntimeError, "Rebuild BB Box machine failed"):
            self.deploy("deploy")
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertIsNone(host.pointer(self.root, "previous"))
        self.assertFalse((self.releases / (SECOND + ".json")).exists())

    def test_recover_refuses_an_incompatible_source(self):
        self.assert_refuses_incompatible_source("recover", FIRST)

    def make_current_unmanaged(self):
        record = self.releases / (FIRST + ".json")
        metadata = json.loads(record.read_text())
        del metadata["worker"]
        del metadata["bbBoxSource"]
        record.write_text(json.dumps(metadata))

    def test_explicit_adoption_preserves_unfinished_home_copy(self):
        self.make_current_unmanaged()
        receipt = self.root / "migrations" / BOX_ID / "receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_bytes(b"private bytes which the deployer must not parse")
        self.deploy("plan")
        self.assertEqual(self.box.actions, [])
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        for action in ("plan", "deploy"):
            with self.subTest(action=action), self.assertRaisesRegex(SystemExit, "manual review"):
                self.deploy(action)
        self.assertEqual(receipt.read_bytes(), b"private bytes which the deployer must not parse")
        self.assertEqual(self.box.container, OLD)
        self.assertEqual(self.events, [])
        receipt.unlink()
        self.deploy("deploy")
        self.assertEqual(self.box.machine, MACHINE)
        self.assertEqual(self.box.actions, ["config", "rebuild"])

    def test_adoption_requires_unambiguous_selection_and_an_eligible_home(self):
        self.make_current_unmanaged()
        self.other_worker = "3" * 64
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        self.assert_deploy_refused_without_writes("deploy", SystemExit, "Expected exactly one BB Box")
        self.bb_env.write_text(f"BB_MANAGE_WORKER=1\nBB_BOX_ID={BOX_ID}\n")
        with patch.object(self.box, "extra_mounts", [{"Destination": "/home/box/private"}]):
            self.assert_deploy_refused_without_writes("deploy", RuntimeError, "own writable BB Box volume")
        self.deploy("deploy")
        self.assertEqual(self.other_worker, "3" * 64)
        self.assertEqual(self.box.actions, ["config", "rebuild"])
        self.assertEqual(host.pointer(self.root, "current"), SECOND)
        self.assertEqual(host.pointer(self.root, "previous"), FIRST)
        self.assertEqual((self.box.container, self.box.machine), (NEW, MACHINE))

    def test_managed_worker_cannot_be_abandoned_or_rolled_back_before_adoption(self):
        self.make_current_unmanaged()
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        self.deploy("deploy")
        self.bb_env.write_text("BB_MANAGE_WORKER=0\n")
        self.assert_deploy_refused_without_writes("deploy", SystemExit, "Refusing to abandon")
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        self.assert_deploy_refused_without_writes("rollback", SystemExit, "adoption boundary")

    def assert_deploy_refused_without_writes(self, action, exception, message):
        releases = host.files(self.releases)
        pointers = [host.pointer(self.root, name) for name in ("current", "previous")]
        before = json.loads(json.dumps(self.live))
        tags = self.tags.copy()
        events = self.events[:]
        actions = self.box.actions[:]
        with self.assertRaisesRegex(exception, message):
            self.deploy(action)
        self.assertEqual(self.box.actions, actions)
        self.assertEqual(self.events, events)
        self.assertEqual(self.live, before)
        self.assertEqual(self.tags, tags)
        self.assertEqual(host.files(self.releases), releases)
        self.assertEqual([host.pointer(self.root, name) for name in ("current", "previous")], pointers)

    def test_managed_recovery_starts_same_worker_without_migration(self):
        self.deploy("deploy")
        self.events.clear()
        self.box.actions.clear()
        self.box.running = self.box.connected = False
        self.deploy("recover")
        self.assertEqual(self.box.actions, ["start"])
        self.assertEqual((self.box.container, self.box.image, self.box.machine),
                         (NEW, IMAGE, MACHINE))
        self.assertTrue(self.box.running)

    def test_rollback_refuses_an_incompatible_source(self):
        self.publish_second(drift=True)
        self.box.image = IMAGE
        self.assert_refuses_incompatible_source("rollback", SECOND)

    def publish_second(self, *, drift=False):
        self.copy_release(self.releases / SECOND)
        if drift:
            for service in self.live:
                self.live[service]["Image"] = "sha256:" + "7" * 64
        self.save_release(SECOND)
        current = self.root / "current"
        current.unlink()
        current.symlink_to("releases/" + SECOND)
        (self.root / "previous").symlink_to("releases/" + FIRST)

    def use_baseline_worker_image(self):
        self.box.tag = host._release_metadata(self.releases, FIRST)["worker"]["tag"]
        self.box.tag_image = self.box.rebuild_image = OLD_IMAGE
        self.box.config["backends"][0]["fields"]["linux-image"] = self.box.tag

    def assert_refuses_unsafe_worker(self, action):
        for changes, message in (
            ({"extra_mounts": [{"Type": "bind", "Destination": "/home/box/private"}]},
             "own writable BB Box volume"),
            ({"install": "foreign", "volume_install": "foreign"}, "live BB Box installation"),
            ({"machine": "foreign-machine"}, "BB Box machine ID changed"),
        ):
            with self.subTest(action=action, changes=changes), patch.multiple(self.box, **changes):
                self.assert_deploy_refused_without_writes(action, RuntimeError, message)

    def test_compatible_recovery_checks_worker_before_start(self):
        self.use_baseline_worker_image()
        self.box.running = self.box.connected = False
        self.assert_refuses_unsafe_worker("recover")
        self.deploy("recover")
        self.assertEqual(self.box.actions, ["start"])
        self.assertEqual((self.box.container, self.box.image, self.box.machine),
                         (OLD, OLD_IMAGE, MACHINE))
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertIsNone(host.pointer(self.root, "previous"))

    def test_recovery_checks_the_pin_recorded_by_the_selected_release(self):
        pin = "9" * 40
        self.save_release(FIRST, pin=pin)
        self.use_baseline_worker_image()
        self.box.pin = f"git:{box.REPO}@{pin}"
        self.box.resolved = f"{box.REPO}@{pin} ({pin[:12]})"
        self.box.running = self.box.connected = False
        self.deploy("recover")
        self.assertEqual(self.box.actions, ["start"])
        self.assertEqual(host._release_metadata(self.releases, FIRST)["bbBoxSource"],
                         {"origin": box.REPO, "commit": pin})

    def test_managed_operations_refuse_an_undeclared_release(self):
        path = self.releases / (FIRST + ".json")
        saved = json.loads(path.read_text())
        del saved["bbBoxSource"]
        path.write_text(json.dumps(saved))
        for action in ("plan", "deploy"):
            with self.subTest(action=action):
                self.assert_deploy_refused_without_writes(action, SystemExit, "recorded upstream BB Box pin")
        self.box.running = self.box.connected = False
        self.live["bb"]["State"]["Running"] = False
        self.assert_deploy_refused_without_writes("recover", SystemExit, "recorded upstream BB Box pin")

    def test_cold_recovery_refuses_tmpfs_home_before_starting_controller(self):
        self.use_baseline_worker_image()
        self.live["bb"]["State"]["Running"] = False
        self.box.running = self.box.connected = False
        self.box.volume_options = {"type": "tmpfs"}
        self.assert_deploy_refused_without_writes("recover", RuntimeError, "uses tmpfs")

    def test_cold_recovery_requires_owned_home_before_starting_controller(self):
        self.use_baseline_worker_image()
        self.live["bb"]["State"]["Running"] = False
        self.box.running = self.box.connected = False
        with patch.object(self.box, "volume_install", "foreign"):
            self.assert_deploy_refused_without_writes("recover", SystemExit, "home volume labels")
        self.deploy("recover")
        self.assertEqual(self.box.actions, ["start"])
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def test_compatible_rollback_checks_worker_before_rebuild(self):
        self.publish_second()
        self.use_baseline_worker_image()
        self.box.image = IMAGE
        self.assert_refuses_unsafe_worker("rollback")
        self.deploy("rollback")
        self.assertEqual(self.box.actions, ["rebuild"])
        self.assertEqual((self.box.container, self.box.image, self.box.machine, self.box.rebuilt_from),
                         (NEW, OLD_IMAGE, MACHINE, OLD))
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertEqual(host.pointer(self.root, "previous"), SECOND)

    def test_recovery_rechecks_the_home_after_preview(self):
        self.use_baseline_worker_image()
        self.box.running = self.box.connected = False

        def changed_mount(*args, **kwargs):
            if kwargs.get("apply"):
                self.box.extra_mounts.append({"Type": "bind", "Destination": "/home/box/private"})
            return False

        with patch.object(self.controller, "converge", side_effect=changed_mount):
            with self.assertRaisesRegex(RuntimeError, "own writable BB Box volume"):
                self.deploy("recover")
        self.assertEqual(self.box.actions, [])
        self.assertEqual(set(self.events), {("idle",)})
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertIsNone(host.pointer(self.root, "previous"))

    def test_rollback_verifies_replacement_before_publication(self):
        self.publish_second()
        self.use_baseline_worker_image()
        self.box.image = IMAGE
        self.box.replacement_mounts = [{"Type": "volume", "Target": "/home/box",
                                       "Source": VOLUME,
                                       "VolumeOptions": {"Subpath": "alternate-home"}}]
        before = host.files(self.releases)
        with self.assertRaisesRegex(RuntimeError, "home uses a subdirectory"):
            self.deploy("rollback")
        self.assertEqual(self.box.actions, ["rebuild"])
        self.assertEqual(host.files(self.releases), before)
        self.assertEqual(host.pointer(self.root, "current"), SECOND)
        self.assertEqual(host.pointer(self.root, "previous"), FIRST)

    def test_restore_reconciliation_checks_the_live_installation(self):
        self.use_baseline_worker_image()
        (self.baseline / "docker-compose.yaml").touch()
        self.save_release(FIRST)
        self.box.running = self.box.connected = False
        manifest = {"releases": {"current": FIRST}, "engine": {"present": False},
                    "worker": {"present": True, "box": BOX_ID, "container": OLD,
                               "image": OLD_IMAGE, "machine": MACHINE},
                    "images": [{"id": OLD_IMAGE, "tags": [self.box.tag]}]}
        with patch.object(host, "_wait_controller_health"):
            with patch.multiple(self.box, install="foreign", volume_install="foreign"):
                with self.assertRaisesRegex(RuntimeError, "live BB Box installation"):
                    host._restore_release_containers(self.root, manifest, {"container": OLD})
                self.assertEqual(self.box.actions, [])
            result = host._restore_release_containers(self.root, manifest, {"container": OLD})
        self.assertEqual(self.box.actions, ["start"])
        self.assertEqual(result["container"], OLD)
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertIsNone(host.pointer(self.root, "previous"))

    def assert_refuses_incompatible_source(self, action, current):
        other_pin = "9" * 40
        self.box.pin = f"git:{box.REPO}@{other_pin}"
        self.box.resolved = f"{box.REPO}@{other_pin} ({other_pin[:12]})"
        for offline in (False, True):
            with self.subTest(offline=offline):
                self.box.running = not offline
                for item in self.live.values():
                    item["State"]["Running"] = not offline
                before = json.loads(json.dumps(self.live))
                tags = self.tags.copy()
                self.events.clear()
                self.box.reads.clear()
                with self.assertRaisesRegex(RuntimeError, "differs from the pin"):
                    self.deploy(action)
                if offline:
                    for service in ("bb-security", "bb"):
                        self.assertIn(("up", service), self.events)
                        self.assertIn(f"Recreated {service} for offline controller recovery",
                                      self.output.getvalue())
                        self.assertTrue(self.live[service]["State"]["Running"])
                    self.assertEqual([event[1] for event in self.events if event[0] == "up"],
                                     ["bb-security", "bb"])
                    self.assertEqual(len([event for event in self.events if event[0] == "image"]), 4)
                else:
                    self.assertEqual(self.events, [])
                    self.assertEqual(self.live, before)
                for service in ("policy", "engine"):
                    self.assertEqual(self.live[service], before[service])
                    self.assertEqual(self.tags[self.model[service]["image"]], tags[self.model[service]["image"]])
                    self.assertFalse(any(tag.startswith("bb-deploy/" + service + ":")
                                         for tag in self.tags))
                self.assertEqual(self.box.actions, [])
                self.assertIn(("plugin", "source", "bb-box"), self.box.reads)
                self.assertNotIn(("box", "install-id"), self.box.reads)
                self.assertEqual(self.box.running, not offline)
                self.assertEqual(self.box.container, OLD)
                self.assertEqual(self.box.pin, f"git:{box.REPO}@{other_pin}")
                self.assertEqual((self.root / "current").readlink().name, current)
                self.assertEqual(host.pointer(self.root, "previous"), FIRST if current == SECOND else None)


class ManagedBuildOrderTests(unittest.TestCase):
    def deploy(self, *, fail_build, invalid=False):
        from scripts import host
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        (root / "data").mkdir()
        events = []
        revision = "f" * 40

        model = {
            "setup": {"image": "fixture/bb:1", "volumes": [], "build": {"context": str(root)}},
            "bb": {"image": "fixture/bb:1", "volumes": [],
                   "environment": {"BB_APP_URL": "http://bb.local", "BB_BOX_ID": ""}},
            "bb-security": {"image": "fixture/loader:1", "volumes": []},
        }

        def docker(*args, **kwargs):
            events.append(("docker", args))
            if args[:2] == ("image", "inspect"):
                return "sha256:" + "b" * 64
            if args[1:3] == ("-p", "bb") and "config" in args:
                return json.dumps({"services": model}) if "--format" in args else ""
            return ""

        def command(*args, **kwargs):
            events.append(("command", args))
            if args[:2] == ("bash", "worker/build.sh") and fail_build:
                raise RuntimeError("worker build failed")
            return ""

        def unpack(dest):
            shutil.copytree(REPO / "security/codex-policy", dest / "security/codex-policy")
            (dest / "config").mkdir()
            shutil.copyfile(REPO / "config/controller.json", dest / "config/controller.json")
            if invalid:
                (dest / host.CODEX_POLICY).write_text("deny_read = []")

        def backup(*args, **kwargs):
            events.append(("backup",))
            raise RuntimeError("backup reached")

        with patch.dict(os.environ), patch.multiple(
                host, environment=lambda _: {}, docker=docker, inventory=lambda *a, **kw: {},
                worker_id=lambda **kw: (None, ""), bridge=lambda: None,
                check_state=lambda *a: None, check_auth=lambda: None, idle=lambda: None,
                recovery_matches=lambda _: True, unpack=unpack, command=command,
                browser_profile=lambda _: {}, release_module=lambda *a: types.SimpleNamespace(),
                worker_options=lambda *a, **kw: (True, None), worker_inputs=lambda _: "e" * 64,
                inputs=lambda *a, **kw: {"bb-security": "input", "bb": "input"},
                _create_backup=backup, verify=lambda *a: None):
            with tempfile.TemporaryDirectory() as tmp, patch("sys.stdout", new=io.StringIO()):
                if invalid:
                    with self.assertRaisesRegex(SystemExit, "deny_read"):
                        host.deploy(root, "deploy", revision, Path(tmp))
                elif fail_build:
                    with self.assertRaisesRegex(RuntimeError, "worker build failed"):
                        host.deploy(root, "deploy", revision, Path(tmp))
                else:
                    with self.assertRaisesRegex(RuntimeError, "backup reached"):
                        host.deploy(root, "deploy", revision, Path(tmp))
        return events, root

    def test_controller_restart_waits_for_box_cli(self):
        from scripts import host
        with patch.object(host.time, "sleep"), patch.object(
                host, "docker", side_effect=[RuntimeError("not loaded"), "{}", "[]"]) as docker:
            host._wait_box_cli()
            self.assertEqual(docker.call_count, 3)
            docker.assert_called_with("exec", "bb", "bb", "box", "machines", "--json")
        with patch.object(host.time, "sleep"), patch.object(host, "docker", return_value="{}"):
            with self.assertRaisesRegex(RuntimeError, "Timed out"):
                host._wait_box_cli()

    def test_invalid_policy_blocks_before_build_or_backup(self):
        events, root = self.deploy(fail_build=False, invalid=True)
        self.assertEqual(events, [("docker", ("compose", "version"))])
        self.assertFalse((root / "releases").exists())

    def test_worker_and_compose_builds_precede_backup(self):
        events, root = self.deploy(fail_build=False)
        worker_build = next(i for i, event in enumerate(events)
                            if event[0] == "command" and event[1][:2] == ("bash", "worker/build.sh"))
        builds = [i for i, event in enumerate(events) if event[0] == "docker"
                  and event[1][:2] == ("compose", "-p") and "build" in event[1]]
        backup = next(i for i, event in enumerate(events) if event[0] == "backup")
        self.assertTrue(builds)
        self.assertLess(worker_build, min(builds))
        self.assertLess(max(builds), backup)
        self.assertFalse(any(event[0] == "docker" and event[1][0] in ("stop", "up")
                             for event in events))
        self.assertTrue((root / "releases" / ("worker-" + "e" * 64 + ".id")).is_file())

    def test_worker_build_failure_stops_before_backup_or_service_change(self):
        events, root = self.deploy(fail_build=True)
        self.assertIn(("command", ("bash", "worker/build.sh",
                                   "bb-deploy/worker:" + "e" * 64)), events)
        self.assertFalse(any(event[0] == "backup" for event in events))
        self.assertFalse(any(event[0] == "docker" and (
            event[1][0] in ("stop", "up") or "build" in event[1]) for event in events))
        self.assertFalse((root / "releases").exists())


if __name__ == "__main__":
    fake_command(sys.argv[1], sys.argv[2:])
