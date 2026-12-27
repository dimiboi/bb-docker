"""Exercise the startup migration with an isolated home and release fixture."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
STANDALONE = b"#!/bin/sh\necho standalone\n"
RELEASE_DIGEST = "4293cebe178a24a21f9de88ec349fa695e33ec619fbb8f16a3dd0cee92ace5cf"


@unittest.skipUnless(sys.platform == "linux", "The worker startup script uses GNU coreutils")
class OpenSpecStartupTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = scratch / "home"
        tools = home / ".local/bin"
        tools.mkdir(parents=True)
        self.openspec = tools / "openspec"
        self.backup = tools / "openspec.bbbox-legacy"
        self.managed = scratch / "openspec"
        self.managed.write_text("#!/bin/sh\necho managed\n")
        self.managed.chmod(0o755)
        skills = scratch / "skills"
        (skills / "openspec").mkdir(parents=True)
        self.env = {"HOME": str(home), "PATH": f"{tools}{os.pathsep}/usr/bin:/bin"}

        script = (ROOT / "worker/link-tools.sh").read_text()
        self.assertIn(RELEASE_DIGEST, script)
        self.script = (script.replace(RELEASE_DIGEST, hashlib.sha256(STANDALONE).hexdigest())
                       .replace("93599712", str(len(STANDALONE)))
                       .replace("/usr/local/share/openspec/skills", str(skills))
                       .replace("/usr/local/bin/openspec", str(self.managed)))

    def start_worker(self):
        subprocess.run(["/bin/bash", "-s"], input=self.script, text=True, env=self.env, check=True)

    def install_standalone(self, path):
        path.write_bytes(STANDALONE)
        path.chmod(0o755)

    def test_exact_standalone_is_preserved_and_managed_launcher_wins_after_restarts(self):
        self.install_standalone(self.openspec)
        original_inode = self.openspec.stat().st_ino
        for _ in range(2):
            self.start_worker()
            self.assertEqual(self.backup.stat().st_ino, original_inode)
            self.assertEqual(self.backup.read_bytes(), STANDALONE)
            self.assertEqual(self.openspec.readlink(), self.managed)
            result = subprocess.check_output(["/bin/sh", "-c", "openspec --version"], env=self.env)
            self.assertEqual(result, b"managed\n")

    def test_unrelated_executable_of_same_size_is_preserved(self):
        self.openspec.write_bytes(STANDALONE.replace(b"echo", b"exit"))
        self.openspec.chmod(0o755)
        before = self.openspec.read_bytes()
        self.start_worker()
        self.assertFalse(self.backup.exists())
        self.assertEqual(self.openspec.read_bytes(), before)

    def test_symlink_to_identical_binary_is_preserved(self):
        target = self.openspec.with_name("my-openspec")
        self.install_standalone(target)
        self.openspec.symlink_to(target)
        self.start_worker()
        self.assertEqual(self.openspec.readlink(), target)
        self.assertEqual(target.read_bytes(), STANDALONE)
        self.assertFalse(self.backup.exists())

    def test_existing_backup_paths_are_preserved(self):
        self.install_standalone(self.openspec)
        self.backup.write_bytes(b"my backup")
        self.start_worker()
        self.assertEqual(self.openspec.read_bytes(), STANDALONE)
        self.assertEqual(self.backup.read_bytes(), b"my backup")

        self.backup.unlink()
        self.backup.symlink_to("missing")
        self.start_worker()
        self.assertEqual(self.openspec.read_bytes(), STANDALONE)
        self.assertEqual(self.backup.readlink(), Path("missing"))

    def test_interrupted_migration_links_to_managed_launcher(self):
        self.install_standalone(self.backup)
        self.start_worker()
        self.assertEqual(self.backup.read_bytes(), STANDALONE)
        self.assertEqual(self.openspec.readlink(), self.managed)
