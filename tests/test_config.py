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

from scripts import host


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = "172.30.0.0/16"
BOX = "test-box"
BOX_ID = "a" * 64
OTHER_ID = "b" * 64
PROFILE_ERROR = "unable to apply apparmor profile: no such file or directory"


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
                    settings.update(BB_DATA_DIR=data, BB_BOX_ID=BOX, BB_APP_URL="https://bb.example.test")
                result = self.config("bb", settings, reference)
                self.assert_ok(result)
                model = json.loads(result.stdout)
                self.assertEqual(model["networks"]["default"]["name"], "bb_default")
                self.assertIs(model["x-data"]["bind"].get("create_host_path"), False)
                services = model["services"]
                expected = self.mount(services["reference"], "/home/node")
                for name in ("setup", "bb"):
                    mount = self.mount(services[name], "/home/node")
                    self.assertEqual(mount["type"], "bind")
                    self.assertEqual(mount["source"], str(source or self.release / "data"))
                    self.assertEqual(mount["bind"], expected["bind"])
                bb = services["bb"]
                self.assertIn("1234", list(map(str, bb["group_add"])))
                self.assertEqual([(p.get("host_ip"), p["target"], str(p["published"]))
                                  for p in bb["ports"]], [("127.0.0.1", 38886, "38886")])
                self.assertEqual(services["setup"]["network_mode"], "none")
                self.assertEqual(services["bb-security"]["network_mode"], "none")
                if source is not None:
                    for key in ("BB_BOX_ID", "BB_APP_URL"):
                        self.assertEqual(bb["environment"][key], settings[key])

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
        print('healthy')
    elif target == os.environ['TEST_BOX_ID']:
        print('|'.join((target, os.environ['TEST_STATUS'],
                       json.dumps([os.environ['TEST_PROFILE']]), os.environ['TEST_ERROR'])))
    else:
        sys.exit(1)
elif operation != 'start':
    sys.exit(2)
""")

    def recover(self, *, box=BOX, status="exited", profile="apparmor=bb-box-nested-v1",
                error=PROFILE_ERROR, ambiguous=False):
        self.log.unlink(missing_ok=True)
        boxes = [
            (f"/bbbox-{BOX}-0123abcd", BOX, BOX_ID),
            ("/bbbox-unrelated", "unrelated", OTHER_ID),
            (f"/bbbox-{BOX}-0123abcd", "wrong-label", OTHER_ID),
            ("/renamed-container", BOX, OTHER_ID),
        ]
        if ambiguous:
            boxes.append((f"/bbbox-{BOX}", BOX, OTHER_ID))
        env = dict(self.env, BB_BOX_ID=box, BB_RECOVERY_WAIT_SECONDS="1",
                   DOCKER_CLI=str(self.bin / "docker"), TEST_BOXES=json.dumps(boxes),
                   TEST_BOX_ID=BOX_ID, TEST_STATUS=status, TEST_PROFILE=profile,
                   TEST_ERROR=error)
        result = self.run_command([
            "/bin/sh", ROOT / "security/recover.sh", "/bin/sh", "-c", "echo controller",
        ], env=env)
        self.assert_ok(result)
        self.assertEqual(result.stdout.strip(), "controller")
        return [args[1:] for args in self.commands("docker") if args[0] == "start"]

    def test_only_selected_box_with_missing_profile_is_retried(self):
        self.assertEqual(self.recover(), [[BOX_ID]])
        for options in (
            {"box": ""}, {"box": "test.*"}, {"box": "unknown-box"}, {"ambiguous": True},
            {"status": "running"}, {"profile": "apparmor=unconfined"}, {"error": "OOM"},
        ):
            with self.subTest(**options):
                self.assertEqual(self.recover(**options), [])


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
        applied = "\n".join(" ".join(rule) for rule in rules)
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
            live = {"engine": {"Mounts": [], "NetworkSettings": {"Networks": {"bb_default": {}}},
                               "Config": {"Env": [f"{k}={v}" for k, v in self.env.items()]}}}
            volumes = [{"target": "/engine-tls", "source": str(self.root / "engine/server"),
                        "read_only": True},
                       {"target": "/home/rootless/.local/share/docker", "source": "data"}]
            model = {"engine": {"environment": self.env, "volumes": volumes}}
            with self.assertRaisesRegex(SystemExit, "firewall differs"):
                host.check_state(live, self.root, self.root, model, adopting=False)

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
