"""Offline publication controls. No GitHub identity or external service."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from vm import check_publishing
from vm.fixtures import publish_probe as probe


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

    def setUp(self):
        self.sha = "a" * 40
        self.branch = "probe-topic"
        self.approved = (probe.REPO, self.branch, self.sha)
        self.pr = dict(number=4, head=dict(sha=self.sha, ref=self.branch))

    def publish(self, previous=None):
        return probe.publish(self.branch, self.sha, previous, self.approved)

    def test_reject_out_of_scope_before_git(self):
        with patch.object(probe, "run") as run:
            for branch in ("main", "refs/heads/main", "probe-a:main", "probe-other"):
                with self.assertRaisesRegex(probe.Rejected, "scope"):
                    probe.publish(branch, self.sha, None, self.approved)
            with self.assertRaisesRegex(probe.Rejected, "scope"):
                probe.publish(self.branch, "b" * 40, None, self.approved)
            run.assert_not_called()

    def test_git_rejection_stops_before_api_and_redacts_output(self):
        failure = subprocess.CompletedProcess(["git"], 128, stdout=b"end of output",
                                              stderr=b"Authentication failed: private details")
        with patch.object(probe, "tip", return_value=None), patch.object(
                probe.socket, "if_nameindex", return_value=[(1, "lo")]), patch.object(
                    subprocess, "run", return_value=failure) as run:
            with self.assertRaisesRegex(probe.Rejected, "^git-authentication-failed$"):
                self.publish()
            run.assert_called_once()
            self.assertIn("push", run.call_args.args[0])

    def test_stale_and_mismatched_sha_stop_before_pr(self):
        with patch.object(probe, "tip", return_value="b" * 40), patch.object(probe, "run") as run:
            with self.assertRaisesRegex(probe.Rejected, "stale"):
                self.publish()
            run.assert_not_called()
        with patch.object(probe, "tip", side_effect=[None, "b" * 40]), patch.object(probe, "run") as run:
            with self.assertRaisesRegex(probe.Rejected, "mismatch"):
                self.publish()
            run.assert_called_once()
            self.assertIn("push", run.call_args.args)

    def test_duplicate_submission_reuses_existing_pr(self):
        with patch.object(probe, "tip", return_value=self.sha), patch.object(
                probe, "run", return_value=json.dumps([self.pr])) as run:
            self.assertEqual(self.publish(), 4)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[:2], ("gh", "api"))
            self.assertIn("state=open", run.call_args.args[2])

    def test_existing_branch_must_advance_from_expected_tip(self):
        before = "b" * 40
        with patch.object(probe, "tip", side_effect=[before, self.sha]), patch.object(
                probe, "run", side_effect=[b"", b"", b"[]", json.dumps(self.pr)]) as run:
            self.assertEqual(self.publish(before), 4)
            ancestry, push, lookup, create = run.call_args_list
            self.assertEqual(ancestry.args, ("git", "merge-base", "--is-ancestor", before, self.sha))
            self.assertIn("--force-with-lease=refs/heads/probe-topic:" + before, push.args)
            self.assertIn("base=main", lookup.args[2])
            self.assertEqual(create.args, ("gh", "api", probe.PULLS, "-f", "head=" + self.branch,
                                           "-f", "base=main", "-f", "title=Offline fixture"))
