from contextlib import redirect_stdout
import io
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import box_pin, host


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = "172.30.0.0/16"
BOX = "test-box"
BOX_ID = "a" * 64
OTHER_ID = "b" * 64
PROFILE_ERROR = "unable to apply apparmor profile: no such file or directory"
INSTALL = "install-fixture"


class OfflineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.env = {"HOME": str(self.root), "PATH": os.defpath, "LC_ALL": "C"}
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "commands.jsonl"

    def run_command(self, command, *, cwd=None, env=None):
        return subprocess.run(
            command, cwd=cwd or self.root, env=self.env if env is None else env,
            capture_output=True, text=True, timeout=15,
        )

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def fake_commands(self, names, body):
        executable = self.bin / "fake.py"
        executable.write_text(
            "#!/bin/sh\n"  # Run Python from a path that may contain spaces.
            "\"$TEST_PYTHON\" - \"$0\" \"$@\" <<'PYTHON'\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "name = Path(sys.argv[1]).name\n"
            "args = sys.argv[2:]\n"
            "with open(os.environ['TEST_LOG'], 'a') as log:\n"
            "    log.write(json.dumps([name, *args]) + '\\n')\n"
            + body + "\nPYTHON\n"
        )
        executable.chmod(0o700)
        for name in names:
            (self.bin / name).symlink_to(executable)
        self.env.update(
            PATH=str(self.bin), TEST_PYTHON=sys.executable,
            TEST_LOG=str(self.log),
        )

    def commands(self, name):
        if not self.log.exists():
            return []
        return [args for tool, *args in map(json.loads, self.log.read_text().splitlines())
                if tool == name]


class ComposeConfigTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.release = self.root / "release"
        for name in ("docker-compose.yaml", "engine/docker-compose.yaml"):
            path = self.release / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, path)
        self.env["DOCKER_HOST"] = f"unix://{self.root / 'no-daemon.sock'}"

    def config(self, project, settings, override=None):
        cwd = self.release if project == "bb" else self.release / "engine"
        manual = not {"BB_DATA_DIR", "ENGINE_SERVER_DIR"}.intersection(settings)
        env_file = cwd / ".env" if manual else self.root / "private.env"
        env_file.write_text("".join(f"{key}='{value}'\n" for key, value in settings.items()))
        command = [shutil.which("docker") or "docker", "compose", "-p", project]
        if not manual:
            command.extend(["--env-file", str(env_file)])
        if override:
            command.extend(["-f", "docker-compose.yaml", "-f", str(override)])
        return self.run_command([*command, "config", "--format", "json"], cwd=cwd)

    @staticmethod
    def mount(service, target):
        return next(volume for volume in service["volumes"] if volume["target"] == target)

    def test_engine_and_loader_drift_in_status_and_plan(self):
        # Exercise the host decision with Docker inventory and Compose rendering
        # stubbed at the boundary. No privileged mounts or devices are created.
        rev = "a" * 40
        src = self.root / "releases" / rev
        (src / "engine").mkdir(parents=True)
        (self.root / "data").mkdir()
        (src / "engine/seccomp.json").write_text('{"syscalls":[]}')
        (src / "controller").mkdir()
        shutil.copyfile(ROOT / box_pin.PIN_FILE, src / box_pin.PIN_FILE)
        (self.root / "current").symlink_to("releases/" + rev)
        options = ["apparmor=bb-rootless-v1", "systempaths=unconfined"]
        model = {
            "setup": dict(image="bb", build={}),
            "bb": dict(image="bb", environment={"BB_BOX_ID": BOX}, volumes=[]),
            "bb-security": dict(volumes=[], network_mode="none"),
            "policy": dict(volumes=[], network_mode="none", cap_add=["MAC_ADMIN"]),
            "engine": dict(environment={"EXTRA_BLOCKED_CIDRS": ""}, volumes=[],
                           security_opt=options + ["seccomp=./seccomp.json"],
                           sysctls={"net.ipv6.conf.all.disable_ipv6": "1"},
                           devices=[dict(source="/dev/net/tun", target="/dev/net/tun", permissions="rw")]),
        }
        live = {}
        for name in ("bb", "bb-security", "policy", "engine"):
            net = model[name].get("network_mode", "bb_default")
            live[name] = dict(State={"Running": True}, Image=name, Mounts=[],
                              Config={"Env": ["BB_BOX_ID=" + BOX]}, HostConfig=dict(NetworkMode=net, MaskedPaths=["/proc/kcore"],
                                              ReadonlyPaths=["/proc/sys"]),
                              NetworkSettings={"Networks": {net: {}}})
        live["policy"]["HostConfig"]["CapAdd"] = ["CAP_MAC_ADMIN"]
        live["engine"]["AppArmorProfile"] = "bb-rootless-v1"
        live["engine"]["HostConfig"].update(
            MaskedPaths=[], ReadonlyPaths=[], SecurityOpt=[options[0], 'seccomp={"syscalls":[]}'],
            Sysctls=model["engine"]["sysctls"],
            Devices=[dict(PathOnHost="/dev/net/tun", PathInContainer="/dev/net/tun", CgroupPermissions="rw")])
        record = dict(network="bridge", box=BOX, firewall="baseline", archive=host.digest(host.files(src)),
                      inputs=host.inputs(src, model), images={key: key for key in live},
                      bbBoxSource=box_pin.read(src / box_pin.PIN_FILE), bbBoxPath=box_pin.SOURCE)
        manifest = src.with_suffix(".json")
        manifest.write_text(json.dumps(record))
        manifest.chmod(0o600)
        rendered = json.dumps(dict(services=model, volumes={"data": {"name": "bb-engine_data"}}))

        def action(kind):
            with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
                host.deploy(self.root, kind, rev, Path(tmp))
                return out.getvalue()

        with patch.dict(os.environ), patch.object(host.required_controller, "converge_browser", return_value=False), patch.multiple(
                host, engine_identity=lambda: "volume", version=lambda _: rendered, environment=lambda _: {"bb-engine": "env"}, inventory=lambda *a, **kw: live,
                worker_id=lambda **kw: (BOX_ID, BOX), bridge=lambda: "bridge",
                docker=lambda *a, **kw: rendered, check_auth=lambda: None, idle=lambda: None,
                check_state=lambda *a: None, check_box_image=lambda *a: None, recovery_matches=lambda _: True,
                check_engine_policies=lambda *a: None, firewall_policy=lambda *a: "baseline",
                unpack=lambda dest: shutil.copytree(src, dest, dirs_exist_ok=True),
                command=lambda *a, **kw: None, verify=lambda *a: None):
            self.assertIn("Health checks passed", action("status"))
            self.assertIn("Apply: no service changes", action("plan"))
            for name, field, value in (
                ("policy", "CapAdd", ["CAP_MAC_ADMIN", "CAP_SYS_ADMIN"]),
                ("policy", "Mounts", [dict(Type="bind", Source="/", Destination="/host", RW=True)]),
                ("engine", "MaskedPaths", ["/proc/kcore"]), ("policy", "ReadonlyPaths", []),
                ("engine", "Devices", []), ("engine", "Sysctls", {}),
                ("engine", "SecurityOpt", options + ["seccomp=unconfined"]),
                ("engine", "SecurityOpt", options + ['seccomp={"syscalls":[]}', "label=disable"]),
                ("bb", "GroupAdd", ["0"]),
                ("bb", "Devices", live["engine"]["HostConfig"]["Devices"]),
            ):
                target = live[name] if field == "Mounts" else live[name]["HostConfig"]
                with self.subTest(service=name, field=field), patch.dict(target, {field: value}):
                    with self.assertRaisesRegex(SystemExit, "Service drift: " + name):
                        action("status")
                    self.assertIn("Apply: " + name, action("plan"))

    def test_builds_use_the_default_network(self):
        for project, settings in (("bb", dict(DOCKER_SOCKET_GID="1234")),
                                  ("bb-engine", dict(BB_BRIDGE_CIDR=BRIDGE, EXTRA_BLOCKED_CIDRS=""))):
            result = self.config(project, settings)
            self.assert_ok(result)
            for service in json.loads(result.stdout)["services"].values():
                self.assertNotIn("network", service.get("build", {}))

    def test_controller_config_preserves_state_and_loopback(self):
        data = self.root / "private data"
        # Compose 2.38 omits false from service binds, while 5.8 omits true.
        # Render a known-safe bind with the same CLI instead of guessing the default.
        reference = self.root / "reference.yaml"
        reference.write_text("""services:
  reference:
    image: unused
    volumes:
      - {type: bind, source: ./data, target: /home/node, bind: {create_host_path: false}}
""")
        for source in (None, data):
            with self.subTest(data=source):
                settings = {"DOCKER_SOCKET_GID": "1234"}
                if source is not None:
                    settings.update(BB_DATA_DIR=data, BB_BOX_ID=BOX, BB_APP_URL="https://bb.example.test",
                                    BB_CONTROLLER_VERSION="1.2.3")
                result = self.config("bb", settings, reference)
                self.assert_ok(result)
                model = json.loads(result.stdout)
                self.assertEqual(model["networks"]["default"]["name"], "bb_default")
                self.assertIs(model["x-data"]["bind"].get("create_host_path"), False)
                services = model["services"]
                expected = self.mount(services["reference"], "/home/node")
                for name in ("setup", "bb"):
                    tag = "1.2.3" if source else "manual"
                    self.assertEqual(services[name]["image"], f"bb-controller-local:{tag}")
                    mount = self.mount(services[name], "/home/node")
                    self.assertEqual(mount["type"], "bind")
                    self.assertEqual(mount["source"], str(source or self.release / "data"))
                    self.assertEqual(mount["bind"], expected["bind"])
                bb = services["bb"]
                self.assertEqual(bb["tmpfs"], [box_pin.DIST + ":" + box_pin.TMPFS])
                self.assertNotIn("tmpfs", services["setup"])
                self.assertIn("1234", list(map(str, bb["group_add"])))
                self.assertEqual([(p.get("host_ip"), p["target"], str(p["published"]))
                                  for p in bb["ports"]], [("127.0.0.1", 38886, "38886")])
                self.assertEqual(services["setup"]["network_mode"], "none")
                self.assertEqual(services["bb-security"]["network_mode"], "none")
                if source is not None:
                    for key in ("BB_BOX_ID", "BB_APP_URL"):
                        self.assertEqual(bb["environment"][key], settings[key])

    def test_box_source_mounts_and_dist_contract(self):
        tmpfs = {box_pin.DIST: box_pin.TMPFS}
        host.check_box_mounts("bb", ["/home/node", "/etc/bb-box/recover.sh"], tmpfs | {"/tmp": "rw"})
        for destination in ("/", "/opt", "/opt/bb-box", "/opt/bb-box/node_modules",
                            box_pin.DIST, "/etc/bb-box", box_pin.IMAGE_PIN):
            with self.subTest(destination=destination), self.assertRaisesRegex(SystemExit, "masks bundled"):
                host.check_box_mounts("bb", [destination], tmpfs)
        for unsafe in ({}, {box_pin.DIST: "ro"}):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(SystemExit, "dist tmpfs"):
                host.check_box_mounts("bb", ["/home/node"], unsafe)
        with self.assertRaisesRegex(SystemExit, "masks bundled"):
            host.check_box_mounts("bb", ["/home/node"], tmpfs | {"/opt": "rw"})

    def test_engine_config_preserves_state_and_does_not_publish_ports(self):
        server = self.root / "private tls"
        for source, extra in ((None, ""), (server, "8.8.8.0/24")):
            with self.subTest(server=source):
                settings = dict(BB_BRIDGE_CIDR=BRIDGE, EXTRA_BLOCKED_CIDRS=extra)
                if source is not None:
                    settings["ENGINE_SERVER_DIR"] = source
                result = self.config("bb-engine", settings)
                self.assert_ok(result)
                model = json.loads(result.stdout)
                self.assertEqual(model["volumes"]["data"]["name"], "bb-engine_data")
                self.assertTrue(model["networks"]["bb"]["external"])
                self.assertEqual(model["networks"]["bb"]["name"], "bb_default")
                engine = model["services"]["engine"]
                data = self.mount(engine, "/home/rootless/.local/share/docker")
                self.assertEqual((data["type"], data["source"]), ("volume", "data"))
                tls = self.mount(engine, "/engine-tls")
                self.assertEqual(tls["source"], str(source or self.release / "engine/server"))
                self.assertTrue(tls["read_only"])
                self.assertFalse(engine.get("ports"))
                self.assertEqual(engine["environment"]["EXTRA_BLOCKED_CIDRS"], extra)
                self.assertEqual(engine["environment"]["BB_BRIDGE_CIDR"], BRIDGE)
                self.assertIn("apparmor=bb-rootless-v1", engine["security_opt"])
                for scope in ("all", "default"):
                    self.assertEqual(str(engine["sysctls"][f"net.ipv6.conf.{scope}.disable_ipv6"]), "1")

    def test_engine_volume_required_after_adoption_or_when_live(self):
        with patch.object(host, "docker", side_effect=RuntimeError) as docker:
            self.assertIsNone(host.engine_volume(False, {}, self.root))
            docker.assert_not_called()
            with self.assertRaisesRegex(SystemExit, "bb-engine_data"):
                host.engine_volume(True, {}, self.root)
            docker.assert_called_once_with("volume", "inspect", "bb-engine_data")
        for managed, live in ((False, {"engine": {}}), (True, {})):
            with patch.object(host, "docker"):
                override = host.engine_volume(managed, live, self.root)
            settings = dict(BB_BRIDGE_CIDR=BRIDGE, EXTRA_BLOCKED_CIDRS="")
            result = self.config("bb-engine", settings, override)
            self.assert_ok(result)
            data = json.loads(result.stdout)["volumes"]["data"]
            self.assertEqual(data["name"], "bb-engine_data")
            self.assertTrue(data["external"])

    def test_required_settings(self):
        for project, settings, missing in (
            ("bb", {}, "DOCKER_SOCKET_GID"),
            ("bb-engine", {"EXTRA_BLOCKED_CIDRS": ""}, "BB_BRIDGE_CIDR"),
            ("bb-engine", {"BB_BRIDGE_CIDR": BRIDGE}, "EXTRA_BLOCKED_CIDRS"),
        ):
            with self.subTest(missing=missing):
                result = self.config(project, settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(missing, result.stderr)


class PolicyTests(OfflineTest):
    def test_security_loader_uses_pinned_ca_and_https_apt(self):
        loader = (ROOT / "security/loader/Dockerfile").read_text()
        root = (ROOT / "Dockerfile").read_text()
        node = next(line.removeprefix("FROM ") for line in root.splitlines()
                    if line.startswith("FROM node:24-bookworm@"))
        self.assertIn(f"COPY --from={node} /etc/ssl/certs/ca-certificates.crt "
                      "/etc/ssl/certs/ca-certificates.crt\n", loader)
        self.assertIn("sed -i 's#http://deb.debian.org/#https://deb.debian.org/#g' "
                      "/etc/apt/sources.list.d/debian.sources", loader)
        self.assertIn("apt-get update", loader)
        self.assertIn("apt-get install -y --no-install-recommends apparmor", loader)
        self.assertIn("rm -rf /var/lib/apt/lists/*", loader)
        self.assertNotIn("http://deb.debian.org/debian ", loader)

    def test_provider_inventory_only_relays_versions(self):
        with patch.object(host, "docker", side_effect=[
                "codex-cli 0.175.0", "2.1.341 (Claude Code)", "1.9.0", "token=1.2.3",
                "1.2.3\nprivate", RuntimeError("missing"), subprocess.TimeoutExpired("cli", 10)]):
            versions = [host.provider_version("worker", tool)
                        for tool in ("codex", "claude", "pi", "pi", "pi", "pi", "pi")]
        self.assertEqual(versions, ["0.175.0", "2.1.341", "1.9.0"] + ["unavailable"] * 4)

    def test_worker_build_identity_survives_interrupted_apply(self):
        key = "a" * 64
        image = "sha256:" + "b" * 64
        self.assertIsNone(host.worker_image(self.root, key, "")["image"])
        record = self.root / ("worker-" + key + ".id")
        record.write_text(image)
        record.chmod(0o600)
        self.assertEqual(host.worker_image(self.root, key, "machine"),
                         dict(inputs=key, tag="bb-deploy/worker:" + key, image=image, machine="machine"))
        self.assertIsNone(host.worker_image(self.root, "c" * 64, "")["image"])
        record.write_text("")
        with self.assertRaisesRegex(SystemExit, "Invalid recorded worker image"):
            host.worker_image(self.root, key, "")

    def test_worker_management_is_opt_in_for_existing_hosts(self):
        self.assertEqual(host.worker_options({}, ROOT, False), (False, None))
        self.assertEqual(host.worker_options({}, ROOT, True), (True, None))
        env = self.root / "bb.env"
        env.write_text("BB_MANAGE_WORKER=1\nBB_WORKER_RESERVE_MIB=4608\n")
        self.assertEqual(host.worker_options({"bb": str(env)}, ROOT, False), (True, 4608))
        env.write_text("BB_MANAGE_WORKER=1\nBB_MANAGE_WORKER=0\n")
        with self.assertRaisesRegex(SystemExit, "Duplicate"):
            host.worker_options({"bb": str(env)}, ROOT, False)

    def test_managed_browser_policy_extends_only_exact_clone_calls(self):
        base = host.seccomp((ROOT / "security/seccomp.json").read_text())
        profile = host.browser_profile(ROOT)
        expected = [dict(names=["clone"], action="SCMP_ACT_ALLOW",
                         args=[dict(index=0, value=flags, op="SCMP_CMP_EQ")])
                    for flags in (0x10000011, 0x70000011, 0x20000011)]
        base["syscalls"].extend(expected)
        self.assertEqual(profile, base)

    def test_engine_migration_guard_without_live_containers(self):
        current = self.root / "current"
        candidate = self.root / "candidate"
        seccomp = "engine/seccomp.json"
        apparmor = "engine/loader/policy"
        (current / "engine/loader").mkdir(parents=True)
        (current / seccomp).write_text('{"syscalls": [], "defaultAction": "SCMP_ACT_ERRNO"}')
        (current / apparmor).write_text("deny /private rw,\n")
        shutil.copytree(current, candidate)
        host.check_engine_policies(current, candidate)
        for path, replacement in ((seccomp, '{"syscalls": [], "defaultAction": "SCMP_ACT_ALLOW"}'),
                                  (apparmor, "/private rw,\n")):
            with self.subTest(path=path):
                (candidate / path).write_text(replacement)
                with self.assertRaisesRegex(SystemExit, "requires migration"):
                    host.check_engine_policies(current, candidate)
                shutil.copyfile(current / path, candidate / path)

    def test_adoption_allows_comments_but_preserves_policy_rules(self):
        source = (ROOT / "security/loader/policy").read_text()
        self.assertEqual(host.apparmor(source), host.apparmor("# site note\n" + source))
        self.assertNotEqual(host.apparmor(source),
                            host.apparmor(source.replace("#include <tunables/global>", "")))
        policy = json.loads((ROOT / "security/seccomp.json").read_text())
        expected = host.seccomp(json.dumps(policy))
        policy["syscalls"][0]["comment"] = "site note"
        self.assertEqual(host.seccomp(json.dumps(policy)), expected)
        policy["syscalls"][0]["names"].append("different-syscall")
        self.assertNotEqual(host.seccomp(json.dumps(policy)), expected)

    def test_engine_generator_preserves_security_boundaries(self):
        engine = self.root / "engine"
        (engine / "loader").mkdir(parents=True)
        for name in ("security/loader/policy", "security/seccomp.json", "engine/generate.py"):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        self.assert_ok(self.run_command([sys.executable, "generate.py"], cwd=engine))
        profile = (engine / "loader/policy").read_text()
        self.assertIn("profile bb-rootless-v1 ", profile)
        self.assertNotIn("bb-box-nested-v1", profile)
        for rule in ("deny network alg,", "deny /sys/kernel/security/**", "deny @{PROC}/kcore"):
            self.assertIn(rule, profile)
        worker = json.loads((self.root / "security/seccomp.json").read_text())
        generated = json.loads((engine / "seccomp.json").read_text())
        self.assertEqual(generated["defaultAction"], "SCMP_ACT_ERRNO")
        self.assertEqual(generated["archMap"], worker["archMap"])
        for rule in worker["syscalls"]:
            self.assertIn(rule, generated["syscalls"])
        additions = [rule for rule in generated["syscalls"] if rule not in worker["syscalls"]]
        namespace_calls = set()
        for rule in additions:
            if rule["names"] == ["sethostname"]:
                continue
            syscall, = rule["names"]
            namespace_calls.add(syscall)
            self.assertEqual(rule["action"], "SCMP_ACT_ALLOW")
            self.assertEqual([arg["op"] for arg in rule["args"]], ["SCMP_CMP_EQ"])
        self.assertEqual(namespace_calls, {"clone", "unshare", "setns"})


class RecoveryTests(OfflineTest):
    def setUp(self):
        super().setUp()
        node = shutil.which("node")
        if node:
            (self.bin / "node").symlink_to(node)
        self.fake_commands(["docker", "sleep"], """
import re

if name == 'sleep':
    sys.exit(0)
operation = args[0]
if operation == 'ps':
    for name, label, ident in json.loads(os.environ['TEST_BOXES']):
        filters = [args[i + 1] for i, arg in enumerate(args) if arg == '--filter']
        if all(
            re.search(f[5:], name) if f.startswith('name=')
            else f == 'label=bbbox.box=' + label
            for f in filters
        ):
            print(ident)
elif operation == 'inspect':
    target = args[-1]
    if target == 'bb-security':
        print(os.environ['TEST_LOADER_HEALTH'])
    elif target == 'bb-engine-policy' and os.environ.get('TEST_ENGINE_LOADER'):
        print(os.environ['TEST_ENGINE_LOADER'])
    elif target == 'bb-engine' and os.environ.get('TEST_ENGINE'):
        print(os.environ['TEST_ENGINE'])
    elif target == os.environ['TEST_BOX_ID']:
        if '"configured":' in args[2]:
            assert all(field in args[2] for field in (
                '.Mounts', '.HostConfig.Mounts', '.HostConfig.Tmpfs', '.HostConfig.VolumesFrom', '.Config.Labels'))
            print(os.environ['TEST_HOME_LAYOUT'])
        else:
            print('|'.join((target, os.environ['TEST_STATUS'],
                           json.dumps([os.environ['TEST_PROFILE']]), os.environ['TEST_ERROR'])))
    else:
        sys.exit(1)
elif operation == 'volume' and args[1] == 'inspect':
    assert args[-1] == 'bbbox-' + os.environ['BB_BOX_ID'] + '-home'
    assert all(field in args[3] for field in ('.Name', '.Labels', '.Options'))
    print(os.environ['TEST_HOME_METADATA'])
elif operation != 'start':
    sys.exit(2)
""")

    def recover(self, *, box=BOX, status="exited", profile="apparmor=bb-box-nested-v1",
                error=PROFILE_ERROR, ambiguous=False, loader="healthy", engine="", engine_loader="",
                extra_mounts=(), configured=None, inherited=None, tmpfs=None, home_storage=None,
                worker_labels=None, volume_labels=None):
        self.log.unlink(missing_ok=True)
        boxes = [
            (f"/bbbox-{BOX}-0123abcd", BOX, BOX_ID),
            ("/bbbox-unrelated", "unrelated", OTHER_ID),
            (f"/bbbox-{BOX}-0123abcd", "wrong-label", OTHER_ID),
            ("/renamed-container", BOX, OTHER_ID),
        ]
        if ambiguous:
            boxes.append((f"/bbbox-{BOX}", BOX, OTHER_ID))
        labels = {"bbbox.box": BOX, "bbbox.install": INSTALL}
        layout = {
            "mounts": [{"Destination": "/home/box", "Type": "volume", "RW": True,
                        "Name": f"bbbox-{BOX}-home"}, *extra_mounts],
            "configured": configured, "inherited": inherited, "tmpfs": tmpfs,
            "labels": labels if worker_labels is None else worker_labels,
        }
        metadata = {"name": f"bbbox-{BOX}-home", "type": home_storage,
                    "labels": {**labels, "bbbox.home": "true"} if volume_labels is None else volume_labels}
        env = dict(self.env, PATH=f"{self.bin}:{os.defpath}",
                   BB_BOX_ID=box, BB_RECOVERY_WAIT_SECONDS="1",
                   DOCKER_CLI=str(self.bin / "docker"), TEST_BOXES=json.dumps(boxes),
                   TEST_BOX_ID=BOX_ID, TEST_STATUS=status, TEST_PROFILE=profile,
                   TEST_ERROR=error, TEST_LOADER_HEALTH=loader, TEST_ENGINE=engine,
                   TEST_ENGINE_LOADER=engine_loader, TEST_HOME_LAYOUT=json.dumps(layout),
                   TEST_HOME_METADATA=json.dumps(metadata))
        result = self.run_command([
            "/bin/sh", ROOT / "security/recover.sh", "/bin/sh", "-c", "echo controller",
        ], env=env)
        self.assert_ok(result)
        self.assertEqual(result.stdout.strip(), "controller")
        calls = self.commands("docker")
        starts = [i for i, args in enumerate(calls) if args[0] == "start"]
        for i in starts:
            required_loader = "bb-engine-policy" if calls[i][-1] == OTHER_ID else "bb-security"
            self.assertTrue(any(args[-1] == required_loader and args[0] == "inspect"
                                for args in calls[:i]))
        return [calls[i][1:] for i in starts]

    @unittest.skipUnless(shutil.which("node"), "Node is required for the worker recovery check")
    def test_only_selected_box_with_missing_profile_is_retried(self):
        self.assertEqual(self.recover(), [[BOX_ID]])
        for options in (
            {"box": ""}, {"box": "test.*"}, {"box": "unknown-box"}, {"ambiguous": True},
            {"status": "running"}, {"profile": "apparmor=unconfined"}, {"error": "OOM"},
            {"error": ""}, {"error": "unable to apply apparmor profile: permission denied"},
            {"error": "mount: no such file or directory"}, {"loader": "starting"},
        ):
            with self.subTest(**options):
                self.assertEqual(self.recover(**options), [])

    def test_engine_retry_requires_the_owned_healthy_loader_and_missing_profile(self):
        loader = "bb-engine|policy|healthy"
        engine = f"{OTHER_ID}|bb-engine|engine|exited|bb-rootless-v1|"
        self.assertEqual(self.recover(box="", engine=engine + PROFILE_ERROR, engine_loader=loader),
                         [[OTHER_ID]])
        for data, health in (
            (engine, loader),
            (engine + "OOM", loader),
            (engine.replace("|exited|", "|running|") + PROFILE_ERROR, loader),
            (engine.replace("|engine|", "|other|") + PROFILE_ERROR, loader),
            (engine + PROFILE_ERROR, "another-project|policy|healthy"),
        ):
            with self.subTest(engine=data, health=health):
                self.assertEqual(self.recover(box="", engine=data, engine_loader=health), [])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the worker recovery check")
    def test_boot_retry_requires_a_persistent_home_root(self):
        inherited = ["donor:rw"]
        self.assertEqual(self.recover(inherited=inherited), [])
        self.assertEqual(self.recover(home_storage="tmpfs"), [])
        spec = {"Target": "/home/box", "Type": "volume", "Source": f"bbbox-{BOX}-home"}
        self.assertEqual(self.recover(configured=[dict(spec, VolumeOptions={"Subpath": "alternate-home"})],
                                      inherited=inherited), [])
        self.assertEqual(self.recover(configured=[spec], inherited=inherited), [[BOX_ID]])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the worker recovery check")
    def test_boot_retry_requires_matching_home_ownership_labels(self):
        labels = {"bbbox.box": BOX, "bbbox.install": INSTALL, "bbbox.home": "true"}
        self.assertEqual(self.recover(volume_labels=labels), [[BOX_ID]])
        for key, foreign in (("bbbox.box", "other-box"), ("bbbox.install", "other-install"),
                             ("bbbox.home", "false")):
            for invalid in ({**labels, key: foreign}, {k: v for k, v in labels.items() if k != key}):
                with self.subTest(labels=invalid):
                    self.assertEqual(self.recover(volume_labels=invalid), [])
        self.assertEqual(self.recover(worker_labels={"bbbox.box": BOX}), [])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the worker recovery check")
    def test_boot_retry_refuses_mount_overlap_and_accepts_siblings(self):
        for path in ("/", "//home/./", "/home/box/cache", "/home/box-tools"):
            allowed = [[BOX_ID]] if path == "/home/box-tools" else []
            cases = (
                {"extra_mounts": [{"Type": "bind", "Destination": path}]},
                {"configured": [{"Type": "bind", "Target": path}]},
                {"tmpfs": {path: "rw"}},
            )
            for layout in cases:
                with self.subTest(path=path, layout=layout):
                    self.assertEqual(self.recover(**layout), allowed)


class FirewallTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.fake_commands(["id", "iptables", "setpriv"], """
if name == 'id' and args == ['-u']:
    print('0')
elif name == 'iptables':
    if os.environ.get('TEST_IPTABLES_FAIL') and '-A' in args:
        sys.exit(1)
elif name != 'setpriv':
    sys.exit(2)
""")
        (self.bin / "grep").symlink_to(shutil.which("grep", path=os.defpath))
        self.env.update(BB_BRIDGE_CIDR=BRIDGE, EXTRA_BLOCKED_CIDRS="8.8.8.0/24")

    def start_engine(self, **settings):
        self.log.unlink(missing_ok=True)
        return self.run_command(["/bin/sh", ROOT / "engine/engine/start"],
                                env=dict(self.env, **settings))

    def test_engine_firewall_limits_ingress_and_egress(self):
        self.assert_ok(self.start_engine())
        rules = [args[args.index("-w") + 2:] if "-w" in args else args
                 for args in self.commands("iptables")]
        for chain in ("INPUT", "OUTPUT", "FORWARD"):
            self.assertLess(rules.index(["-P", chain, "DROP"]), rules.index(["-F"]))
        accepts = {tuple(rule[1:]) for rule in rules if rule[-2:] == ["-j", "ACCEPT"]}
        self.assertEqual(accepts, {
            ("INPUT", "-i", "lo", "-j", "ACCEPT"),
            ("INPUT", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"),
            ("INPUT", "-s", BRIDGE, "-p", "tcp", "--dport", "2376", "-j", "ACCEPT"),
            ("OUTPUT", "-o", "lo", "-j", "ACCEPT"),
            ("OUTPUT", "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"),
            ("OUTPUT", "-p", "tcp", "-m", "multiport", "--dports", "80,443", "-j", "ACCEPT"),
        })
        egress = [rule[2:] for rule in rules if rule[:2] == ["-A", "OUTPUT"]]
        web = egress.index(["-p", "tcp", "-m", "multiport", "--dports", "80,443", "-j", "ACCEPT"])
        blocked = [ipaddress.ip_network(rule[1]) for rule in egress[:web]
                   if rule[0] == "-d" and rule[-2:] == ["-j", "REJECT"]]
        for address in ("10.0.0.1", "100.64.0.1", "169.254.169.254", "172.30.0.1",
                        "192.168.0.1", "198.18.0.1", "224.0.0.1", "8.8.8.8"):
            with self.subTest(address=address):
                self.assertTrue(any(ipaddress.ip_address(address) in net for net in blocked))
        self.assertFalse(any(ipaddress.ip_address("1.1.1.1") in net for net in blocked))
        self.assertEqual(egress[web + 1:], [["-j", "REJECT"]])
        self.assertEqual(len(self.commands("setpriv")), 1)

        # A first deployment must preserve a legacy engine's extra local ranges.
        applied = "\n".join(" ".join(rule) for rule in rules if rule != ["-F"])
        applied = applied.replace("-p tcp --dport", "-p tcp -m tcp --dport").replace(
            "-j REJECT", "-j REJECT --reject-with icmp-port-unreachable")
        for invalid in (applied.replace("-P OUTPUT DROP", "-P OUTPUT ACCEPT"),
                        applied.replace("-A OUTPUT", "-A OUTPUT -j ACCEPT\n-A OUTPUT", 1),
                        applied.rsplit("\n", 1)[0]):
            with patch.object(host, "docker", return_value=invalid), self.assertRaises(SystemExit):
                host.check_firewall(ROOT, self.env)
        with patch.object(host, "docker", return_value=applied):
            host.check_firewall(ROOT, self.env)
            with self.assertRaises(SystemExit):
                host.check_firewall(ROOT, dict(self.env, EXTRA_BLOCKED_CIDRS=""))

            # A modern engine has matching env entries even if a built-in block is removed.
            start = self.root / "engine/engine/start"
            start.parent.mkdir(parents=True)
            start.write_text((ROOT / "engine/engine/start").read_text().replace("10.0.0.0/8 ", ""))
            self.assertNotEqual(host.firewall_policy(ROOT, self.env),
                                host.firewall_policy(self.root, self.env))
            live = {"engine": {"State": {"Running": True}, "Mounts": [], "NetworkSettings": {"Networks": {"bb_default": {}}},
                               "Config": {"Env": [f"{k}={v}" for k, v in self.env.items()]}}}
            volumes = [{"target": "/engine-tls", "source": str(self.root / "engine/server"),
                        "read_only": True},
                       {"target": "/home/rootless/.local/share/docker", "source": "data"}]
            model = {"engine": {"environment": self.env, "volumes": volumes}}
            with self.assertRaisesRegex(SystemExit, "firewall differs"):
                host.check_state(live, self.root, self.root, model, adopting=False)

    def test_unexpected_engine_mount(self):
        model = {"volumes": [dict(target="/engine-tls", type="bind", source="/tls", read_only=True)]}
        item = {"HostConfig": dict(NetworkMode="bb_default", MaskedPaths=["/proc/kcore"],
                                   ReadonlyPaths=["/proc/sys"]),
                "NetworkSettings": {"Networks": {"bb_default": {}}},
                "Mounts": [dict(Destination="/engine-tls", Source="/tls", Type="bind", RW=False)]}
        self.assertIsNone(host.runtime_mismatch("engine", item, model, self.root))
        item["Mounts"].append(dict(Destination="/extra", Source="/host", Type="bind", RW=True))
        self.assertEqual(host.runtime_mismatch("engine", item, model, self.root), "mount destinations")

    def test_invalid_input_or_rule_failure_stops_startup(self):
        for settings in (
            {"BB_BRIDGE_CIDR": "0.0.0.0/0"},
            {"EXTRA_BLOCKED_CIDRS": "--flush"},
            {"TEST_IPTABLES_FAIL": "1"},
        ):
            with self.subTest(**settings):
                self.assertNotEqual(self.start_engine(**settings).returncode, 0)
                self.assertEqual(self.commands("setpriv"), [])
                if "TEST_IPTABLES_FAIL" not in settings:
                    self.assertEqual(self.commands("iptables"), [])
