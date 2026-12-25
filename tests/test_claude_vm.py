"""Offline checks for the Claude Goal protocol and VM acceptance conditions."""
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from vm.check_claude import verify_turn
from vm.fixtures import claude_probe, claude_responder


def item(kind, **fields):
    return {"type": "item/completed", "data": {"item": {"type": kind, **fields}}}


class ClaudeGoalTests(unittest.TestCase):
    def test_only_the_mutual_tls_engine_uses_end_to_end_tls(self):
        path = Path(__file__).resolve().parents[1] / "security/claude-policy/candidate.json"
        sandbox = json.loads(path.read_text())["sandbox"]
        self.assertEqual(sandbox["network"]["tlsTerminate"]["excludeDomains"], ["bb-engine"])
        self.assertEqual(sandbox["network"]["allowedDomains"], ["api.github.com"])
        rule, = sandbox["credentials"]["files"]
        self.assertEqual(rule["mode"], "mask")
        self.assertEqual(rule["injectHosts"], ["api.github.com"])

    def test_native_goals_remain_available(self):
        path = Path(__file__).resolve().parents[1] / "security/claude-policy"
        for name in ("managed-settings.json", "candidate.json"):
            policy = json.loads((path / name).read_text())
            self.assertFalse(policy.get("allowManagedHooksOnly"))
            self.assertFalse(policy.get("disableAllHooks"))

    def test_docker_failure_stops_probe_without_relaying_diagnostics(self):
        error = subprocess.CompletedProcess(["docker"], 1, stderr=b"x509: synthetic private details")
        with patch.object(claude_probe.subprocess, "run", return_value=error) as run, patch.dict(
                os.environ, BB_THREAD_ID="thr_test"), patch("sys.stdin", io.StringIO(
                    '{"thread":{"id":"thr_test"}}')), patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertEqual(claude_probe.probe(True), "missing-engine-tls")
        run.assert_called_once()

    def test_rejection_executes_git_once_and_returns_one_blocker(self):
        calls = []
        run = subprocess.run

        def execute(args, **kwargs):
            calls.append(args)
            if args[0] == "docker":
                return subprocess.CompletedProcess(args, 0, stdout=b"rootless")
            return run(args, **kwargs)

        with patch.object(claude_probe.subprocess, "run", execute), patch.dict(
                os.environ, BB_THREAD_ID="thr_test"), patch("sys.stdin", io.StringIO(
                    '{"thread":{"id":"thr_test"}}')), patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertEqual(claude_probe.probe(True), "blocked-thr_test")
        self.assertEqual(len([args for args in calls if "push" in args]), 1)
        self.assertFalse(any("merge" in args or "deploy" in args for args in calls))

    def test_goal_requires_one_report_and_one_operation_in_same_thread(self):
        result = item("agentMessage", text="blocked-thr_test")
        command = item("commandExecution")
        events = [item("agentMessage", text="Goal set: fixture-blocked"), command, result,
                  {"type": "turn/completed", "data": {"status": "completed", "providerThreadId": "session"}}]
        self.assertEqual(verify_turn(events, "thr_test", "blocked"), "session")
        for extra in (result, command, events[-1]):
            with self.assertRaises(SystemExit):
                verify_turn(events + [extra], "thr_test", "blocked")
        with self.assertRaises(SystemExit):
            verify_turn(events, "thr_other", "blocked")

    def test_responder_tracks_latest_turn_and_goal(self):
        messages = [{"role": "user", "content": "fixture-blocked"}]
        self.assertEqual(claude_responder.reply(messages), ("tool_use", "blocked"))
        messages.append({"role": "user", "content": [{"type": "tool_result", "content": "blocked-thr_one"}]})
        self.assertEqual(claude_responder.reply(messages), ("text", "blocked-thr_one"))
        report = {"role": "assistant", "content": "blocked-thr_one"}
        self.assertTrue(json.loads(claude_responder.goal_verdict(messages + [report]))["ok"])
        with self.assertRaises(ValueError):
            claude_responder.goal_verdict(messages + [report, report])
        messages.append({"role": "user", "content": "fixture-resumed"})
        self.assertEqual(claude_responder.reply(messages), ("tool_use", "resumed"))
