import ast
import base64
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.deploy import target


ROOT = Path(__file__).resolve().parents[1]


class ClientTests(unittest.TestCase):
    def test_only_clean_committed_code_crosses_ssh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/deploy.py", root / "scripts")
            shutil.copy(ROOT / ".gitignore", root)
            shutil.copy(ROOT / "scripts/ssh.py", root / "scripts")
            archive = "ARCHIVE = True\n"
            (root / "scripts/archive.py").write_text(archive)
            box = "BOX = True\n"
            (root / "scripts/box.py").write_text(box)
            host_program = "print('host script')\n"
            (root / "worker").mkdir()
            (root / "worker/codex_guard.py").write_text("guard")
            program = {"__main__.py": host_program, "scripts/archive.py": archive, "scripts/box.py": box,
                       "worker/codex_guard.py": "guard", "scripts/__init__.py": "", "worker/__init__.py": ""}
            (root / "scripts/host.py").write_text(host_program)
            (root / ".deploy.env").write_text("DEPLOY_HOST=test-host\nDEPLOY_ROOT=/srv/bb\n")
            ssh = root / "ssh"
            ssh.write_text('#!/bin/sh\nfor arg do :; done\nprintf "%s" "$arg" > command\ncat > input\n')
            ssh.chmod(0o700)
            env = dict(PATH=f"{root}:{os.environ['PATH']}", HOME=tmp, GIT_CONFIG_NOSYSTEM="1")

            def run(*cmd, success=True):
                result = subprocess.run(cmd, cwd=root, env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                return result.stdout.strip()

            def commit():
                run("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "fixture")

            run("git", "init", "-q")
            run("git", "add", ".")
            commit()
            client = [sys.executable, "scripts/deploy.py"]

            def remote(text):
                argv = shlex.split(text)
                self.assertEqual(argv[:3], ["python3", "-I", "-c"])
                self.assertEqual(argv[3], (ROOT / "scripts/ssh.py").read_text())
                with zipfile.ZipFile(io.BytesIO(base64.b64decode(argv[4]))) as bundle:
                    return {name: bundle.read(name).decode() for name in bundle.namelist()}, argv[5:]

            run(*client, "plan")
            sent, remote_args = remote((root / "command").read_text())
            self.assertEqual(sent, program)
            self.assertEqual(remote_args, ["plan", "/srv/bb", run("git", "rev-parse", "HEAD")])
            with tarfile.open(fileobj=io.BytesIO((root / "input").read_bytes())) as release:
                self.assertNotIn(".deploy.env", release.getnames())
                self.assertEqual(release.extractfile("scripts/host.py").read().decode(), host_program)
            revision = run("git", "rev-parse", "HEAD")
            (root / "command").unlink()
            (root / "input").unlink()
            run(*client, "backup", "My Reason")
            sent, remote_args = remote((root / "command").read_text())
            self.assertEqual(sent, program)
            self.assertEqual(remote_args, ["backup", "/srv/bb", revision, "my-reason"])
            self.assertEqual((root / "input").read_bytes(), b"")
            (root / "command").unlink()
            (root / "input").unlink()
            run(*client, "backup", "My Reason", "--images")
            sent, remote_args = remote((root / "command").read_text())
            self.assertEqual(sent, program)
            self.assertEqual(remote_args, ["backup", "/srv/bb", revision, "my-reason", "--images"])
            self.assertEqual((root / "input").read_bytes(), b"")
            (root / "command").unlink()
            (root / "input").unlink()
            run(*client, "plan", "--images", success=False)
            backup_id = "20261223T142500Z-manual"
            run(*client, "restore", backup_id)
            sent, remote_args = remote((root / "command").read_text())
            self.assertEqual(sent, program)
            self.assertEqual(remote_args, ["restore", "/srv/bb", revision, backup_id])
            self.assertEqual((root / "input").read_bytes(), b"")
            (root / "command").unlink()
            run(*client, "restore", "../escape", success=False)
            self.assertFalse((root / "command").exists())
            (root / "command").unlink(missing_ok=True)
            (root / "README.md").write_text("uncommitted")
            run(*client, "deploy", success=False)
            run("git", "add", "-f", ".deploy.env", "README.md")
            commit()
            run(*client, "deploy", success=False)
            self.assertFalse((root / "command").exists())

    @patch.dict(os.environ, {}, clear=True)
    def test_target_is_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".deploy.env"
            with self.assertRaises(SystemExit):
                target(path)
            path.write_text("# SSH alias\nDEPLOY_HOST=dev\nDEPLOY_ROOT=/srv/bb\n")
            self.assertEqual(target(path), ("dev", "/srv/bb"))
            for key, value in (("DEPLOY_HOST", "-oProxyCommand=foo"),
                               ("DEPLOY_HOST", "dev;hostname"),
                               ("DEPLOY_ROOT", "/"),
                               ("DEPLOY_ROOT", "/srv/../data"),
                               ("DEPLOY_ROOT", "$(pwd)")):
                with patch.dict(os.environ, {key: value}), self.assertRaises(SystemExit):
                    target(path)

    def test_private_paths_are_ignored(self):
        paths = [".deploy.env", "config/bb.env", "config/engine.env", "data/db",
                 "engine/issuer/ca.key", "engine/server/server-key.pem", "engine/.env"]
        ignored = subprocess.check_output(["git", "check-ignore", *paths], cwd=ROOT, text=True)
        self.assertEqual(ignored.splitlines(), paths)

    def test_ignore_backups_and_restore_state_but_keep_project_files_visible(self):
        private = [".deploy.env~", "config/bb.env~", ".restore-tree-abc/data/.bb/bb.db",
                   ".restore-volume-abc/home-excluded.tar", ".restore-releases-abc/releases/manifest.json",
                   ".data-restore-old-12345678/.bb/bb.db"]
        private.extend(f"saved/20261223T142500Z-manual/{name}.tar.gz" for name in
                       ("worker-home", "engine-data", "data", "config", "engine", "releases", "images"))
        private.extend(["saved/migrations/dev-box/receipt.json", "saved/migrations/dev-box/home-abc.tar",
                        "saved/migrations/dev-box/.copy-abc", "saved/home-abc.tar", "saved/.copy-abc"])
        visible = ["scripts/new.py", "openspec/changes/example/design.md",
                   ".deploy.env.example", "config/bb.env.example", "docs/.restore-example/guide.md",
                   "saved/example.tar", "docs/home-setup.md"]
        ignored = subprocess.check_output(
            ["git", "check-ignore", "--no-index", *private, *visible], cwd=ROOT, text=True)
        self.assertEqual(ignored.splitlines(), private)

    def test_syntax(self):
        for file in ("engine/docker", "security/bb-cli/claude-bb", "engine/generate.py",
                     "scripts/deploy.py", "scripts/host.py"):
            ast.parse((ROOT / file).read_text(), filename=file)
        for file in ("entrypoint.sh", "security/recover.sh", "security/loader/entrypoint.sh",
                     "engine/engine/start", "engine/engine/runc", "engine/loader/entrypoint.sh",
                     "engine/certs.sh", "worker/build.sh", "worker/fnm-node.sh"):
            subprocess.run(["bash" if file in ("engine/certs.sh", "worker/build.sh",
                                               "worker/fnm-node.sh") else "sh", "-n", file],
                           cwd=ROOT, check=True)
        for file in ("docs/box.example.json", "security/seccomp.json",
                     "security/claude-policy/candidate.json", "security/claude-policy/managed-settings.json"):
            json.loads((ROOT / file).read_text())

    def test_codex_policy(self):
        import tomllib
        policy = tomllib.loads((ROOT / "security/codex-policy/requirements.toml").read_text())
        deny = policy["permissions"]["filesystem"]["deny_read"]
        self.assertIn("/home/box/.codex/auth.json", deny)
        # Codex's Linux sandbox expands a glob by walking the tree under it.
        # Under ~/.bb-machines that walk races other agents' sandbox
        # placeholders and aborts the turn, so list exact paths only.
        self.assertEqual([path for path in deny if any(c in path for c in "*?[")], [])
        from urllib.parse import urlsplit
        url = urlsplit(json.loads((ROOT / "config/controller.json").read_text())
                       ["generalSettings"]["machineServerUrl"])
        self.assertIn(f"/home/box/.bb-machines/{url.hostname}-{url.port}/auth.json", deny)


class CodexPolicyTests(unittest.TestCase):
    def setUp(self):
        from scripts import host
        self.host = host
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.policy = self.root / host.CODEX_POLICY
        self.policy.parent.mkdir(parents=True)
        self.original = (ROOT / host.CODEX_POLICY).read_text()
        self.policy.write_text(self.original)
        self.controller = self.root / "config/controller.json"
        self.controller.parent.mkdir()
        shutil.copy(ROOT / "config/controller.json", self.controller)
        self.target = host.codex_target(self.root)
        self.live = dict(homes={self.target["endpoint"]: True}, policy=self.target["policy"], locked=True)

    def test_malformed_missing_nonliteral_or_comment_only_coverage(self):
        for text in ["[invalid", "deny_read = []", self.original.replace("deny_read", "ignored"),
                     self.original.replace('"/etc', '# "/etc'), self.original.replace('"/home/box/.bb-machines/bb.', '# "/home/box/.bb-machines/bb.'),
                     self.original.replace("127.0.0.1-38886", "*"),
                     self.original.replace("127.0.0.1-38886", "a[b]"),
                     self.original.replace("127.0.0.1-38886", "another.example-38886"),
                     self.original.replace("127.0.0.1-38886", "x/y"),
                     self.original.replace('"/etc/bb-sandbox-canary"', '123')]:
            with self.subTest(text=text), self.assertRaises(SystemExit):
                self.policy.write_text(text)
                self.host.codex_target(self.root)

    def test_url_change_needs_prior_image_coverage(self):
        self.controller.write_text(self.controller.read_text().replace("bb.local", "new.example"))
        with self.assertRaisesRegex(SystemExit, "machineServerUrl"):
            self.host.codex_target(self.root)
        self.policy.write_text(self.original.replace(
            '  "/etc', '  "/home/box/.bb-machines/new.example-38886/auth.json",\n  "/etc'))
        new = self.host.codex_target(self.root)
        with patch.object(self.host, "codex_inventory", return_value=self.live):
            with self.assertRaisesRegex(SystemExit, "before changing"):
                self.host.check_codex(new, "worker", "box", prior=self.target)
            self.live["policy"] = new["policy"]
            with self.assertRaisesRegex(SystemExit, "Missing configured"):
                self.host.check_codex(new, "worker", "box", prior=new)
            self.live["homes"][new["endpoint"]] = True
            self.host.check_codex(new, "worker", "box", prior=new)

    def test_upgrade_from_an_exact_policy_and_installed_drift(self):
        self.policy.write_text(self.original.replace(
            '  "/etc', '  "/home/box/.bb-machines/future.example-38886/auth.json",\n  "/etc'))
        old = self.host.codex_target(self.root)
        with patch.object(self.host, "codex_inventory", return_value=self.live):
            self.live["policy"] = old["policy"]
            self.host.check_codex(self.target, "worker", "box", prior=old)
            with self.assertRaisesRegex(SystemExit, "drift"):
                self.host.check_codex(self.target, "worker", "box", final=True)
            self.live["policy"] = "unrecognized"
            with self.assertRaisesRegex(SystemExit, "deployed release"):
                self.host.check_codex(self.target, "worker", "box", prior=old)

    def test_extra_home_missing_identity_or_unlocked_root(self):
        with patch.object(self.host, "codex_inventory", return_value=self.live):
            self.host.check_codex(self.target, "worker", "box", final=True)
            self.live["homes"]["other-1234"] = False
            with self.assertRaisesRegex(SystemExit, "existing BB machine"):
                self.host.check_codex(self.target, "worker", "box")
            del self.live["homes"]["other-1234"]
            self.live["locked"] = False
            with self.assertRaisesRegex(SystemExit, "writable"):
                self.host.check_codex(self.target, "worker", "box", final=True)
            self.live["homes"].clear()
            with self.assertRaisesRegex(SystemExit, "Missing configured"):
                self.host.check_codex(self.target, "worker", "box", final=True)

    def test_home_metadata_only(self):
        from worker.codex_guard import inventory
        root = self.root / "machines"
        folder = root / "example-123"
        folder.mkdir(parents=True)
        credential = folder / "auth.json"
        credential.touch(mode=0)
        with patch.object(Path, "open", side_effect=AssertionError):
            self.assertEqual(inventory(root)[0], {"example-123": True})
        credential.unlink()
        credential.symlink_to("missing")
        with self.assertRaises(SystemExit):
            inventory(root)
        credential.unlink()
        (folder / "auth.json.partial.tmp").touch()
        with self.assertRaises(SystemExit):
            inventory(root)
        (folder / "auth.json.partial.tmp").unlink()
        for path in (root / "alias", self.root / "linked-root"):
            path.symlink_to(folder)
            with self.assertRaises(SystemExit):
                inventory(root if path.parent == root else path)
            path.unlink()
        (root / ".set-aside").mkdir()
        with self.assertRaises(SystemExit):
            inventory(root)

    def test_stopped_worker_uses_read_only_volume(self):
        image = "sha256:" + "a" * 64
        item = {"State": {"Running": False, "Status": "exited"}, "Image": image,
                "Mounts": [{"Destination": "/home/box", "Type": "volume", "Name": "bbbox-example-home"}]}
        with patch.object(self.host, "inspect", return_value=item), patch.object(
                self.host, "docker", return_value=json.dumps(self.live)) as docker, patch.object(
                self.host.subprocess, "run", return_value=self.policy_archive(self.original)) as copy:
            self.host.check_codex(self.target, "worker", "example", replacement_image=image)
            args = docker.call_args.args
            self.assertIn("type=volume,source=bbbox-example-home,target=/home/box,volume-nocopy,readonly", args)
            self.assertIn("--read-only", args)
            self.assertEqual(args[-3:], ("-I", "-", "inspect"))
            self.assertEqual(docker.call_args.kwargs["input_bytes"], (ROOT / "worker/codex_guard.py").read_bytes())
            self.assertNotIn("exec", args)
            self.assertEqual(copy.call_args.args[0],
                             ["docker", "cp", "worker:/etc/codex/requirements.toml", "-"])
            self.assertEqual(copy.call_args.kwargs["stderr"], subprocess.DEVNULL)

            copy.return_value = self.policy_archive(self.original + "\n# changed in container\n")
            with patch("sys.stdout", new=io.StringIO()), self.assertRaisesRegex(SystemExit, "policy drift"):
                self.host.check_codex(self.target, "worker", "example", replacement_image=image)
            copy.side_effect = subprocess.CalledProcessError(1, "docker cp", stderr=b"private fixture")
            with self.assertRaisesRegex(SystemExit, r"^Cannot verify Codex policy or BB machine homes\."):
                self.host.check_codex(self.target, "worker", "example", replacement_image=image)

    def test_stopped_worker_without_policy_can_be_replaced(self):
        image = "sha256:" + "a" * 64
        item = {"State": {"Running": False, "Status": "exited"}, "Image": image, "Mounts": []}
        with patch.object(self.host, "inspect", return_value=item), patch.object(
                self.host, "docker", return_value=json.dumps(self.live)) as docker, patch.object(
                self.host.subprocess, "run") as copy:
            item["Mounts"] = [{"Destination": "/home/box", "Type": "volume", "Name": "bbbox-example-home"}]
            self.host.check_codex(self.target, "worker", "example", replacement_image="sha256:" + "b" * 64)
            self.assertEqual([call.args[0] for call in docker.call_args_list], ["volume", "run"])
            copy.assert_not_called()

    def test_restore_refuses_stopped_policy_drift_before_compose(self):
        image = "sha256:" + "a" * 64
        item = {"State": {"Running": False, "Status": "exited"}, "Image": image, "Mounts": []}
        revision = "a" * 40
        release = self.root / "releases" / revision
        (release / "config").mkdir(parents=True)
        shutil.copyfile(self.controller, release / "config/controller.json")
        (release / self.host.CODEX_POLICY).parent.mkdir(parents=True)
        (release / self.host.CODEX_POLICY).write_text(self.original)
        (release / "docker-compose.yaml").touch()
        metadata = release.with_suffix(".json")
        metadata.write_text(json.dumps({
            "archive": self.host.digest(self.host.files(release)),
            "bbBoxSource": {"origin": self.host.managed_box.REPO, "commit": self.host.managed_box.PIN},
        }))
        metadata.chmod(0o600)
        manifest = {"releases": {"current": revision},
                    "worker": {"present": True, "box": "example", "image": image}}
        with patch.object(self.host, "environment", return_value={}), patch.object(
                self.host, "inspect", return_value=item), patch.object(
                self.host, "docker", return_value=json.dumps(self.live)) as docker, patch.object(
                self.host.subprocess, "run", return_value=self.policy_archive("changed")), patch(
                "sys.stdout", new=io.StringIO()), self.assertRaisesRegex(SystemExit, "policy drift"):
            self.host._restore_release_containers(self.root, manifest, {"container": "c" * 64})
        self.assertEqual([call.args[0] for call in docker.call_args_list], ["volume", "run"])

    @staticmethod
    def policy_archive(policy):
        raw = policy.encode()
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            member = tarfile.TarInfo("requirements.toml")
            member.mode = 0o644
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=stream.getvalue())
