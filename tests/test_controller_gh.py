"""Offline checks for the controller's GitHub CLI install and login-file writer."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import unittest

from scripts import host

ROOT = Path(__file__).resolve().parents[1]
# From https://github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_checksums.txt,
# the same digests that the pinned BB Box release uses for its worker image.
OFFICIAL = {
    "amd64": "1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d",
    "arm64": "b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024",
}


class InstallTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.bin = self.root / "stub"
        self.target = self.root / "target"
        self.bin.mkdir()
        self.target.mkdir()
        self.archive = self.root / "release.tar.gz"
        self.script = (ROOT / "controller/install-gh.sh").read_text()
        self.arch = "amd64"
        self.stub("dpkg", 'echo "$ARCH"')
        self.stub("curl", 'while [ "$#" -gt 0 ]; do case "$1" in -o) shift; out=$1 ;; http*) echo "$1" >>"$URLS" ;; esac; shift; done\ncp "$ARCHIVE" "$out"')
        self.urls = self.root / "urls"
        if subprocess.run("sha256sum --check --status </dev/null", shell=True, capture_output=True).returncode:  # macOS lacks GNU
            self.stub("sha256sum", "exec shasum -a 256 --check --status")

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    def make_archive(self, content):
        source = self.root / "gh_2.106.1_linux_amd64"
        (source / "bin").mkdir(parents=True, exist_ok=True)
        (source / "bin/gh").write_text(content)
        with tarfile.open(self.archive, "w:gz") as archive:
            archive.add(source, arcname=source.name)

    def run_script(self, script=None):
        path = self.root / "install-gh.sh"
        path.write_text(script or self.script)
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", ARCH=self.arch,
                   ARCHIVE=str(self.archive), URLS=str(self.urls))
        return subprocess.run(["sh", str(path), str(self.target)], env=env, capture_output=True, text=True)

    def test_pin_matches_the_official_checksums_for_both_architectures(self):
        self.assertIn("version=2.106.1", self.script)
        for arch, digest in OFFICIAL.items():
            self.assertIn(f"{arch}) arch={arch}; sha256={digest} ;;", self.script)

    def test_a_corrupt_archive_fails_and_installs_nothing(self):
        self.make_archive("#!/bin/sh\necho tampered\n")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.target.iterdir()), [])

    def test_a_verified_archive_installs_the_executable_from_the_pinned_url(self):
        self.make_archive("#!/bin/sh\necho ok\n")
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        script = self.script.replace(OFFICIAL["amd64"], digest)
        self.assertNotEqual(script, self.script)
        result = self.run_script(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.target / "gh"
        self.assertEqual(stat.S_IMODE(installed.stat().st_mode), 0o755)
        self.assertEqual(installed.read_text(), "#!/bin/sh\necho ok\n")
        self.assertEqual(self.urls.read_text().split(), [
            "https://github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_linux_amd64.tar.gz"])

    def test_an_unsupported_architecture_fails(self):
        self.arch = "s390x"
        self.make_archive("x")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported GitHub CLI architecture", result.stderr)

    def test_image_installs_the_cli_and_the_writer_and_digests_cover_them(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn("source=controller/install-gh.sh", dockerfile)
        self.assertIn("COPY --chmod=755 controller/write-gh-hosts /usr/local/bin/write-gh-hosts", dockerfile)
        ignore = (ROOT / ".dockerignore").read_text().split()
        self.assertIn("!controller/install-gh.sh", ignore)
        self.assertIn("!controller/write-gh-hosts", ignore)
        model = {"bb": {}, "setup": {"build": {}}}
        for name in ("install-gh.sh", "write-gh-hosts"):
            with tempfile.TemporaryDirectory() as temporary:
                release = Path(temporary)
                (release / "controller").mkdir()
                (release / "controller" / name).write_text("one")
                first = host.inputs(release, model)["bb"]
                (release / "controller" / name).write_text("two")
                self.assertNotEqual(host.inputs(release, model)["bb"], first, name)


class WriterTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.directory = self.home / ".config/gh"

    def write(self, content):
        return subprocess.run(["sh", str(ROOT / "controller/write-gh-hosts")], input=content, text=True,
                              env=dict(os.environ, HOME=str(self.home)), capture_output=True)

    def modes(self):
        return (stat.S_IMODE(self.directory.stat().st_mode),
                stat.S_IMODE((self.directory / "hosts.yml").stat().st_mode))

    def test_first_write_creates_the_private_directory_and_file(self):
        result = self.write("first\n")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual((self.directory / "hosts.yml").read_text(), "first\n")
        self.assertEqual(self.modes(), (0o700, 0o600))

    def test_a_repeat_write_replaces_the_file_atomically_and_leaves_no_temporary(self):
        self.write("first\n")
        before = (self.directory / "hosts.yml").stat().st_ino
        self.assertEqual(self.write("second\n").returncode, 0)
        self.assertEqual((self.directory / "hosts.yml").read_text(), "second\n")
        self.assertNotEqual((self.directory / "hosts.yml").stat().st_ino, before)
        self.assertEqual([p.name for p in self.directory.iterdir()], ["hosts.yml"])
        self.assertEqual(self.modes(), (0o700, 0o600))


if __name__ == "__main__":
    unittest.main()
