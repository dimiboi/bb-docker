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
            if "sha256sum" in command:
                return subprocess.CompletedProcess(command, 1, b"", b"")
            if "cat" in command:
                return subprocess.CompletedProcess(command, 0, b"oauth_token: " + TOKEN.encode() + b"\n", b"")
            hang(command)
        with patch.object(subprocess, "run", side_effect=run):
            self.assertEqual(github_login.controller_login("worker", apply=True), "unknown")


if __name__ == "__main__":
    unittest.main()
