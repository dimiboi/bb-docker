"""Offline checks for the worker build's inputs and Docker boundary."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import box_pin, host
from worker import codex_guard

ROOT = Path(__file__).resolve().parents[1]
PIN = box_pin.read(ROOT / box_pin.PIN_FILE)
REVISION = PIN["commit"]


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.machines = Path(scratch.name) / "machines"
        self.policy = (ROOT / host.CODEX_POLICY).read_bytes()
        self.box = SimpleNamespace(pw_uid=1000, pw_gid=1000)
        self.owners = {}
        self.fstat = os.fstat
        self.chown = self.enterContext(patch.object(os, "fchown", side_effect=self.chown_fd))
        self.enterContext(patch.object(os, "fstat", side_effect=self.stat_fd))
        self.enterContext(patch.object(codex_guard.pwd, "getpwnam", return_value=self.box))
        self.enterContext(patch.object(codex_guard, "installed", side_effect=lambda: self.policy))

    def chown_fd(self, fd, uid, gid):
        self.owners[self.fstat(fd).st_ino] = (uid, gid)

    def stat_fd(self, fd):
        info = self.fstat(fd)
        # Model ownership on real directories without requiring root.
        uid, gid = self.owners.get(info.st_ino, (0, os.getegid()))
        return os.stat_result((*info[:4], uid, gid, *info[6:]))

    def test_denial_only_upgrade_and_rollback_on_same_home(self):
        original = self.policy
        target = host.codex_target(ROOT)
        codex_guard.prepare(self.machines)
        active = self.machines / target["endpoint"]
        credential = active / "auth.json"
        credential.touch(mode=0o600)
        self.chown.reset_mock()
        self.policy = original.replace(b"\n]", b'\n  "/home/box/.bb-machines/future.example-1234/auth.json",\n]')
        self.assertIn("future.example-1234", codex_guard.endpoints(self.policy))
        codex_guard.prepare(self.machines)

        def live_inventory(*args, **kwargs):
            homes, locked = codex_guard.inventory(self.machines)
            return dict(homes=homes, locked=locked, policy=hashlib.sha256(self.policy).hexdigest())

        with patch.object(host, "codex_inventory", side_effect=live_inventory):
            host.check_codex(target, "worker", "box")
            self.policy = original
            codex_guard.prepare(self.machines)
            host.check_codex(target, "worker", "box", final=True)
        self.assertEqual(self.chown.call_count, 2, "only the machine root should be chowned on restart")
        self.assertTrue(credential.exists())

    def test_restart_finishes_interrupted_mkdir(self):
        def interrupt(fd, uid, gid):
            if uid == self.box.pw_uid:
                raise InterruptedError("before bootstrap chown")
            self.chown_fd(fd, uid, gid)

        self.chown.side_effect = interrupt
        with self.assertRaisesRegex(InterruptedError, "before bootstrap chown"):
            codex_guard.prepare(self.machines)
        interrupted, = self.machines.iterdir()
        self.assertEqual(list(interrupted.iterdir()), [])
        self.assertEqual(stat.S_IMODE(interrupted.stat().st_mode), 0o700)

        self.chown.side_effect = self.chown_fd
        codex_guard.prepare(self.machines)
        self.assertEqual(self.owners[interrupted.stat().st_ino], (self.box.pw_uid, self.box.pw_gid))

    def test_rejects_populated_root_owned_bootstrap_home_without_chown(self):
        active = self.machines / host.codex_target(ROOT)["endpoint"]
        active.mkdir(mode=0o700, parents=True)
        (active / "auth.json").touch(mode=0o600)
        with self.assertRaisesRegex(SystemExit, "owned and writable by box"):
            codex_guard.prepare(self.machines)
        self.assertNotIn(active.stat().st_ino, self.owners)

    def test_rejects_unknown_home_even_when_empty(self):
        unknown = self.machines / "unknown-1234"
        unknown.mkdir(parents=True)
        with self.assertRaisesRegex(SystemExit, "Undeclared BB machine directory"):
            codex_guard.prepare(self.machines)
        self.assertEqual(list(self.machines.iterdir()), [unknown])


class WorkerImageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.release = self.root / "release"
        self.release.mkdir()
        (self.release / "controller").mkdir()
        shutil.copyfile(ROOT / box_pin.PIN_FILE, self.release / box_pin.PIN_FILE)
        (self.release / "scripts").mkdir()
        shutil.copyfile(ROOT / "scripts/box_pin.py", self.release / "scripts/box_pin.py")
        shutil.copytree(ROOT / "worker", self.release / "worker")
        shutil.copytree(ROOT / "security", self.release / "security")
        (self.release / "engine").mkdir()
        shutil.copyfile(ROOT / "engine/docker", self.release / "engine/docker")
        (self.release / "data").mkdir()
        (self.release / "data/auth.json").write_text("synthetic private state")
        self.archive = self.root / "upstream.tar.gz"
        upstream_dockerfile = (
            b"ARG UBUNTU=ubuntu:24.04\n"
            b"FROM ${UBUNTU} AS fetch\n"
            b"RUN --mount=type=bind,source=proxmox-lxc/template/guest/apt.sh,target=/mnt/apt.sh \\\n"
            b"    bash /mnt/apt.sh update -q \\\n"
            b" && bash /mnt/apt.sh install -y -q --no-install-recommends ca-certificates curl jq \\\n"
            b" && rm -rf /var/lib/apt/lists/*\n"
            b"FROM ${UBUNTU} AS linux\n"
            b"RUN --mount=type=bind,source=proxmox-lxc/template,target=/mnt/template \\\n"
            b"    --mount=type=bind,source=docker/customize.sh,target=/mnt/customize.sh \\\n"
            b"    --mount=type=bind,from=fetch,source=/artifacts,target=/mnt/artifacts \\\n"
            b"    --mount=type=bind,from=fetch,source=/etc/ssl/certs/ca-certificates.crt,target=/mnt/ca-certificates.crt \\\n"
            b"    --mount=type=cache,id=bb-box-apt,target=/var/cache/bb-box-apt,sharing=locked \\\n"
            b"    bash /mnt/customize.sh linux\n"
        )
        self.upstream_tools = [
            dict(name="claude-code", arch=arch, version="2.1.341",
                 url=f"https://example.org/2.1.341/linux-{platform}/claude")
            for arch, platform in (("x86_64", "x64"), ("arm64", "arm64"))
        ]
        self.upstream_tools.append(dict(name="codex", version="other"))
        self.upstream_files = {
            "docker/Dockerfile": upstream_dockerfile,
            "docker/customize.sh": b"",
            "docker/start": b"",
            "docker/fork-hold": b"",
            "proxmox-lxc/host/common.sh": b"",
            "proxmox-lxc/template/baseline-packages.txt": b"unzip\n",
            "proxmox-lxc/template/guest/apt.sh": b"#!/bin/bash\nexit 0\n",
            "proxmox-lxc/template/guest/baseline.sh": b"URIs: http://gb.archive.ubuntu.com/ubuntu\n",
            "unrelated": b"outside the selected setup paths",
        }
        self.write_archive(self.upstream_tools)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.context = self.root / "submitted"
        self.calls = self.root / "docker-calls"
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                        FIXTURE=str(self.archive), CONTEXT=str(self.context), CALLS=str(self.calls))
        self.stub("curl", f"""
            while [ "$#" -gt 0 ]; do
                case "$1" in
                    https://codeload.github.com/ahkohd/bb-box/tar.gz/{REVISION}) url=$1 ;;
                    -o) shift; output=$1 ;;
                esac
                shift
            done
            test -n "$url"
            cp "$FIXTURE" "$output"
        """)
        self.stub("docker", """
            printf '%s\\n' "$@" >>"$CALLS"
            test "$1" = build
            test "$DOCKER_BUILDKIT" = 1
            for context do :; done
            cp -R "$context" "$CONTEXT"
        """)

    def write_archive(self, tools):
        files = {
            **self.upstream_files,
            "proxmox-lxc/template/pins.json": json.dumps({"tools": tools}).encode(),
        }
        with tarfile.open(self.archive, "w:gz") as archive:
            manifest = json.dumps({"name": "bb-plugin-bb-box", "version": PIN["version"]}).encode()
            package = tarfile.TarInfo(f"bb-box-{REVISION}/package.json")
            package.size = len(manifest)
            archive.addfile(package, io.BytesIO(manifest))
            for name, contents in files.items():
                entry = tarfile.TarInfo(f"bb-box-{REVISION}/setup/{name}")
                entry.size = len(contents)
                archive.addfile(entry, io.BytesIO(contents))

    def trust_archive(self):
        # Trust the small fixture and exercise the real archive checksum check.
        checksum = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.release / box_pin.PIN_FILE).write_text(json.dumps(dict(PIN, sha256=checksum)))
        return checksum

    def stub(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\nset -eu\n" + script)
        path.chmod(0o755)

    def build(self, *args):
        return subprocess.run(
            ["bash", "worker/build.sh", *args], cwd=self.release, env=self.env,
            capture_output=True, text=True,
        )

    def test_checksum_failure_prevents_build(self):
        extracted = self.root / "extracted"
        self.env["EXTRACTED"] = str(extracted)
        self.stub("tar", 'touch "$EXTRACTED"')
        result = self.build("local/worker:r1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("did not match the pinned SHA-256", result.stderr)
        self.assertFalse(extracted.exists())
        self.assertFalse(self.calls.exists())

    def test_build_rejects_a_mismatched_plugin_manifest_before_extraction(self):
        checksum = self.trust_archive()
        (self.release / box_pin.PIN_FILE).write_text(json.dumps(dict(PIN, sha256=checksum, version="2.3.4")))
        extracted = self.root / "extracted"
        self.env["EXTRACTED"] = str(extracted)
        self.stub("tar", 'touch "$EXTRACTED"')
        result = self.build("local/worker:r1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("source manifest did not match", result.stderr)
        self.assertFalse(extracted.exists())
        self.assertFalse(self.calls.exists())

    def test_controller_build_verifies_the_same_archive_before_extracting(self):
        build = (ROOT / "controller/bundle.sh").read_text()
        verify = build.index("/tmp/box_pin.py /etc/bb-box/source.json")
        self.assertLess(verify, build.index("tar -xzf"))
        self.assertLess(build.index("tar -xzf"), build.index("npm ci --ignore-scripts --omit=dev --omit=optional"))
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn(f"COPY {box_pin.PIN_FILE} {box_pin.IMAGE_PIN}", dockerfile)
        self.assertIn("USER node", dockerfile)
        self.assertIn("chmod -R go-w /opt/bb-box", build)

    def test_pin_changes_only_controller_and_worker_fingerprints(self):
        for name in ("Dockerfile", "docker-compose.yaml", ".dockerignore"):
            shutil.copyfile(ROOT / name, self.release / name)
        model = {s: {} for s in ("bb", "bb-security", "engine", "policy")} | {"setup": {"build": {}}}
        first = host.inputs(self.release, model)
        worker = host.worker_inputs(self.release)
        (self.release / box_pin.PIN_FILE).write_text(json.dumps(dict(PIN, version="2.3.4")))
        changed = host.inputs(self.release, model)
        self.assertEqual({s for s in changed if changed[s] != first[s]}, {"bb"})
        self.assertNotEqual(worker, host.worker_inputs(self.release))

    def test_worker_and_controller_provenance_must_match_the_pin(self):
        labels = box_pin.worker_labels(PIN)
        with patch.object(host, "docker", return_value=json.dumps(labels)):
            host.check_worker_pin("image", PIN)
        for key in labels:
            with patch.object(host, "docker", return_value=json.dumps(labels | {key: "wrong"})), \
                    self.assertRaisesRegex(SystemExit, "provenance differs"):
                host.check_worker_pin("image", PIN)
        with patch.object(host, "docker", return_value=json.dumps(dict(PIN, version="0.6.1"))), \
                self.assertRaisesRegex(SystemExit, "image BB Box source differs"):
            host.check_box_image(PIN)

    def test_build_uses_allowlisted_context_and_one_final_tag(self):
        checksum = self.trust_archive()
        result = self.build("local/worker:r1")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.calls.read_text().splitlines()
        self.assertEqual(args[:-1], [
            "build", "--target", "worker", "--tag", "local/worker:r1",
            "--build-arg", f"BB_BOX_REVISION={REVISION}",
            "--build-arg", f"BB_BOX_VERSION={PIN['version']}",
            "--build-arg", f"IMAGE_SOURCES_SHA256={checksum}",
        ])
        self.assertFalse(Path(args[-1]).exists(), "temporary build context survived")
        files = {path.relative_to(self.context).as_posix()
                 for path in self.context.rglob("*") if path.is_file()}
        self.assertEqual(files, {
            "Dockerfile", "bb-box.json", "docker/Dockerfile", "docker/customize.sh", "docker/start",
            "docker/fork-hold", "proxmox-lxc/host/common.sh",
            "proxmox-lxc/template/baseline-packages.txt",
            "proxmox-lxc/template/pins.json",
            "proxmox-lxc/template/guest/apt.sh",
            "proxmox-lxc/template/guest/baseline.sh",
            "worker/candidate.json", "worker/chrome.sh", "worker/claude-bb",
            "worker/codex_guard.py", "worker/codex-requirements.toml", "worker/docker", "worker/managed-settings.json",
            "worker/apt-https.sh", "worker/link-tools.sh", "worker/fnm-node.sh", "worker/openspec-skills.sh",
            "worker/package-lock.json", "worker/package.json", "worker/start",
        })
        self.assertEqual(box_pin.read(self.context / "bb-box.json"), dict(PIN, sha256=checksum))
        pins = json.loads((self.context / "proxmox-lxc/template/pins.json").read_text())
        x64, arm64, codex = pins["tools"]
        self.assertEqual(codex, dict(name="codex", version="other"))
        for tool, platform in ((x64, "x64"), (arm64, "arm64")):
            self.assertEqual(tool["version"], "2.1.353")
            self.assertTrue(tool["url"].endswith(f"/2.1.353/linux-{platform}/claude"))
        # Anthropic's signed manifest for Claude Code 2.1.353.
        self.assertEqual({tool["arch"]: tool["sha256"] for tool in (x64, arm64)}, {
            "x86_64": "6c8bbf41f69362e84ab62bfc261cd6d191de8c8c004fe4c4a93774e4c08df399",
            "arm64": "c0a351036fc325af165946ea617f801764388bfa24adf211f778fcbcefb5b75c",
        })
        dockerfile = (self.context / "Dockerfile").read_text()
        self.assertIn("FROM ${UBUNTU} AS fetch\n", dockerfile)
        self.assertIn("FROM ${UBUNTU} AS linux\n", dockerfile)
        self.assertLess(dockerfile.index("ARG UBUNTU=ubuntu:24.04"),
                        dockerfile.index("FROM ${UBUNTU} AS fetch"))
        self.assertIn("FROM linux AS worker\n", dockerfile)
        self.assertIn('fnm-node.sh "$TARGETARCH"', dockerfile)
        root_node = next(line for line in (ROOT / "Dockerfile").read_text().splitlines()
                         if line.startswith("FROM node:24-bookworm@"))
        ca_image = root_node.removeprefix("FROM ")
        self.assertEqual(dockerfile.count(
            f"COPY --from={ca_image} /etc/ssl/certs/ca-certificates.crt "
            "/etc/ssl/certs/ca-certificates.crt\n"), 2)
        self.assertEqual(dockerfile.count(
            "RUN --mount=type=bind,source=worker/apt-https.sh,target=/mnt/apt-https.sh "
            "bash /mnt/apt-https.sh\n"), 2)
        self.assertIn("bash /mnt/apt.sh update -q", dockerfile)
        self.assertIn("bash /mnt/customize.sh linux", dockerfile)
        self.assertNotIn("--network=host", dockerfile)
        self.assertEqual(
            (self.context / "proxmox-lxc/template/guest/apt.sh").read_bytes(),
            b"#!/bin/bash\nexit 0\n")
        self.assertIn("URIs: https://gb.archive.ubuntu.com/ubuntu\n",
                      (self.context / "proxmox-lxc/template/guest/baseline.sh").read_text())
        self.assertIn("libnss3", (self.context / "proxmox-lxc/template/baseline-packages.txt").read_text())
        self.assertIn("xz-utils", (self.context / "proxmox-lxc/template/baseline-packages.txt").read_text())
        self.assertEqual((self.context / "worker/docker").read_bytes(),
                         (ROOT / "engine/docker").read_bytes())

    def test_build_rejects_claude_seed_drift(self):
        x64, arm64, codex = self.upstream_tools
        cases = (
            ("version", [x64, {**arm64, "version": "2.1.342"}, codex], "version"),
            ("version in URL", [
                x64, {**arm64, "url": "https://example.org/2.1.342/linux-arm64/claude"}, codex,
            ], "version"),
            ("missing architecture", [x64, codex], "architectures"),
            ("duplicate architecture", [x64, arm64, x64, codex], "architectures"),
        )
        for drift, tools, diagnostic in cases:
            with self.subTest(drift=drift):
                self.write_archive(tools)
                self.trust_archive()
                result = self.build("local/worker:r1")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"BB Box Claude {diagnostic} changed", result.stderr)
                self.assertFalse(self.calls.exists())

    def test_apt_https_rewrites_known_and_rejects_unknown_http(self):
        self.trust_archive()
        result = self.build("local/worker:r1")
        self.assertEqual(result.returncode, 0, result.stderr)
        apt_script = self.context / "worker/apt-https.sh"
        root = self.root / "aptroot"
        sources = root / "etc/apt/sources.list.d/ubuntu.sources"
        sources.parent.mkdir(parents=True)
        sources.write_text(
            "# keep this comment: URIs: http://commented.example/ubuntu\n"
            "URIs: http://archive.ubuntu.com/ubuntu/\n"
            "URIs: http://security.ubuntu.com/ubuntu/\n"
            "URIs: http://ports.ubuntu.com/ubuntu-ports/\n"
        )
        env = dict(os.environ, APT_HTTPS_ROOT=str(root))
        result = subprocess.run(["bash", str(apt_script)], env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        content = sources.read_text()
        self.assertIn("# keep this comment: URIs: http://commented.example/ubuntu", content)
        for host in ("archive.ubuntu.com", "security.ubuntu.com", "ports.ubuntu.com"):
            self.assertIn(f"URIs: https://{host}/", content)
        sources.write_text("URIs: http://unknown.example/ubuntu\n")
        result = subprocess.run(["bash", str(apt_script)], env=env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported HTTP source", result.stderr)

    def test_fnm_and_node_installer_is_pinned(self):
        script = (ROOT / "worker/fnm-node.sh").read_text()
        for value in (
            "fnm_version=1.39.0", "node_version=26.15.1",
            "7807664f39d39fc518da1c35ba0181e4b3267603c4b1dedeb4b5fc6ae440a224",
            "4eaff58b2c5bf30d0934027572dd0b5bbb60d2a1af309230b53662d4b1d45599",
            "382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae",
            "47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420",
            "prefix=/home/box/.npm-global",
            "globalconfig=$installation/etc/npmrc",
            "export FNM_DIR=/opt/fnm",
            "/etc/profile.d/fnm.sh",
        ):
            self.assertIn(value, script)
        self.assertIn("sha256sum --check --status", script)
        start = (ROOT / "worker/start").read_text()
        self.assertIn("runuser -u box -- /usr/local/libexec/bb-worker/link-tools.sh", start)
        links = (ROOT / "worker/link-tools.sh").read_text()
        self.assertIn("/opt/fnm/aliases/default/bin/$tool", links)
        self.assertIn("Preserving existing", links)

    def test_fnm_only_supplies_a_default_for_current_in_uninitialized_shells(self):
        # Observe the environment passed to fnm. The full VM runs the real binary.
        script = (ROOT / "worker/fnm-node.sh").read_text()
        wrapper = script.split("<<'WRAPPER'\n", 1)[1].split("\nWRAPPER\n", 1)[0]
        stub = self.root / "fnm"
        stub.write_text('#!/bin/sh\necho "$FNM_MULTISHELL_PATH"\n')
        stub.chmod(0o755)
        wrapper = wrapper.replace("/opt/fnm/bin/fnm", '"$HOME/fnm"')
        for command, active, expected in (
            ("current", None, "/opt/fnm/aliases/default"),
            ("current", "", "/opt/fnm/aliases/default"),
            ("current", "/session", "/session"),
            ("use", None, ""),
        ):
            env = {"HOME": str(self.root), "PATH": "/usr/bin:/bin"}
            if active is not None:
                env["FNM_MULTISHELL_PATH"] = active
            with self.subTest(command=command, active=active):
                result = subprocess.check_output(["sh", "-c", wrapper, "fnm", command],
                                                 env=env, text=True)
                self.assertEqual(result.strip(), expected)

    def test_build_requires_one_tag(self):
        for args in [(), ("",), ("--help",), ("first", "second")]:
            with self.subTest(args=args):
                self.assertEqual(self.build(*args).returncode, 2)
        self.assertFalse(self.calls.exists())

    def test_controller_package_and_dependencies_are_locked(self):
        lock = json.loads((ROOT / "controller/package-lock.json").read_text())["packages"]
        manifest = json.loads((ROOT / "controller/package.json").read_text())
        self.assertEqual(lock[""]["dependencies"], manifest["dependencies"])
        version = manifest["dependencies"]["bb-app"]
        self.assertEqual(host.version(ROOT), version)
        self.assertEqual(lock["node_modules/bb-app"]["version"], version)
        self.assertEqual(lock["node_modules/bb-app"]["resolved"],
                         f"https://registry.npmjs.org/bb-app/-/bb-app-{version}.tgz")
        for path, package in lock.items():
            if path and not package.get("inBundle"):
                self.assertTrue(package["integrity"].startswith("sha512-"), path)
        self.assertIn("npm ci", (ROOT / "Dockerfile").read_text())

    def test_openspec_and_transitive_packages_are_locked(self):
        lock = json.loads((ROOT / "worker/package-lock.json").read_text())["packages"]
        self.assertEqual(lock[""]["dependencies"], {"@fission-ai/openspec": "2.3.0"})
        self.assertEqual(lock["node_modules/@fission-ai/openspec"]["version"], "2.3.0")
        for path, package in lock.items():
            if path:
                self.assertTrue(package["integrity"].startswith("sha512-"), path)


if __name__ == "__main__":
    unittest.main()
