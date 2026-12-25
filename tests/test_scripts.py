"""Regression checks for scripts hidden inside another language."""
from pathlib import Path
import unittest

from scripts.check_scripts import additions


ROOT = Path(__file__).resolve().parents[1]


class ScriptBoundaryTests(unittest.TestCase):
    def test_python_wrappers_and_assigned_scripts(self):
        for name in ("codex-denials.sh", "check-codex.sh", "fixtures/migration-build.sh",
                     "fixtures/migration.Dockerfile", "fixtures/after_receipt.py"):
            script = (ROOT / "vm" / name).read_text()
            for source in (f"probe = {script!r}", f"self.ssh({script!r})", f"fixture(path, {script!r})"):
                with self.subTest(name=name):
                    self.assertEqual(list(additions(Path("vm/run.py"), "", source)), [1])

    def test_existing_scripts_may_move_but_new_logic_requires_extraction(self):
        path = Path("build.sh")
        script = (ROOT / "vm/fixtures/migration.Dockerfile").read_text()
        old = f"docker build - <<'END'\n{script}END\n"
        self.assertEqual(list(additions(path, old, "# comment\n" + old)), [])
        self.assertEqual(list(additions(path, old, old.replace("COPY", "ADD"))), [1])
        self.assertEqual(list(additions(path, "", "python3 -c 'import sys\nprint(sys.version)'")), [1])

    def test_allows_documentation_data_and_short_commands(self):
        doc = (ROOT / "vm/codex-denials.sh").read_text()
        source = f'{doc!r}\nconfig = "{{\\n  }}"\nssh("docker ps")'
        self.assertEqual(list(additions(Path("vm/run.py"), "", source)), [])
        self.assertEqual(list(additions(Path("build.sh"), "", 'read -r name <<<"$value"')), [])
