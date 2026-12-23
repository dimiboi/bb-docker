import ast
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

from scripts.deploy import target


ROOT = Path(__file__).resolve().parents[1]


class ClientTests(unittest.TestCase):
    def test_only_clean_committed_code_crosses_ssh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/deploy.py", root / "scripts")
            shutil.copy(ROOT / ".gitignore", root)
            program = "print('host script')\n"
            (root / "scripts/host.py").write_text(program)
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
            run(*client, "plan")
            self.assertEqual(shlex.split((root / "command").read_text()),
                             ["python3", "-c", program, "plan", "/srv/bb", run("git", "rev-parse", "HEAD")])
            with tarfile.open(fileobj=io.BytesIO((root / "input").read_bytes())) as release:
                self.assertNotIn(".deploy.env", release.getnames())
                self.assertEqual(release.extractfile("scripts/host.py").read().decode(), program)
            (root / "command").unlink()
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

    def test_syntax(self):
        for file in ("engine/docker", "security/bb-cli/claude-bb", "engine/generate.py",
                     "scripts/deploy.py", "scripts/host.py"):
            ast.parse((ROOT / file).read_text(), filename=file)
        for file in ("entrypoint.sh", "security/recover.sh", "security/loader/entrypoint.sh",
                     "engine/engine/start", "engine/engine/runc", "engine/loader/entrypoint.sh",
                     "engine/certs.sh", "scripts/openspec.sh"):
            subprocess.run(["bash" if file in ("engine/certs.sh", "scripts/openspec.sh") else "sh", "-n", file],
                           cwd=ROOT, check=True)
        for file in ("docs/box.example.json", "security/seccomp.json",
                     "security/claude-policy/candidate.json", "security/claude-policy/managed-settings.json"):
            json.loads((ROOT / file).read_text())

    def test_codex_policy(self):
        import tomllib
        policy = tomllib.loads((ROOT / "security/codex-policy/requirements.toml").read_text())
        self.assertIn("/home/box/.codex/auth.json", policy["permissions"]["filesystem"]["deny_read"])
