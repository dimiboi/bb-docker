"""The login mirror must never fail a deployment or print a token when Docker hangs."""

import subprocess
import unittest
from unittest.mock import patch

from scripts import github_login

TOKEN = "gho_synthetic-timeout-" + "a" * 20


def hang(*args, **kwargs):
    raise subprocess.TimeoutExpired(args[0], 60)


class TimeoutTests(unittest.TestCase):
    def test_a_hung_docker_call_is_an_error_that_leaves_out_later_arguments(self):
        with patch.object(subprocess, "run", side_effect=hang), self.assertRaises(RuntimeError) as caught:
            github_login.run("docker", "exec", "-u", "box", "worker", "gh", "auth", "token", TOKEN)
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_a_hung_worker_read_or_controller_call_leaves_the_controller_unknown(self):
        with patch.object(subprocess, "run", side_effect=hang):
            self.assertEqual(github_login.login("worker"), ("unknown", None))
            self.assertEqual(github_login.controller_login("worker", apply=True), "unknown")

    def test_a_hang_in_the_write_is_unknown_and_not_a_removal(self):
        def run(*args, **kwargs):
            command = args[0]
            if "inspect" in command:
                return subprocess.CompletedProcess(command, 0, b'[{"State": {"Running": true}}]', b"")
            if "gh" in command:
                return subprocess.CompletedProcess(command, 0, TOKEN.encode() + b"\n", b"")
            if "sh" in command and "-c" in command:
                return subprocess.CompletedProcess(command, 0, b"absent\n", b"")
            if "cat" in command:
                return subprocess.CompletedProcess(command, 0, b"oauth_token: " + TOKEN.encode() + b"\n", b"")
            hang(command)
        with patch.object(subprocess, "run", side_effect=run):
            self.assertEqual(github_login.controller_login("worker", apply=True), "unknown")


class ControllerReadTests(unittest.TestCase):
    """A failed read of the controller's file is unknown. Only a file that is really absent is missing."""

    def run_mirror(self, *, read, apply=True, signed_out=True):
        calls = []

        def run(*args, **kwargs):
            command = args[0]
            calls.append(command)
            if "inspect" in command:
                return subprocess.CompletedProcess(command, 0, b'[{"State": {"Running": true}}]', b"")
            if "gh" in command:
                if signed_out:
                    return subprocess.CompletedProcess(command, 1, b"", b"no oauth token found for github.com")
                return subprocess.CompletedProcess(command, 0, TOKEN.encode() + b"\n", b"")
            if "-c" in command and "sh" in command:
                return read
            return subprocess.CompletedProcess(command, 0, b"", b"")
        with patch.object(subprocess, "run", side_effect=run):
            result = github_login.controller_login("worker", apply)
        return result, calls

    def test_a_failed_read_while_signed_out_is_unknown_and_removes_nothing(self):
        failures = [subprocess.CompletedProcess([], 1, b"", b"Error response from daemon: restarting"),
                    subprocess.CompletedProcess([], 126, b"", b""),
                    subprocess.CompletedProcess([], 0, b"", b""),
                    subprocess.CompletedProcess([], 0, b"garbage\n", b"")]
        for read in failures:
            for apply in (True, False):
                with self.subTest(status=read.returncode, out=read.stdout, apply=apply):
                    result, calls = self.run_mirror(read=read, apply=apply)
                    self.assertEqual(result, "unknown")
                    self.assertFalse([c for c in calls if "rm" in c or "write-gh-hosts" in c[-1]])

    def test_a_failed_read_with_a_login_is_unknown_and_writes_nothing(self):
        read = subprocess.CompletedProcess([], 1, b"", b"Error response from daemon")
        for apply in (True, False):
            result, calls = self.run_mirror(read=read, apply=apply, signed_out=False)
            self.assertEqual(result, "unknown")
            self.assertFalse([c for c in calls if "write-gh-hosts" in c[-1] or "rm" in c])

    def test_control_a_really_missing_file_is_missing_login_when_signed_out(self):
        result, calls = self.run_mirror(read=subprocess.CompletedProcess([], 0, b"absent\n", b""))
        self.assertEqual(result, "missing login")
        self.assertFalse([c for c in calls if "rm" in c])  # nothing to remove

    def test_control_an_existing_file_is_removed_only_when_signed_out_and_applying(self):
        digest = b"a" * 64 + b"  /home/node/.config/gh/hosts.yml\n"
        read = subprocess.CompletedProcess([], 0, digest, b"")
        result, calls = self.run_mirror(read=read, apply=False)
        self.assertEqual(result, "differs")
        self.assertFalse([c for c in calls if "rm" in c])
        result, calls = self.run_mirror(read=read)
        self.assertEqual(result, "missing login")
        self.assertTrue([c for c in calls if "rm" in c])


if __name__ == "__main__":
    unittest.main()
