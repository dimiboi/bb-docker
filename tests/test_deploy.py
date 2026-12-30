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
    from scripts import box, box_pin, host
    from test_box import BOX_ID, IMAGE, INSTALL, MACHINE, NEW, OLD, OLD_IMAGE, VOLUME, Fixture


REPO = Path(__file__).resolve().parents[1]
TARGET = json.loads((REPO / "controller/package.json").read_text())["dependencies"]["bb-app"]
PIN = json.loads((REPO / "controller/bb-box.json").read_text())
BROWSER = {"id": "browser-automation", "source": "builtin:browser-automation", "enabled": True, "status": "running"}
DIST = "/opt/bb-box/dist"
TMPFS = "rw,nosuid,nodev,uid=1000,gid=1000,mode=0755"
FIRST, SECOND, THIRD = ("a" * 40, "b" * 40, "c" * 40)
WORKER = "1" * 64
SERVICES = {"bb-security": "bb-security", "setup": "bb-setup", "bb": "bb"}
TAGS = {"bb-security": "fixture/loader:1", "setup": "fixture/bb:1", "bb": "fixture/bb:1"}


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
                                   tmpfs=[DIST + ":" + TMPFS],
                                   security_opt=["no-new-privileges:true"],
                                   ports=[dict(target=38886, published="38886", host_ip="127.0.0.1")])
                print(json.dumps({"services": model}))
            else:
                assert options == ["-q"], args
            return
        service = options[-1]
        state["actions"].append(words)
        if action == "build":
            if state.get("queue_on_build"):
                state["threads"] = {"0": [{"status": "idle", "queuedWork": "waiting"}]}
            if state.get("change_on_build"):
                state["network"] = "other"
            if state.get("fail_build") == service:
                tags[TAGS[service]] = "sha256:" + "9" * 64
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
                           "Env": [f"{k}={v}" for k, v in environment.items()], "User": "node"},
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
            if service == "bb":
                containers["bb"]["HostConfig"]["Tmpfs"] = {DIST: TMPFS}
    elif args[:2] == ["image", "ls"]:
        if args[-1] in tags:
            print(args[-1], tags[args[-1]])
    elif args[:2] == ["image", "rm"]:
        assert args[2] == "--no-prune" and args[3].startswith("bb-deploy/")
        del tags[args[-1]]
        state["actions"].append(args)
    elif args[:2] == ["image", "inspect"]:
        if len(args) >= 3 and args[2] == "--format":
            print(args[-1] if args[-1].startswith("sha256:") else tags[args[-1]])
        else:
            image_id = args[2]
            if not image_id.startswith("sha256:"):
                image_id = tags[image_id]
            repo_tags = [tag for tag, value in tags.items() if value == image_id]
            print(json.dumps([{"Id": image_id, "RepoTags": repo_tags, "Size": 1024}]))
    elif args[:2] == ["volume", "inspect"]:
        name = args[2]
        if name != "bbbox-fixture-home" or WORKER not in containers:
            sys.stderr.write("Error: no such volume\n")
            sys.exit(1)
        labels = containers[WORKER]["Config"]["Labels"]
        print(json.dumps([{"Name": name, "Labels": {
            "bbbox.box": labels["bbbox.box"], "bbbox.install": labels["bbbox.install"],
            "bbbox.home": "true"}}]))
    elif args[:2] == ["image", "tag"]:
        _, _, image, tag = args
        assert image in tags.values() or any(c.get("Image") == image for c in containers.values())
        tags[tag] = image
        state["actions"].append(args)
    elif args[:2] == ["ps", "-a"]:
        print("\n".join(name for name in containers if name != WORKER))
    elif args[:2] == ["ps", "-aq"]:
        print((WORKER if WORKER in containers else "") if "--filter" in args else "\n".join(containers))
    elif args[:2] == ["network", "ls"]:
        print("bb_default" if state["network"] else "")
    elif args[:3] == ["network", "inspect", "bb_default"]:
        print(json.dumps([{"Id": state["network"], "Driver": "bridge",
                           "IPAM": {"Config": [{"Subnet": "172.20.0.0/16"}]}}]))
    elif args[0] == "inspect":
        print(json.dumps([containers[args[1]]]))
    elif args == ["exec", "bb", "bb", "--version"]:
        print(state.get("version", TARGET))
    elif args == ["exec", "bb", "bb", "plugin", "list", "--json"]:
        print(json.dumps({"plugins": state["plugins"]}))
    elif args == ["exec", "bb", "bb", "plugin", "install", BROWSER["source"], "--yes"]:
        assert not any(row["id"] == BROWSER["id"] for row in state["plugins"])
        state["plugins"].append(BROWSER)
        state["actions"].append(args)
    elif args == ["exec", "bb", "bb", "plugin", "enable", BROWSER["id"]]:
        browser, = (row for row in state["plugins"] if row["id"] == BROWSER["id"])
        browser.update(BROWSER)
        state["actions"].append(args)
    elif args[:5] == ["exec", "bb", "bb", "thread", "list"]:
        print(json.dumps(state["threads"].get(args[args.index("--offset") + 1], [])))
    elif args[:4] == ["exec", "-i", "-u", "node"]:
        print("null")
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
    elif args == ["exec", "bb", "cat", "/etc/bb-box/source.json"]:
        print(json.dumps(PIN))
    elif args[:6] == ["exec", "-u", "node", "bb", "sh", "-ec"]:
        pass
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
        for name in ("deploy.py", "continuity.py", "sample.py", "lifecycle.py", "box.py", "box_pin.py", "controller.py",
                     "host.py", "ssh.py"):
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
                        "threads": {}, "fail_up": None, "plugins": [BROWSER]})

    def state(self):
        return json.loads(self.docker.read_text())

    def set_state(self, state):
        self.docker.write_text(json.dumps(state))

    def revision(self, sha, *, change_loader=False, unsafe=False):
        (self.work / "revision").write_text(sha)
        with tarfile.open(self.work / "release.tar", "w", format=tarfile.PAX_FORMAT) as release:
            for name in ("controller/package.json", "controller/bb-box.json", "docker-compose.yaml", "entrypoint.sh", "security/seccomp.json", "security/recover.sh",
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

    def test_controller_only_installs_and_repairs_browser_automation(self):
        self.revision(FIRST)
        optional = {"id": "personal-plugin", "source": "path:/personal", "enabled": False, "status": "disabled"}
        state = self.state()
        state["plugins"] = [optional]
        self.set_state(state)
        self.run_action("deploy")
        self.assertEqual(self.state()["plugins"], [optional, BROWSER])
        for browser in (None, dict(BROWSER, enabled=False, status="disabled")):
            with self.subTest(browser=browser):
                state = self.state()
                state["plugins"] = [optional] + ([browser] if browser else [])
                self.set_state(state)
                self.run_action("status", error="Browser Automation drift")
                preview = self.run_action("plan")
                self.assertIn("enable browser-automation" if browser else "install browser-automation", preview)
                self.assertEqual(self.state(), state)
                self.run_action("recover" if browser else "deploy")
                self.assertEqual(self.state()["plugins"], [optional, BROWSER])
                self.assertNotIn(WORKER, self.state()["containers"])
                healthy = self.state()
                self.assertIn("Health checks passed", self.run_action("status"))
                self.run_action("deploy")
                self.assertEqual(self.state(), healthy)

    def test_plan_deploy_repeat_and_recover_preserve_state(self):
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
        after = self.state()
        self.assertEqual([cmd[-1] for cmd in after["actions"][len(before["actions"]):]
                          if cmd[0] in ("build", "up")], ["setup", "bb"])
        self.assertNotEqual(after["containers"]["bb"]["Image"], before["containers"]["bb"]["Image"])
        status = self.run_action("status")
        self.assertIn(f"current {SECOND}", status)
        self.assertIn("worker: present", status)
        self.assertIn("Health checks passed", status)
        self.run_action("recover")
        self.assertEqual(self.pointer("current"), SECOND)
        result = self.state()
        for name in ("bb-setup", "bb-security", WORKER):
            self.assertEqual(result["containers"][name], before["containers"][name])
        self.assertEqual(result["containers"]["bb"]["Image"], after["containers"]["bb"]["Image"])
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
        self.assertEqual(self.state()["containers"]["bb-security"]["Image"],
                         state["containers"]["bb-security"]["Image"])
        self.run_action("status")
        self.run_action("deploy")
        self.assertEqual(self.pointer("current"), THIRD)

    def test_recover_repairs_stale_mount_even_when_image_matches(self):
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
        self.run_action("recover", error="Recovery script differs after apply")
        self.assertEqual(self.pointer("current"), SECOND)
        state = self.state()
        del state["bad_mount"]
        self.set_state(state)
        self.run_action("recover")
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertEqual(self.state()["containers"]["bb"]["recovery"],
                         (REPO / "security/recover.sh").read_text())

    def test_recover_corrects_limits_even_when_image_matches(self):
        for sha in (FIRST, SECOND):
            self.revision(sha)
            self.run_action("deploy")
        state = self.state()
        state["containers"]["bb-security"]["HostConfig"]["PidsLimit"] = 32
        state["applied_pids"] = 32
        self.set_state(state)
        self.run_action("status", error="Service drift: bb-security")
        self.run_action("recover", error="bb-security pids_limit differs after apply")
        self.assertEqual(self.pointer("current"), SECOND)
        state = self.state()
        del state["applied_pids"]
        self.set_state(state)
        self.assertIn("Apply: bb-security", self.run_action("recover"))
        loader = self.state()["containers"]["bb-security"]
        self.assertEqual(loader["HostConfig"]["PidsLimit"], 16)
        self.assertEqual(loader["Image"], state["containers"]["bb-security"]["Image"])

    def test_stopped_replacement_is_restored_before_cli_checks(self):
        for rev in FIRST, SECOND:
            self.revision(rev)
            self.run_action("deploy")
        for action, expected in (("recover", SECOND),):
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

    def test_only_current_from_null_predecessor_without_capture(self):
        backups = self.host / "backups"
        backups.mkdir()
        marker = backups / "legacy"
        marker.write_text("untouched")
        self.revision(FIRST)
        self.run_action("deploy")
        record = self.host / "releases" / f"{FIRST}.json"
        record.write_text(json.dumps(dict(json.loads(record.read_text()), previous=None)))
        before = self.state()
        (self.work / "revision").write_text(SECOND)
        self.run_action("deploy")
        self.assertEqual(self.state()["containers"], before["containers"])
        self.assertEqual(self.pointer("current"), SECOND)
        self.assertFalse((self.host / "previous").is_symlink())
        self.assertNotIn("previous", json.loads((record.parent / f"{SECOND}.json").read_text()))
        self.assertEqual(list(backups.iterdir()), [marker])
        self.assertEqual(marker.read_text(), "untouched")

    def test_refuses_new_queue_or_changed_network_after_build(self):
        self.revision(FIRST)
        self.run_action("deploy")
        before = self.state()
        self.revision(SECOND)
        for field, error in (("queue_on_build", "Active or queued"), ("change_on_build", "Network changed")):
            self.set_state({**before, field: True})
            self.run_action("deploy", error)
            self.assertEqual(self.state()["containers"], before["containers"])
            self.assertEqual(self.pointer("current"), FIRST)

    def test_moved_tag_on_build_failure_preserves_exact_current(self):
        self.revision(FIRST)
        self.run_action("deploy")
        before = self.state()
        self.revision(SECOND)
        self.set_state(dict(before, fail_build="setup"))
        self.run_action("deploy", "failed (1)")
        after = self.state()
        image = before["containers"]["bb"]["Image"]
        self.assertNotEqual(after["tags"][TAGS["bb"]], image)
        self.assertEqual(after["tags"]["bb-deploy/bb:" + image.split(":")[1]], image)
        self.assertEqual(before["containers"], after["containers"])
        self.assertEqual(self.pointer("current"), FIRST)

    def test_version_or_storage_change_stops_before_build(self):
        self.revision(FIRST)
        self.run_action("deploy")
        before = self.state()
        self.revision(SECOND)
        self.set_state(dict(before, version="0.51.0"))
        self.run_action("deploy", "Installed BB version differs")
        (self.host / "data").rename(self.host / "original-data")
        (self.host / "data").mkdir()
        self.run_action("deploy", "storage changed")
        self.assertEqual(self.state()["actions"], before["actions"])

    def test_retired_operations_rejected_before_mutation(self):
        for action in ("backup", "backup-images", "restore", "rollback"):
            self.run_action(action, "invalid choice")
            with self.assertRaisesRegex(SystemExit, "Invalid action"):
                host.main(action, str(self.host), FIRST)
        with self.assertRaisesRegex(SystemExit, "Invalid action"):
            host.main("deploy", str(self.host), FIRST, "--images")
        self.assertEqual(list(self.host.iterdir()), [self.host / "data"])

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
        self.running_version = TARGET
        self.running_pin = PIN
        self.worker_pins = {OLD_IMAGE: PIN, IMAGE: PIN}
        self.controller_build = "sha256:" + "8" * 64
        self.client_tls = "original fingerprint"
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
        self.browser = BROWSER.copy()
        self.enterContext(patch.object(host.required_controller, "_exec", side_effect=self.read_required_browser))
        self.output = self.enterContext(patch("sys.stdout", new=io.StringIO()))
        self.save_release(FIRST)
        (self.root / "current").symlink_to("releases/" + FIRST)
        self.enterContext(patch.dict(os.environ))
        self.enterContext(patch.object(box.subprocess, "run", new=self.run_box))
        self.enterContext(patch.object(box.time, "sleep"))
        self.enterContext(patch.object(host.continuity, "observe", return_value={}))
        self.real_check_codex = host.check_codex
        self.enterContext(patch.multiple(
            host, SOCKET=str(socket), docker=self.docker,
            command=self.command,
            bridge=lambda: "network", engine_identity=lambda: "volume", engine_volume=lambda *a: None,
            check_state=lambda *a: None, check_codex=self.check_codex,
            release_module=lambda *a: self.controller, _wait_box_cli=lambda: None,
            recovery_matches=lambda _: True, check_auth=lambda: None, verify=lambda *a: None,
            firewall_policy=lambda *a: "firewall", check_engine_policies=lambda *a: None,
            inputs=lambda *a, **kw: {s: "input" for s in self.live},
            worker_inputs=lambda src, **kw: "d" * 64 if (src / "baseline-fixture").exists() else "e" * 64,
            unpack=self.copy_release, limit_mismatch=lambda *a: False,
            runtime_mismatch=lambda *a: None, idle=lambda: self.events.append(("idle",))))

    def read_required_browser(self, label, *args):
        self.assertEqual(args, ("bb", "plugin", "list", "--json"))
        return json.dumps({"plugins": [self.browser] if self.browser else []}).encode()

    def copy_release(self, destination):
        for name in ("scripts", "config", "security", "controller"):
            shutil.copytree(REPO / name, destination / name, ignore=shutil.ignore_patterns("__pycache__"))

    def save_release(self, revision):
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
            bbBoxSource=box_pin.read(src / box_pin.PIN_FILE), bbBoxPath=box_pin.SOURCE,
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
        if args == ("exec", "bb", "bb", "--version"):
            return self.running_version
        if args == ("exec", "bb", "cat", box_pin.IMAGE_PIN):
            return json.dumps(self.running_pin)
        if args[:6] == ("exec", "-u", "node", "bb", "sh", "-ec"):
            return ""
        if args[:4] == ("exec", "-u", "box", self.box.container):
            self.assertTrue(self.box.running)
            if args[4] == "/usr/bin/docker":
                return "/home/box/.docker/contexts/tls/" + "a" * 64
            if args[4] == "sha256sum":
                return self.client_tls
            if args[4:6] == ("sh", "-c"):
                return "1.2.3"
        if args == ("ps", "-a", "--format", "{{.Names}}"):
            return "\n".join(host.NAMES[s] for s in self.live)
        if args[0] == "inspect" and args[1] in host.NAMES.values():
            service, = [s for s in self.live if host.NAMES[s] == args[1]]
            item = self.live[service]
            state = dict(Status="running" if item["State"]["Running"] else "exited")
            labels = {"com.docker.compose.project": "bb-engine" if service in host.ENGINE else "bb",
                      "com.docker.compose.service": service}
            return json.dumps([dict(item, State=state | item["State"],
                                    Config={"Labels": labels, "Image": item.get("tag", "")})])
        if args[:2] == ("image", "ls"):
            return args[-1] + " " + self.tags[args[-1]] if args[-1] in self.tags else ""
        if args == ("ps", "-aq", "--no-trunc"):
            return self.box.container or ""
        if args[:3] == ("ps", "-aq", "--no-trunc"):
            workers = {BOX_ID: self.box.container} if self.box.container else {}
            if self.other_worker:
                workers["other-box"] = self.other_worker
            selector = args[-1].split("=", 2)
            ids = [workers[selector[2]]] if len(selector) == 3 and selector[2] in workers else (
                [] if len(selector) == 3 else workers.values())
            return "\n".join(ids)
        if args == ("inspect", self.box.container):
            return json.dumps(self.box.dispatch(("docker", *args), None))
        if args[0] == "compose":
            if "config" in args:
                group = ("policy", "engine") if args[2] == "bb-engine" else ("bb-security", "bb", "setup")
                return json.dumps({"services": {s: self.model[s] for s in group},
                                   "volumes": {"data": {"name": "bb-engine_data"}}})
            if "build" in args:
                self.assertEqual(args[-1], "setup")
                self.events.append(("build", "setup"))
                self.tags[self.model["bb"]["image"]] = self.controller_build
                return ""
            self.assertIn("up", args)
            name = args[-1]
            if name == "bb":
                self.running_version = host.version(kwargs["cwd"])
                self.running_pin = box_pin.read(kwargs["cwd"] / box_pin.PIN_FILE)
                self.box.version = self.running_pin["version"]
            self.events.append(("up", name))
            if "--no-recreate" in args and name in self.live:
                self.live[name]["State"].update(Running=True, Status="running")
                return ""
            self.live[name] = {"Id": name + "-restored", "Image": self.tags[self.model[name]["image"]],
                               "State": {"Running": True}}
            return ""
        if args[:2] == ("image", "rm"):
            if args[-1].startswith(("bb-controller-local:", "bb-deploy/bb:")):
                self.assertEqual(host.pointer(self.root, "current"), SECOND)
            del self.tags[args[-1]]
            return ""
        if args[:2] == ("image", "inspect"):
            if args[2:4] == ("--format", "{{json .Config.Labels}}"):
                return json.dumps(box_pin.worker_labels(self.worker_pins[args[-1]]))
            if len(args) == 3:
                value = self.tags[args[-1]]
                return json.dumps([dict(Id=value, RepoTags=[k for k, v in self.tags.items() if v == value])])
            return args[-1] if args[-1].startswith("sha256:") else self.tags[args[-1]]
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
        self.box.tag_image = self.box.rebuild_image = IMAGE
        self.tags[self.box.tag] = IMAGE
        self.worker_pins[IMAGE] = box_pin.read(kwargs["cwd"] / box_pin.PIN_FILE)

    def deploy(self, action, revision=SECOND):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            if revision == FIRST:
                def unpack(destination):
                    shutil.copytree(self.baseline, destination, dirs_exist_ok=True)
                with patch.object(host, "unpack", unpack):
                    return host.deploy(self.root, action, revision, Path(tmp))
            host.deploy(self.root, action, revision, Path(tmp))

    def upgrade_fixture(self, source="0.52.0"):
        (self.baseline / "controller/package.json").write_text(json.dumps({"dependencies": {"bb-app": source}}))
        self.running_version = source
        self.save_release(FIRST)
        self.use_baseline_worker_image()
        self.live["bb"]["tag"] = "bb-controller-local:" + source
        self.tags[self.live["bb"]["tag"]] = self.live["bb"]["Image"]
        self.tags.pop("fixture/bb:1", None)
        for service in ("setup", "bb"):
            self.model[service]["image"] = f"bb-controller-local:{TARGET}"
        self.enterContext(patch.object(host, "worker_inputs", return_value="d" * 64))
        self.enterContext(patch.object(host, "inputs", side_effect=lambda src, model, **kw: {
            s: "target" if s == "bb" and host.version(src) == TARGET else "input" for s in self.live}))

    def box_upgrade_fixture(self, *, current_version="0.6.1", controller_only=False):
        previous = dict(PIN, version=current_version, commit="9" * 40, sha256="9" * 64)
        (self.baseline / box_pin.PIN_FILE).write_text(json.dumps(previous))
        self.running_pin = self.worker_pins[OLD_IMAGE] = previous
        self.box.version = self.box.stored_version = current_version
        tag = "bb-controller-local:" + TARGET
        image = self.live["bb"]["Image"]
        self.live["bb"]["tag"] = tag
        self.tags[tag] = self.tags.pop(self.model["bb"]["image"])
        self.model["bb"]["image"] = self.model["setup"]["image"] = tag
        if controller_only:
            (self.root / "config/engine.env").unlink()
            for service in host.ENGINE:
                del self.live[service]
            self.box.container = self.box.machine = None
            self.box.plugin = "missing"
            self.model["bb"]["environment"]["BB_BOX_ID"] = ""
        self.save_release(FIRST)
        if controller_only:
            path = self.releases / (FIRST + ".json")
            record = json.loads(path.read_text())
            del record["worker"]
            path.write_text(json.dumps(dict(record, box="")))
        else:
            self.use_baseline_worker_image()
        self.enterContext(patch.object(host, "worker_inputs", side_effect=lambda src, pin_override=None:
            ("d" if box_pin.read(pin_override or src / box_pin.PIN_FILE) == previous else "e") * 64))
        self.enterContext(patch.object(host, "inputs", side_effect=lambda src, model, pin_override=None, **kw: {
            s: "target" if s == "bb" and box_pin.read(pin_override or src / box_pin.PIN_FILE) != previous else "input"
            for s in self.live}))
        return image

    def test_box_upgrade_plans_against_current_then_verifies_and_publishes(self):
        image = self.box_upgrade_fixture()
        protected = "bb-deploy/bb:" + image.split(":")[1]
        self.deploy("status")
        self.deploy("plan")
        self.assertIn("BB Box upgrade 0.6.1", self.output.getvalue())
        self.assertEqual(self.box.actions, [])
        self.assertFalse(any(event[0] in ("build", "up") for event in self.events))
        old_state = dict(self.box.config["backends"][0]["fields"])
        self.box.config["backends"][0]["fields"]["user-setting"] = "keep"
        self.box.config["optional"] = {"user": True}

        def compare(*args, before=None, **kwargs):
            if before:
                self.assertEqual(before["sample"], "original")
                self.assertEqual(self.box.container, NEW)
                self.assertEqual(host.pointer(self.root, "current"), FIRST)
                self.assertEqual(self.tags[protected], image)
            return {"sample": "original"}

        with patch.object(host.continuity, "observe", side_effect=compare):
            self.deploy("deploy")
        self.assertLess(self.events.index(("image", "tag", image, protected)), self.events.index(("build", "setup")))
        up = self.events.index(("up", "bb"))
        save = self.events.index(("box", "config"))
        rebuild = self.events.index(("box", "rebuild"))
        self.assertTrue(up < save < rebuild)
        self.assertIn(("idle",), self.events[save:rebuild])
        current = host._release_metadata(self.releases, SECOND)
        self.assertEqual((current["bbBoxSource"], current["bbBoxPath"]), (PIN, box_pin.SOURCE))
        self.assertEqual(self.box.config["backends"][0]["fields"], old_state | {
            "linux-image": current["worker"]["tag"], "user-setting": "keep"})
        self.assertEqual(self.box.config["optional"], {"user": True})
        self.deploy("recover")
        self.deploy("deploy")
        self.assertEqual(self.box.actions, ["config", "rebuild"])
        self.assertEqual(host.pointer(self.root, "current"), SECOND)

    def test_box_upgrade_retries_before_replacement(self):
        self.exercise_box_upgrade_interruption("replace")

    def test_box_upgrade_retries_before_config_save(self):
        self.exercise_box_upgrade_interruption("before save")

    def test_box_upgrade_retries_after_config_save(self):
        self.exercise_box_upgrade_interruption("after save")

    def test_box_upgrade_retries_after_rebuild(self):
        self.exercise_box_upgrade_interruption("after rebuild")

    def test_box_upgrade_rechecks_prepared_worker_tag_before_replacement(self):
        self.box_upgrade_fixture()
        docker = self.docker

        def retag(*args, **kwargs):
            result = docker(*args, **kwargs)
            if "build" in args and args[-1] == "setup":
                self.tags[self.box.tag] = OLD_IMAGE
            return result

        with patch.object(host, "docker", side_effect=retag), \
                self.assertRaisesRegex(SystemExit, "worker image tags changed before apply"):
            self.deploy("deploy")
        self.assertNotIn(("up", "bb"), self.events)
        self.assertEqual(self.box.actions, [])
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def test_box_upgrade_checks_the_candidate_pin_before_worker_mutation(self):
        self.box_upgrade_fixture()
        docker = self.docker

        def conflicting_image(*args, **kwargs):
            result = docker(*args, **kwargs)
            if "up" in args and args[-1] == "bb":
                self.running_pin = dict(PIN, sha256="8" * 64)
            return result

        with patch.object(host, "docker", side_effect=conflicting_image), \
                self.assertRaisesRegex(SystemExit, "image BB Box source differs"):
            self.deploy("deploy")
        self.assertIn(("up", "bb"), self.events)
        self.assertEqual(self.box.actions, [])
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def exercise_box_upgrade_interruption(self, phase):
        fixture = self
        image = fixture.box_upgrade_fixture()
        real_docker = fixture.docker
        apply = box._apply_config
        rebuild = box._rebuild

        def docker(*args, **kwargs):
            if phase == "replace" and "up" in args and args[-1] == "bb":
                raise InterruptedError(phase)
            return real_docker(*args, **kwargs)

        def config(draft):
            if phase == "before save":
                raise InterruptedError(phase)
            result = apply(draft)
            if phase == "after save":
                raise InterruptedError(phase)
            return result

        def replace(*args):
            rebuild(*args)
            if phase == "after rebuild":
                raise InterruptedError(phase)

        with patch.object(host, "docker", side_effect=docker), patch.object(box, "_apply_config", config), \
                patch.object(box, "_rebuild", replace), patch.object(host.continuity, "observe", return_value={"sample": 42}), \
                self.assertRaisesRegex(InterruptedError, phase):
            fixture.deploy("deploy")
        record = host.lifecycle.read(fixture.root / ".pending.json")
        original = record["comparison"]
        self.assertEqual(original["replacement"]["worker"]["source"], OLD_IMAGE)
        self.assertEqual(original["replacement"]["sourceBox"]["version"], "0.6.1")
        self.assertEqual(original["sample"], 42)
        self.assertEqual(fixture.tags["bb-deploy/bb:" + image.split(":")[1]], image)
        fixture.assert_deploy_refused_without_writes("recover", SystemExit, "upgrade pending")
        fixture.assert_deploy_refused_without_writes("deploy", SystemExit, "same commit", revision=THIRD)
        if phase == "after save":
            fields = fixture.box.config["backends"][0]["fields"]
            for changes in ({"linux-image": "unverified:tag"}, {"reserve-memory-mib": 12}):
                with patch.dict(fields, changes):
                    fixture.assert_deploy_refused_without_writes("deploy", RuntimeError, "tag or managed configuration drift")
        with patch.object(host.continuity, "observe", return_value={}) as observe:
            fixture.deploy("deploy")
            self.assertEqual(observe.call_args.kwargs["before"], original)
            self.assertEqual(observe.call_count, 1)
        self.assertEqual(fixture.box.actions, ["config", "rebuild"])
        self.assertEqual(fixture.events.count(("build", "setup")), 1)
        self.assertEqual(fixture.events.count(("up", "bb")), 1)

    def test_box_upgrade_controller_only_leaves_plugin_unregistered(self):
        self.box_upgrade_fixture(controller_only=True)
        for action in ("plan", "deploy"):
            with patch.object(self.box, "plugin", "running"):
                self.assert_deploy_refused_without_writes(action, SystemExit, "without a BB Box registration or worker")
        for browser in (None, dict(BROWSER, enabled=False, status="disabled")):
            with self.subTest(browser=browser), patch.object(self, "browser", browser):
                for action in ("status", "plan", "deploy"):
                    self.assert_deploy_refused_without_writes(action, RuntimeError, "Browser Automation drift")
        self.deploy("deploy")
        record = host._release_metadata(self.releases, SECOND)
        self.assertEqual(record["bbBoxSource"], PIN)
        self.assertNotIn("worker", record)
        self.assertEqual(self.box.actions, [])
        self.events.clear()
        self.deploy("status")
        self.deploy("deploy")
        self.assertEqual(self.events, [])

    def test_box_upgrade_controller_only_verifies_browser_after_replacement(self):
        self.box_upgrade_fixture(controller_only=True)
        docker = self.docker

        def lose_browser(*args, **kwargs):
            result = docker(*args, **kwargs)
            if "up" in args and args[-1] == "bb":
                self.browser = None
            return result

        with patch.object(host, "docker", side_effect=lose_browser), \
                self.assertRaisesRegex(RuntimeError, "Browser Automation drift: install required"):
            self.deploy("deploy")
        self.assertIn(("up", "bb"), self.events)
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertEqual(self.box.actions, [])

    def test_box_upgrade_refuses_combined_unrelated_and_unsafe_pins_before_build(self):
        self.box_upgrade_fixture()
        original = self.copy_release

        def changed(dst, change):
            original(dst)
            change(dst)

        for change, diagnostic, kind in (
            (lambda dst: (dst / "controller/package.json").write_text('{"dependencies":{"bb-app":"0.53.0"}}'),
             "Separate BB and bundled BB Box", SystemExit),
            (lambda dst: (dst / box_pin.PIN_FILE).write_text(json.dumps(dict(PIN, commit="short"))),
             "Invalid reviewed BB Box source pin", RuntimeError),
            (lambda dst: (dst / box_pin.PIN_FILE).write_text(json.dumps(dict(PIN, version="0.6.1"))),
             "higher stable", SystemExit),
            (lambda dst: (dst / box_pin.PIN_FILE).write_text(json.dumps(dict(PIN, version="0.5.0"))),
             "higher stable", SystemExit),
        ):
            with patch.object(host, "unpack", side_effect=lambda dst: changed(dst, change)):
                for action in ("plan", "deploy"):
                    self.assert_deploy_refused_without_writes(action, kind, diagnostic)
        with patch.object(self.controller, "converge", return_value=True):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "controller settings drift")

    def test_managed_operations_refuse_unavailable_and_mismatched_live_versions(self):
        self.use_baseline_worker_image()
        self.box.stored_version = "0.6.1"
        self.deploy("status")
        for action in ("status", "plan", "deploy", "recover"):
            for changes, message in ((dict(version="0.6.1"), "Running BB Box version differs"),
                                     (dict(plugin="disabled"), "not running"),
                                     (dict(plugin="missing"), "registration is missing")):
                with self.subTest(action=action, changes=changes), patch.multiple(self.box, **changes):
                    self.assert_deploy_refused_without_writes(action, RuntimeError, message)

    def test_upgrade_rechecks_identity_and_queue_after_build(self):
        self.upgrade_fixture()
        original = self.docker
        def change(*args, **kwargs):
            result = original(*args, **kwargs)
            if "build" in args:
                self.running_version = TARGET
            return result
        with patch.object(host, "docker", change), self.assertRaisesRegex(SystemExit, "Expected running BB"):
            self.deploy("deploy")
        self.running_version = "0.52.0"
        with patch.object(host, "idle", side_effect=[None, SystemExit("queued")]), \
                self.assertRaisesRegex(SystemExit, "queued"):
            self.deploy("deploy")
        self.assertNotIn(("up", "bb"), self.events)
        self.assertFalse((self.root / ".attempt.json").exists())

        # Selected 8a1f8be helpers do not accept the candidate's preview argument.
        def selected(src, *, apply=False, status=False, machine_id=None):
            self.assertEqual(src, self.baseline)
            self.assertEqual(machine_id, MACHINE)
            return False
        with patch.object(self.controller, "converge", selected), patch.object(host, "provider_version", return_value="fixture"):
            self.deploy("status")
            self.deploy("recover")
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def test_upgrade_managed_controller_only_replaces_bb(self):
        self.upgrade_fixture()
        with patch.object(box, "converge", wraps=box.converge) as converge, \
                patch.object(self.controller, "converge", return_value=False) as settings:
            self.deploy("deploy")
        self.assertTrue(all(not call.kwargs["apply"] for call in converge.call_args_list))
        self.assertTrue(any(call.kwargs.get("apply") for call in settings.call_args_list))
        self.assertFalse(any("expected_version" in call.kwargs and call.kwargs.get("apply")
                             for call in settings.call_args_list))
        self.assertEqual([e for e in self.events if e[0] in ("build", "up")], [("build", "setup"), ("up", "bb")])
        self.assertEqual(self.box.actions, [])
        self.assertEqual(self.running_version, TARGET)
        self.assertEqual(host.pointer(self.root, "current"), SECOND)

    def test_upgrade_wrong_version_before_settings_or_publication(self):
        self.upgrade_fixture()
        original = self.docker
        def wrong(*args, **kwargs):
            result = original(*args, **kwargs)
            if "up" in args:
                self.running_version = "0.52.0"
            return result
        with patch.object(host, "docker", wrong), patch.object(self.controller, "converge", return_value=False) as helper, \
                self.assertRaisesRegex(SystemExit, f"Expected running BB {TARGET}"):
            self.deploy("deploy")
        self.assertFalse(any(call.kwargs.get("apply") for call in helper.call_args_list))
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertTrue((self.root / ".attempt.json").exists())

    def test_upgrade_without_managed_worker_verifies_version_at_publication(self):
        self.upgrade_fixture()
        self.make_current_unmanaged()
        def drift(*args, before=None, **kwargs):
            if before is not None:
                self.running_version = "0.52.0"
            return {}
        with patch.object(host.continuity, "observe", side_effect=drift), \
                self.assertRaisesRegex(SystemExit, "Expected running BB"):
            self.deploy("deploy")
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def test_upgrade_controller_only(self):
        self.upgrade_fixture()
        self.make_current_unmanaged()
        (self.root / "config/engine.env").unlink()
        record = self.releases / (FIRST + ".json")
        metadata = json.loads(record.read_text())
        metadata["box"] = ""
        for service in host.ENGINE:
            del metadata["images"][service], metadata["inputs"][service], self.live[service]
        record.write_text(json.dumps(metadata))
        self.model["bb"]["environment"]["BB_BOX_ID"] = ""
        self.enterContext(patch.object(host, "worker_id", return_value=(None, "")))
        self.deploy("deploy")
        self.assertEqual(self.running_version, TARGET)
        self.assertEqual(host.pointer(self.root, "current"), SECOND)

    def interrupt_upgrade(self, *, before_start=False):
        self.upgrade_fixture()
        if before_start:
            original = self.docker
            def stop(*args, **kwargs):
                if "up" in args:
                    raise InterruptedError()
                return original(*args, **kwargs)
            with patch.object(host, "docker", stop), self.assertRaises(InterruptedError):
                self.deploy("deploy")
        else:
            with patch.object(host.lifecycle.Journal, "publish", side_effect=InterruptedError), \
                    self.assertRaises(InterruptedError):
                self.deploy("deploy")
        return host.lifecycle.read(self.root / ".pending.json")

    def test_upgrade_armed_blocks_recovery_even_before_start(self):
        pending = self.interrupt_upgrade(before_start=True)
        replacement = pending["comparison"]["replacement"]
        self.assertEqual((replacement["source"], replacement["target"]), ("0.52.0", TARGET))
        self.assertLessEqual(pending["built"]["bb"].items(), replacement.items())
        self.deploy("plan")
        self.assertIn("BB upgrade pending", self.output.getvalue())
        for action in ("status", "recover"):
            self.output.seek(0)
            self.output.truncate()
            self.assert_deploy_refused_without_writes(action, SystemExit, "pending")
            self.assertIn("BB upgrade pending", self.output.getvalue())
        self.live["bb"]["State"]["Running"] = False
        self.assert_deploy_refused_without_writes("recover", SystemExit, "unsafe")
        self.assertEqual(host.lifecycle.read(self.root / ".pending.json"), pending)

    def test_upgrade_retires_controller_tags_only_after_publication(self):
        pending = self.interrupt_upgrade()
        protected = pending["built"]["protect-bb"]["tag"]
        for tag in ("bb-controller-local:0.52.0", protected):
            self.assertEqual(self.tags[tag], pending["cleanup"][tag])
        self.deploy("deploy")
        self.assertNotIn("bb-controller-local:0.52.0", self.tags)
        self.assertNotIn(protected, self.tags)
        self.assertEqual(self.tags[f"bb-controller-local:{TARGET}"], self.live["bb"]["Image"])

    def test_upgrade_does_not_claim_moved_version_tag(self):
        self.upgrade_fixture()
        tag = "bb-controller-local:0.52.0"
        self.tags[tag] = "other"
        self.deploy("deploy")
        self.assertEqual(self.tags[tag], "other")
        self.assertNotIn(tag, host.lifecycle.read(self.root / ".pending.json")["cleanup"])

    def test_upgrade_retry_reuses_prepared_image_before_start(self):
        pending = self.interrupt_upgrade(before_start=True)
        self.deploy("deploy")
        self.assertEqual(self.events.count(("build", "setup")), 1)
        self.assertEqual(self.events.count(("up", "bb")), 1)
        self.assertEqual(self.live["bb"]["Image"], pending["comparison"]["replacement"]["image"])
        self.assertEqual(host.pointer(self.root, "current"), SECOND)

    def test_upgrade_retry_keeps_original_upload_and_running_candidate(self):
        self.upgrade_fixture()
        sample = dict(path=["p", "attachment"], digest="initial")
        reads = []
        def observe(*args, before=None, **kwargs):
            reads.append(before)
            if before is None:
                return dict(worker=True, upload=sample)
            self.assertEqual(before["upload"], sample)
            self.assertEqual(host.pointer(self.root, "current"), FIRST)
            if len(reads) < 4:
                raise SystemExit("Missing upload")
            return {}
        with patch.object(host.continuity, "observe", side_effect=observe):
            for _ in range(2):
                with self.assertRaisesRegex(SystemExit, "Missing upload"):
                    self.deploy("deploy")
                self.assertEqual(host.pointer(self.root, "current"), FIRST)
                self.deploy("plan")
                self.assertIn("Apply: no service changes", self.output.getvalue())
            self.deploy("deploy")
        self.assertEqual(reads.count(None), 1)
        self.assertEqual(self.events.count(("build", "setup")), 1)
        self.assertEqual(self.events.count(("up", "bb")), 1)
        self.assertEqual(host.pointer(self.root, "current"), SECOND)

    def test_upgrade_legacy_engine_volume_checked_on_retry_and_publication(self):
        pending = self.interrupt_upgrade(before_start=True)
        self.assertNotIn("engineVolume", host._release_metadata(self.releases, FIRST))
        self.assertEqual(pending["comparison"]["replacement"]["engineVolume"], "volume")
        with patch.object(host, "engine_identity", return_value="changed"):
            for action in ("plan", "deploy"):
                self.assert_deploy_refused_without_writes(action, SystemExit, "engine volume changed")
        self.assertEqual(host.lifecycle.read(self.root / ".pending.json"), pending)
        with patch.object(host, "engine_identity", return_value="volume") as volume:
            def change(*args, **kwargs):
                volume.return_value = "changed"
                return {}
            with patch.object(host.continuity, "observe", side_effect=change), \
                    self.assertRaisesRegex(SystemExit, "Engine storage changed during apply"):
                self.deploy("deploy")
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def test_upgrade_retry_refuses_conflicts_without_mutation(self):
        pending = self.interrupt_upgrade()
        path = self.root / ".pending.json"
        with self.assertRaisesRegex(SystemExit, "same commit"):
            self.deploy("deploy", THIRD)
        with patch.dict(self.live["bb"]["State"], Running=False):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "stopped")
        with patch.dict(self.live["bb"], Image="other"):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "Unexpected running")
        with patch.object(self, "running_version", "0.52.0"):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "Installed BB version differs")
        with patch.dict(self.tags, {pending["built"]["bb"]["tag"]: "other"}):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "image evidence")
        self.assertEqual(host.lifecycle.read(path), pending)
        for key in ("built", "intent", "comparison"):
            host.lifecycle.write(path, {**pending, key: {}})
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "evidence")
        self.assertEqual(self.events.count(("build", "setup")), 1)
        self.assertEqual(self.events.count(("up", "bb")), 1)

    def test_upgrade_marker_blocks_previous_journal_reader(self):
        # The previous deployer hashes comparison but ignores its contents.
        def previous_binding(journal):
            data = journal.data
            return dict(attempt=data["attempt"], start=journal.start, storage=journal.start["storage"],
                        candidate=data["candidate"], comparison=host.lifecycle.digest(data["comparison"]))

        self.interrupt_upgrade()
        self.live["bb"]["State"]["Running"] = False
        with patch.object(host.lifecycle.Journal, "binding", previous_binding):
            self.assert_deploy_refused_without_writes("recover", SystemExit, "evidence inconsistent")
        self.assert_deploy_refused_without_writes("recover", SystemExit, "unsafe")

    def test_upgrade_offline_after_loss_of_both_records(self):
        self.interrupt_upgrade()
        self.live["bb"]["State"]["Running"] = False
        self.assert_deploy_refused_without_writes("recover", SystemExit, "unsafe")
        for name in (".pending.json", ".attempt.json"):
            (self.root / name).unlink()
        self.assert_deploy_refused_without_writes("recover", SystemExit, "unverified")
        self.live["bb"].update(Image=host._release_metadata(self.releases, FIRST)["images"]["bb"],
                               tag=f"bb-controller-local:{TARGET}")
        self.assert_deploy_refused_without_writes("recover", SystemExit, "unverified")

    def test_stopped_bound_same_version_replacement(self):
        self.use_baseline_worker_image()
        self.enterContext(patch.object(host, "worker_inputs", return_value="d" * 64))
        with patch.object(host, "recovery_matches", return_value=False), \
                self.assertRaisesRegex(SystemExit, "Recovery script differs"):
            self.deploy("deploy")
        self.live["bb"]["State"]["Running"] = False
        self.assertNotEqual(self.live["bb"]["Image"], host._release_metadata(self.releases, FIRST)["images"]["bb"])
        self.deploy("recover")
        self.assertEqual(self.live["bb"]["Image"], host._release_metadata(self.releases, FIRST)["images"]["bb"])

    def test_running_bound_same_pins_replacement_and_unknown_image(self):
        self.use_baseline_worker_image()
        self.enterContext(patch.object(host, "worker_inputs", return_value="d" * 64))
        with patch.object(host.lifecycle.Journal, "publish", side_effect=InterruptedError), \
                patch.object(host, "recovery_matches", return_value=False), \
                self.assertRaisesRegex(SystemExit, "Recovery script differs"):
            self.deploy("deploy")
        with patch.dict(self.live["bb"], Image="sha256:" + "f" * 64):
            self.assert_deploy_refused_without_writes("recover", SystemExit, "unverified")
        self.deploy("recover")
        self.assertEqual(self.live["bb"]["Image"], host._release_metadata(self.releases, FIRST)["images"]["bb"])
        self.assertFalse(self.box.actions)

    def test_same_version_retry_preserves_offline_recovery(self):
        self.use_baseline_worker_image()
        self.enterContext(patch.object(host, "worker_inputs", return_value="d" * 64))
        self.enterContext(patch.object(host, "inputs", return_value=dict(host.inputs(), bb="changed")))
        original = self.live["bb"]["Image"]
        with patch.object(host.lifecycle.Journal, "publish", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.deploy("deploy")
            prepared = self.live["bb"]["Image"]
            self.assertNotEqual(prepared, original)
            self.controller_build = "sha256:" + "9" * 64
            with self.assertRaises(InterruptedError):
                self.deploy("deploy")
        self.assertEqual(self.events.count(("build", "setup")), 1)
        self.assertEqual(self.live["bb"]["Image"], prepared)
        with patch.dict(self.tags, {self.model["bb"]["image"]: self.controller_build}):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "image evidence")
        self.live["bb"]["State"]["Running"] = False
        self.deploy("recover")
        self.assertEqual(self.live["bb"]["Image"], original)

    def test_upgrade_published_before_interrupted_finish(self):
        self.upgrade_fixture()
        with patch.object(host.lifecycle.Journal, "finish", side_effect=InterruptedError), \
                self.assertRaises(InterruptedError):
            self.deploy("deploy")
        self.assertEqual(host.pointer(self.root, "current"), SECOND)
        self.live["bb"]["State"]["Running"] = False
        self.deploy("recover")
        self.assertIn("Cleanup pending", self.output.getvalue())
        self.assertNotIn("BB upgrade pending", self.output.getvalue())
        self.assertEqual(self.live["bb"]["Image"], host._release_metadata(self.releases, SECOND)["images"]["bb"])
        self.assertEqual(self.running_version, TARGET)

    def test_upgrade_preview(self):
        self.upgrade_fixture()
        with patch.object(self.controller, "converge", return_value=False) as helper:
            self.deploy("plan")
        self.assertEqual(helper.call_args.kwargs, dict(expected_version="0.52.0", status=False, machine_id=MACHINE))
        self.assertIn(f"BB upgrade 0.52.0 -> {TARGET}", self.output.getvalue())
        self.assertIn("Apply: bb\n", self.output.getvalue())
        self.assertEqual(self.events, [("idle",)])
        self.assertFalse((self.root / ".pending.json").exists())

    def test_upgrade_refuses_version_image_and_mixed_changes(self):
        self.upgrade_fixture()
        for action in ("plan", "deploy"):
            with patch.object(self, "running_version", TARGET):
                self.assert_deploy_refused_without_writes(action, SystemExit, "Installed BB version differs")
            with patch.dict(self.live["bb"], Image="sha256:" + "7" * 64):
                self.assert_deploy_refused_without_writes(action, SystemExit, "image differs")
            with patch.dict(self.live["policy"], Image="sha256:" + "7" * 64):
                self.assert_deploy_refused_without_writes(action, SystemExit, "only controller")
            with patch.object(host, "worker_inputs", return_value="e" * 64):
                self.assert_deploy_refused_without_writes(action, SystemExit, "worker build")
            with patch.object(self.box, "cores", 1):
                self.assert_deploy_refused_without_writes(action, SystemExit, "BB Box changes")
        self.make_current_unmanaged()
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        for action in ("plan", "deploy"):
            self.assert_deploy_refused_without_writes(action, SystemExit, "first worker management")
        (self.root / "current").unlink()
        for action in ("plan", "deploy"):
            self.assert_deploy_refused_without_writes(action, SystemExit, "Installed BB version differs")

    def test_upgrade_matches_the_manifest_without_a_version_allowlist(self):
        self.upgrade_fixture("0.9.9")
        with patch.dict(os.environ, BB_CONTROLLER_VERSION="9.9.9"):
            self.deploy("deploy")
            self.assertEqual(os.environ["BB_CONTROLLER_VERSION"], TARGET)
        self.assertEqual(self.running_version, TARGET)
        self.assertEqual(host.pointer(self.root, "current"), SECOND)

    def test_upgrade_refuses_downgrade_and_invalid_versions(self):
        for source in ("999.0.0", "0.052.0", "0.52.0-beta", 52):
            self.upgrade_fixture(str(source))
            for action in ("plan", "deploy"):
                self.assert_deploy_refused_without_writes(action, SystemExit, "version")

    def test_compatible_worker_update_preserves_home_installation_and_enrollment(self):
        self.deploy("plan")
        self.assertIn("compare the BB Box worker image after the build", self.output.getvalue())
        self.assertEqual(self.box.container, OLD)
        self.assertEqual(self.box.actions, [])
        self.assertEqual(self.events, [])
        self.assertFalse((self.releases / SECOND).exists())
        self.deploy("deploy")
        self.assertEqual(self.box.actions, ["config", "rebuild"])
        start = self.events.index(("build",))
        self.assertIn(("idle",), self.events[start:self.events.index(("box", "rebuild"))])
        worker = box._inspect_worker(NEW, BOX_ID)
        self.assertEqual((worker.install, worker.home, worker.image, worker.rebuilt_from),
                         (INSTALL, VOLUME, IMAGE, OLD))
        self.assertEqual(self.box.machine, MACHINE)
        self.assertEqual(self.box.pin, box.SOURCE)
        self.assertEqual((self.root / "current").readlink().name, SECOND)
        published = host._release_metadata(self.releases, SECOND)
        self.assertEqual(published["bbBoxSource"], PIN)
        self.events.clear()
        self.deploy("deploy")
        self.assertEqual(set(self.events), {("idle",)})
        self.assertEqual(self.box.actions, ["config", "rebuild"])

    def test_retry_and_recovery_keep_a_missing_upload_until_verified(self):
        original = dict(worker=True, install=INSTALL, upload={"path": ["p", "fixture"], "digest": "original"})
        def sample(*args, before=None, **kwargs):
            if before is None:
                return original.copy()
            self.assertEqual(before, dict(original, endpoint="bb.local-38886"))
            raise SystemExit("Missing upload")

        with patch.object(host.continuity, "observe", side_effect=sample):
            for action in ("deploy", "deploy", "recover"):
                if action == "recover":
                    self.use_baseline_worker_image()
                with self.assertRaisesRegex(SystemExit, "Missing upload"):
                    self.deploy(action)
                self.assertEqual(host.pointer(self.root, "current"), FIRST)
                self.assertTrue((self.root / ".attempt.json").exists())
        self.deploy("recover")
        self.assertFalse((self.root / ".attempt.json").exists())
        self.assertEqual(self.events.count(("build",)), 1)

    def test_interrupted_worker_receipt_reuses_bound_build(self):
        write = host.lifecycle.write
        def interrupt(path, value):
            if path.suffix == ".id":
                raise InterruptedError()
            write(path, value)
        with patch.object(host.lifecycle, "write", interrupt), self.assertRaises(InterruptedError):
            self.deploy("deploy")
        self.deploy("deploy")
        self.assertEqual(self.events.count(("build",)), 1)
        self.assertEqual((self.releases / ("worker-" + "e" * 64 + ".id")).read_text(), IMAGE)

    def test_lost_pending_record_blocks_recovery_even_offline(self):
        self.box.fail_rebuild = True
        with self.assertRaises(RuntimeError):
            self.deploy("deploy")
        (self.root / ".pending.json").unlink()
        self.live["bb"]["State"]["Running"] = False
        self.assert_deploy_refused_without_writes("recover", SystemExit, "operator review")

    def test_lost_marker_cannot_discard_missing_upload(self):
        self.use_baseline_worker_image()
        journal = host.lifecycle.Journal(self.root, FIRST, host._release_metadata(self.releases, FIRST))
        journal.begin(SECOND, False)
        journal.arm(dict(worker=True, upload={"path": ["p", "file"], "digest": "original"}))
        journal.marker.unlink()
        with patch.object(host.continuity, "observe", return_value={"upload": None}) as observe:
            for action in ("recover", "deploy"):
                self.assert_deploy_refused_without_writes(action, SystemExit, "operator review")
                self.assertEqual(host.lifecycle.read(journal.path), journal.data)
            observe.assert_not_called()

    def test_unverified_candidate_cannot_publish_its_source(self):
        self.box.fail_rebuild = True
        with self.assertRaisesRegex(RuntimeError, "Rebuild BB Box machine failed"):
            self.deploy("deploy")
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertIsNone(host.pointer(self.root, "previous"))
        self.assertFalse((self.releases / (SECOND + ".json")).exists())

    def before_activation(self):
        self.use_baseline_worker_image()
        additions = {s: self.live.pop(s) for s in host.ENGINE}
        self.save_release(FIRST)
        saved = host._release_metadata(self.releases, FIRST)
        self.assertNotIn("engine", saved["images"])
        return saved, additions

    def test_current_recovery_before_activation(self):
        self.before_activation()
        with patch.object(host, "inputs", return_value={s: "input" for s in (*self.live, *host.ENGINE)}), \
                patch.object(host, "engine_identity", return_value=None), patch.object(host, "verify") as verify:
            self.deploy("recover")
            verify.assert_called_with(OLD, False)
            self.assertIn("opt-in not yet applied", self.output.getvalue())

    def pending_activation(self):
        saved, additions = self.before_activation()
        j = host.lifecycle.Journal(self.root, FIRST, saved)
        j.begin(FIRST, False)
        j.arm(dict(worker=True, install=INSTALL, upload="original"))
        self.live.update(additions)
        binding = host.activation_binding(self.root, "network", OLD, "firewall", host.inputs())
        j.data["activation"] = dict(binding=binding, volume="volume", archive=saved["archive"],
                                    images={s: additions[s]["Image"] for s in host.ENGINE},
                                    tags={s: self.model[s]["image"] for s in host.ENGINE},
                                    containers={s: additions[s]["Id"] for s in host.ENGINE})
        j.save()
        return saved, j

    def assert_activation_pending(self, saved, journal):
        self.assertEqual(host._release_metadata(self.releases, FIRST), saved)
        self.assertEqual(host.lifecycle.read(journal.path), journal.data)
        self.assertTrue(journal.marker.exists())
        self.assertFalse(any(event[0] in ("image", "up") for event in self.events))

    def test_pending_activation_recovers_stopped_worker_and_rechecks_tls(self):
        saved, journal = self.pending_activation()
        self.box.running = self.box.connected = False
        with patch.object(self, "client_tls", "changed"), self.assertRaisesRegex(SystemExit, "settings"):
            self.deploy("recover")
        self.assertEqual(self.box.actions, ["start"])
        self.assert_activation_pending(saved, journal)
        self.assertNotIn("Recovered current", self.output.getvalue())
        self.box.running = self.box.connected = False
        self.deploy("recover")
        self.assertEqual(self.box.actions, ["start", "start"])
        self.assertIn("Recovered current. Engine activation pending", self.output.getvalue())
        self.assert_activation_pending(saved, journal)

    def test_pending_activation_checks_host_before_starting_worker(self):
        saved, journal = self.pending_activation()
        self.box.running = self.box.connected = False
        (self.root / "engine/server/ca.pem").write_bytes(b"changed")
        self.assert_deploy_refused_without_writes("recover", SystemExit, "settings")
        self.assert_activation_pending(saved, journal)

    def test_markerless_activation_needs_matching_publication(self):
        saved, journal = self.pending_activation()
        journal.marker.unlink()
        for action in ("status", "plan", "deploy", "recover"):
            with self.assertRaisesRegex(SystemExit, "Missing attempt marker"):
                self.deploy(action, FIRST)
        self.assertEqual(host._release_metadata(self.releases, FIRST), saved)
        self.assertEqual(host.lifecycle.read(journal.path), journal.data)
        self.assertEqual(self.events, [])

    def test_published_activation_survives_interrupted_sample_removal(self):
        saved, journal = self.pending_activation()
        tree = self.releases / SECOND
        tree.mkdir()
        journal.own(SECOND, host.digest(host.files(tree)))
        save = host.lifecycle.Journal.save

        def interrupt_after_marker(pending):
            if not pending.marker.exists():
                raise InterruptedError
            save(pending)

        with patch.object(host.lifecycle.Journal, "save", interrupt_after_marker), \
                self.assertRaises(InterruptedError):
            self.deploy("deploy", FIRST)
        published = host._release_metadata(self.releases, FIRST)
        self.assertEqual(published["images"], saved["images"] | journal.data["activation"]["images"])
        self.assertEqual(published["attempt"], journal.data["attempt"])
        self.assertFalse(journal.marker.exists())
        leftover = journal.path.read_bytes()
        self.events.clear()
        with patch.object(host, "provider_version", return_value="fixture"):
            for action in ("status", "plan"):
                self.deploy(action, FIRST)
                self.assertEqual(journal.path.read_bytes(), leftover)
                self.assertTrue(tree.exists())
        for action in ("deploy", "recover"):
            self.deploy(action, FIRST)
            self.assertEqual(host.lifecycle.read(journal.path), {"cleanup": {}})
            self.assertFalse(tree.exists())
            self.assertEqual(host._release_metadata(self.releases, FIRST), published)
        self.assertEqual(set(self.events), {("idle",)})
        self.assertEqual(self.box.actions, [])

        self.live["bb"]["State"]["Running"] = False
        with patch.object(host.continuity, "observe", return_value={"offline": True}) as observe:
            self.deploy("recover")
        first = observe.call_args_list[0].kwargs
        self.assertTrue(first["offline"])
        self.assertIsNone(first["before"])
        self.assertTrue(self.live["bb"]["State"]["Running"])
        self.assertEqual(host._release_metadata(self.releases, FIRST), published)

    def test_resume_running_policy_before_id_was_saved(self):
        saved, journal = self.pending_activation()
        wanted = host.inputs()
        for service in host.ENGINE:
            del self.live[service]
        activation = journal.data["activation"]
        activation["containers"].clear()
        journal.save()
        save = host.lifecycle.Journal.save

        def interrupt_after_start(pending):
            if "policy" in pending.data["activation"]["containers"]:
                raise InterruptedError
            save(pending)

        with patch.object(host, "inputs", side_effect=lambda *a: wanted.copy()):
            with patch.object(host.lifecycle.Journal, "save", interrupt_after_start), \
                    self.assertRaises(InterruptedError):
                self.deploy("deploy", FIRST)
            policy = self.live["policy"]["Id"]
            journal = host.lifecycle.Journal(self.root, FIRST, saved)
            self.assertEqual(journal.data["activation"]["creating"], "policy")
            self.assertEqual(journal.data["activation"]["containers"], {})
            self.events.clear()
            self.deploy("recover")
            self.assert_activation_pending(saved, journal)
            self.deploy("deploy", FIRST)
            published = host._release_metadata(self.releases, FIRST)
            self.assertEqual(published["images"], saved["images"] | activation["images"])
            self.assertFalse(journal.marker.exists())
            self.deploy("deploy", FIRST)
            self.assertEqual(host._release_metadata(self.releases, FIRST), published)
            self.assertEqual(self.live["policy"]["Id"], policy)
            self.assertEqual([e for e in self.events if e[0] == "up"], [("up", "engine")])

    def resume_pending_engine(self, status):
        saved, journal = self.pending_activation()
        activation = journal.data["activation"]
        activation["creating"] = "engine"
        original = activation["containers"].pop("engine")
        journal.save()
        self.live["engine"]["State"].update(Running=False, Status=status)
        self.deploy("recover")
        self.assert_activation_pending(saved, journal)
        self.assertEqual(self.live["engine"]["State"]["Status"], status)
        self.deploy("plan", FIRST)
        self.assert_activation_pending(saved, journal)
        self.deploy("deploy", FIRST)
        self.assertFalse(journal.marker.exists())
        published = host._release_metadata(self.releases, FIRST)
        self.assertEqual(published["images"], saved["images"] | activation["images"])
        self.assertEqual(self.live["engine"]["Id"], original)
        self.assertTrue(self.live["engine"]["State"]["Running"])
        self.deploy("deploy", FIRST)
        self.assertEqual(host._release_metadata(self.releases, FIRST), published)
        self.assertEqual([e for e in self.events if e[0] == "up"], [("up", "engine")])

    def test_resume_created_engine(self):
        self.resume_pending_engine("created")

    def test_resume_exited_engine(self):
        self.resume_pending_engine("exited")

    def test_pending_activation_does_not_allow_stopped_controller_on_deploy(self):
        self.pending_activation()
        self.live["bb"]["State"]["Running"] = False
        with self.assertRaisesRegex(SystemExit, "bb stopped"):
            self.deploy("deploy", FIRST)
        self.assertEqual(self.events, [])

    def test_managed_engine_requires_configuration(self):
        (self.root / "config/engine.env").unlink()
        self.assert_deploy_refused_without_writes("recover", SystemExit, "needs config")

    def test_recover_refuses_an_incompatible_source(self):
        self.assert_refuses_incompatible_source("recover", FIRST)

    def make_current_unmanaged(self):
        record = self.releases / (FIRST + ".json")
        metadata = json.loads(record.read_text())
        del metadata["worker"]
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
        self.assert_deploy_refused_without_writes("deploy", SystemExit, "exact match")

    def matching_adoption(self):
        self.make_current_unmanaged()
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        key = "e" * 64
        tag = self.box.tag = "bb-deploy/worker:" + key
        self.box.config["backends"][0]["fields"]["linux-image"] = tag
        self.box.tag_image = self.tags[tag] = OLD_IMAGE
        host.lifecycle.write(self.releases / ("worker-" + key + ".id"), OLD_IMAGE.encode())

    def test_adoption_requires_exact_image_policy_size_config_and_settings(self):
        self.matching_adoption()
        for changes in (dict(image=IMAGE), dict(options=[]), dict(cores=1)):
            with patch.multiple(self.box, **changes):
                self.assert_deploy_refused_without_writes("deploy", SystemExit, "exact match")
        with patch.object(self.controller, "converge", return_value=True):
            self.assert_deploy_refused_without_writes("deploy", SystemExit, "exact match")
        for changes in (dict(resolved=None), dict(pin="unknown")):
            with patch.multiple(self.box, **changes):
                self.assert_deploy_refused_without_writes("deploy", RuntimeError, "bundled path")

    def test_interrupted_adoption_requires_original_enrollment(self):
        self.matching_adoption()
        with patch.object(host, "verify", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.deploy("deploy")
        pending = self.root / ".pending.json"
        original = pending.read_bytes()
        comparison = json.loads(original)["comparison"]
        self.assertEqual((comparison["box"], comparison["machine"]), (BOX_ID, MACHINE))
        with patch.object(self.box, "machine", "replacement-enrollment"):
            for action in ("deploy", "recover"):
                self.assert_deploy_refused_without_writes(action, RuntimeError, "machine ID changed")
                self.assertEqual(pending.read_bytes(), original)
        self.deploy("deploy")
        self.assertEqual(host._release_metadata(self.releases, SECOND)["worker"]["machine"], MACHINE)

    def test_adoption_rechecks_enrollment_before_publication(self):
        self.matching_adoption()
        def sample(*args, before=None, **kwargs):
            if before is not None:
                self.box.machine = "replacement-enrollment"
            return {}
        with patch.object(host.continuity, "observe", side_effect=sample), \
                self.assertRaisesRegex(RuntimeError, "machine ID changed"):
            self.deploy("deploy")
        self.assertEqual(host.pointer(self.root, "current"), FIRST)
        self.assertTrue((self.root / ".attempt.json").exists())

    def test_identity_changed_during_build(self):
        original = self.command
        def changed(*args, **kwargs):
            original(*args, **kwargs)
            if args[0] == "bash":
                self.box.machine = "foreign"
        with patch.object(host, "command", changed), self.assertRaisesRegex(RuntimeError, "machine ID changed"):
            self.deploy("deploy")
        self.assertEqual(self.box.actions, [])
        self.assertEqual(host.pointer(self.root, "current"), FIRST)

    def test_adoption_requires_unambiguous_selection_and_an_eligible_home(self):
        self.matching_adoption()
        self.other_worker = "3" * 64
        self.bb_env.write_text("BB_MANAGE_WORKER=1\n")
        self.assert_deploy_refused_without_writes("deploy", SystemExit, "Expected exactly one BB Box")
        self.bb_env.write_text(f"BB_MANAGE_WORKER=1\nBB_BOX_ID={BOX_ID}\n")
        with patch.object(self.box, "extra_mounts", [{"Destination": "/home/box/private"}]):
            self.assert_deploy_refused_without_writes("deploy", RuntimeError, "own writable BB Box volume")
        self.deploy("deploy")
        self.assertEqual(self.other_worker, "3" * 64)
        self.assertEqual(self.box.actions, [])
        self.assertEqual(host.pointer(self.root, "current"), SECOND)
        self.assertEqual((self.box.container, self.box.machine), (OLD, MACHINE))
        self.assertIn(("plugin", "source", "bb-box"), self.box.reads)
        self.bb_env.write_text(f"BB_MANAGE_WORKER=0\nBB_BOX_ID={BOX_ID}\n")
        self.assert_deploy_refused_without_writes("deploy", SystemExit, "Refusing to abandon")
        self.bb_env.write_text(f"BB_MANAGE_WORKER=1\nBB_BOX_ID={BOX_ID}\n")
        self.box.tag_image = IMAGE
        with patch.object(host, "worker_inputs", return_value="f" * 64):
            with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                host.deploy(self.root, "deploy", THIRD, Path(tmp))
        self.assertEqual(self.box.actions, ["config", "rebuild"])
        self.assertEqual(self.box.machine, MACHINE)

    def assert_deploy_refused_without_writes(self, action, exception, message, **kwargs):
        releases = host.files(self.releases)
        pointers = [host.pointer(self.root, name) for name in ("current", "previous")]
        before = json.loads(json.dumps(self.live))
        tags = self.tags.copy()
        events = self.events[:]
        actions = self.box.actions[:]
        with self.assertRaisesRegex(exception, message):
            self.deploy(action, **kwargs)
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

    def test_noop_recovery_refuses_codex_drift_before_cleanup(self):
        self.use_baseline_worker_image()
        inventory = dict(homes={"bb.local-38886": True}, locked=True, policy="drift")
        with patch.object(host, "check_codex", self.real_check_codex), \
                patch.object(host, "codex_inventory", return_value=inventory), \
                patch.object(host.lifecycle.Journal, "retire") as retire:
            with self.assertRaisesRegex(SystemExit, "Codex policy drift"):
                self.deploy("recover")
            retire.assert_not_called()
        self.assertEqual(self.box.actions, [])
        self.assertEqual(set(self.events), {("idle",)})

    def test_controller_recovery_waits_for_selected_box_name(self):
        self.use_baseline_worker_image()
        self.live["bb"]["State"]["Running"] = False
        with patch("test_box.NAME", "other-box"):
            self.deploy("recover")
        self.assertIn(("up", "bb"), self.events)
        self.assertEqual(self.box.actions, [])
        self.assertEqual(self.box.machine, MACHINE)

    def test_offline_unmanaged_recovery_defers_engine_tags_until_verified_idle(self):
        self.make_current_unmanaged()
        tags = [self.model[s]["image"] for s in host.ENGINE]
        for tag in tags:
            self.tags[tag] = "sha256:" + "9" * 64
        for check in ("verify", "idle"):
            with self.subTest(check=check):
                for service in ("bb", *host.ENGINE):
                    self.live[service]["State"]["Running"] = False
                with patch.object(host, check, side_effect=SystemExit("refused")), \
                        self.assertRaisesRegex(SystemExit, "refused"):
                    self.deploy("recover")
                self.assertTrue(self.live["bb"]["State"]["Running"])
                for tag in tags:
                    self.assertEqual(self.tags[tag], "sha256:" + "9" * 64)
                self.assertFalse(any(tag.startswith(("bb-deploy/policy:", "bb-deploy/engine:"))
                                     for tag in self.tags))
        self.live["bb"]["State"]["Running"] = False
        self.deploy("recover")
        for service in host.ENGINE:
            self.assertTrue(self.live[service]["State"]["Running"])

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
        pin = dict(PIN, version="0.6.1", commit="9" * 40, sha256="9" * 64)
        (self.baseline / box_pin.PIN_FILE).write_text(json.dumps(pin))
        self.save_release(FIRST)
        self.use_baseline_worker_image()
        self.box.version = pin["version"]
        self.running_pin = self.worker_pins[OLD_IMAGE] = pin
        self.box.running = self.box.connected = False
        self.deploy("recover")
        self.assertEqual(self.box.actions, ["start"])
        self.assertEqual(host._release_metadata(self.releases, FIRST)["bbBoxSource"], pin)

    def test_managed_operations_refuse_an_undeclared_release(self):
        path = self.releases / (FIRST + ".json")
        saved = json.loads(path.read_text())
        del saved["bbBoxSource"]
        path.write_text(json.dumps(saved))
        for action in ("plan", "deploy"):
            with self.subTest(action=action):
                self.assert_deploy_refused_without_writes(action, SystemExit, "lacks verified bundled BB Box")
        self.box.running = self.box.connected = False
        self.live["bb"]["State"]["Running"] = False
        self.assert_deploy_refused_without_writes("recover", SystemExit, "lacks verified bundled BB Box")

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

    def assert_refuses_incompatible_source(self, action, current):
        other_pin = "9" * 40
        self.box.pin = self.box.resolved = f"git:{box_pin.ORIGIN}@{other_pin}"
        for offline in (False, True):
            with self.subTest(offline=offline):
                self.box.running = not offline
                for item in self.live.values():
                    item["State"]["Running"] = not offline
                before = json.loads(json.dumps(self.live))
                tags = self.tags.copy()
                self.events.clear()
                self.box.reads.clear()
                with self.assertRaisesRegex(RuntimeError, "differs from the bundled path"):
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
                self.assertEqual(self.box.pin, f"git:{box_pin.ORIGIN}@{other_pin}")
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
            if "up" in args:
                raise RuntimeError("setup reached")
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
            (dest / "controller").mkdir()
            shutil.copyfile(REPO / box_pin.PIN_FILE, dest / box_pin.PIN_FILE)
            if invalid:
                (dest / host.CODEX_POLICY).write_text("deny_read = []")

        with patch.dict(os.environ), patch.multiple(
                host, version=lambda _: TARGET, environment=lambda _: {}, docker=docker, inventory=lambda *a, **kw: {},
                worker_id=lambda **kw: (None, ""), bridge=lambda: None,
                check_state=lambda *a: None, check_worker_pin=lambda *a: None, check_auth=lambda: None, idle=lambda: None,
                recovery_matches=lambda _: True, unpack=unpack, command=command,
                browser_profile=lambda _: {}, release_module=lambda *a: types.SimpleNamespace(),
                worker_options=lambda *a, **kw: (True, None), worker_inputs=lambda _: "e" * 64,
                inputs=lambda *a, **kw: {"bb-security": "input", "bb": "input"},
                verify=lambda *a: None):
            with tempfile.TemporaryDirectory() as tmp, patch("sys.stdout", new=io.StringIO()):
                if invalid:
                    with self.assertRaisesRegex(SystemExit, "deny_read"):
                        host.deploy(root, "deploy", revision, Path(tmp))
                elif fail_build:
                    with self.assertRaisesRegex(RuntimeError, "worker build failed"):
                        host.deploy(root, "deploy", revision, Path(tmp))
                else:
                    with self.assertRaisesRegex(RuntimeError, "setup reached"):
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

    def test_invalid_policy_blocks_before_build(self):
        events, root = self.deploy(fail_build=False, invalid=True)
        self.assertEqual(events, [("docker", ("compose", "version"))])
        self.assertFalse((root / "releases").exists())

    def test_worker_and_compose_builds_precede_setup(self):
        events, root = self.deploy(fail_build=False)
        worker_build = next(i for i, event in enumerate(events)
                            if event[0] == "command" and event[1][:2] == ("bash", "worker/build.sh"))
        builds = [i for i, event in enumerate(events) if event[0] == "docker"
                  and event[1][:2] == ("compose", "-p") and "build" in event[1]]
        setup = next(i for i, event in enumerate(events) if event[0] == "docker" and "up" in event[1])
        self.assertTrue(builds)
        self.assertLess(worker_build, min(builds))
        self.assertLess(max(builds), setup)
        self.assertTrue((root / "releases" / ("worker-" + "e" * 64 + ".id")).is_file())

    def test_worker_build_failure_stops_before_service_change(self):
        events, root = self.deploy(fail_build=True)
        self.assertIn(("command", ("bash", "worker/build.sh",
                                   "bb-deploy/worker:" + "e" * 64)), events)
        self.assertFalse(any(event[0] == "docker" and (
            event[1][0] in ("stop", "up") or "build" in event[1]) for event in events))
        self.assertFalse((root / "releases").exists())


if __name__ == "__main__":
    fake_command(sys.argv[1], sys.argv[2:])
