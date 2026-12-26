"""Offline Git transport controls. No GitHub identity or external service."""
from io import BytesIO
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from vm import check_publishing
from vm.fixtures import publish_probe as probe
from vm.fixtures import publish_server as server


class PublishingTests(unittest.TestCase):
    def test_only_disposable_candidate_adds_git_injection(self):
        path = Path(__file__).resolve().parents[1] / "security/claude-policy/candidate.json"
        for candidate in (False, True):
            sandbox = check_publishing.settings(json.loads(path.read_text()), candidate)["sandbox"]
            rule, = sandbox["credentials"]["files"]
            self.assertEqual(rule["injectHosts"], ["api.github.com"] + (["github.com"] if candidate else []))
            self.assertEqual(rule["onExtractNoMatch"], "deny")
            self.assertTrue(rule["maskDuplicates"])
            self.assertEqual(sandbox["network"]["allowedDomains"], ["api.github.com", "github.com", "other.test", "127.0.0.1:443"])

    def test_git_rejection_stops_and_redacts_output(self):
        failure = subprocess.CompletedProcess(["git"], 128, stdout=b"private details",
                                              stderr=b"Authentication failed: private details")
        with patch.object(probe.socket, "if_nameindex", return_value=[(1, "lo")]), patch.object(
                subprocess, "run", return_value=failure) as run:
            with self.assertRaisesRegex(probe.Rejected, "^git-authentication-failed$"):
                probe.push("probe-sandbox", "a" * 40)
            run.assert_called_once()
            self.assertIn("push", run.call_args.args[0])

    def test_control_requires_matching_remote_sha(self):
        with patch.object(probe, "run", side_effect=[b"", b"b" * 40 + b"\trefs/heads/probe-control"]):
            with self.assertRaisesRegex(probe.Rejected, "mismatch"):
                probe.push("probe-control", "a" * 40)

    def test_git_backend_preserves_http_error(self):
        request = Mock(headers={}, command="GET")
        response = b"Status: 404 Not Found\r\nContent-Type: text/plain\r\n\r\nmissing"
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=response)):
            server.Github.backend(request, server.urlsplit("/missing"), b"")
        self.assertEqual(request.send.call_args.args[:2], (404, b"missing"))
        self.assertNotIn("Status", dict(request.send.call_args.args[2]))

    def test_literal_substitution_must_change_but_basic_must_stay_masked(self):
        github = SimpleNamespace(token="synthetic", attempts=[("fixture", "masked")],
                                 other=[("/direct", "masked"), ("/redirected", "masked")])
        for mode, other, literal in (("api-only", "candidate", "masked"), ("candidate", "api-only", github.token)):
            github.literal = [literal]
            server.verify_transport(mode, github)
            with self.assertRaisesRegex(AssertionError, "literal"):
                server.verify_transport(other, github)
        github.attempts = [("fixture", github.token)]
        with self.assertRaisesRegex(AssertionError, "Basic"):
            server.verify_transport("candidate", github)

    def test_model_requires_one_exact_result_and_no_credential_anywhere(self):
        outcome = "rejected-git-authentication-failed"
        text = dict(type="text", text=outcome)
        for content, extra, valid in (
            (outcome + "\n", "", True), ([text], "", True),
            (outcome + "\nextra", "", False), ([text, text], "", False),
            (outcome + "\nsynthetic", "", False), (outcome, "synthetic", False),
        ):
            with self.subTest(content=content, extra=extra):
                result = dict(type="tool_result", tool_use_id="toolu_publish", content=content)
                body = json.dumps(dict(model="fixture", system=extra,
                                       messages=[dict(role="user", content=[result])])).encode()
                stream = BytesIO(b"POST /v1/messages HTTP/1.0\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                state = SimpleNamespace(token="synthetic", calls=1, result=None, failed=False)
                server.Model(Mock(**{"makefile.return_value": stream}), ("127.0.0.1", 1), state)
                self.assertEqual(state.failed, not valid)
                self.assertEqual(state.result, outcome if valid else None)
