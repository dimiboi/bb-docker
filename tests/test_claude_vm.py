"""Offline checks for the Claude Goal protocol and VM acceptance conditions."""
from contextlib import closing
import hashlib
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from vm.check_claude import verify_turn
from vm.fixtures import claude_probe, claude_responder


def item(kind, **fields):
    return {"type": "item/completed", "data": {"item": {"type": kind, **fields}}}


GOAL = "fixture-blocked ends after one rejected local push and one blocker report. Do not retry."
BLOCKER = "blocked-thr_test"
VERIFIED = "verified-thr_test"
EVALUATOR = {"format": {"schema": {"properties": {"ok": {}, "reason": {}}}}}


def message(content, role="user"):
    return {"role": role, "content": content}


def text(value):
    return {"type": "text", "text": value}


def result(value, phase="blocked", **fields):
    return {"type": "tool_result", "tool_use_id": "toolu_" + phase, "content": value, **fields}


def goal_prompt():
    return message([
        text("<system-reminder>SDK context</system-reminder>"),
        text(f"<command-name>/goal</command-name>\n<command-args>{GOAL}</command-args>\n"),
        text(f"<local-command-stdout>Goal set: {GOAL}</local-command-stdout>"),
    ])


def goal_transcript():
    return [
        goal_prompt(),
        message([{"type": "tool_use", "id": "toolu_blocked", "name": "Bash"}], "assistant"),
        message([result([text(BLOCKER + "\n")])]),
        message([dict(text(BLOCKER), cache_control={"type": "ephemeral"})], "assistant"),
    ]


def evaluator_prompt(condition=GOAL):
    return message([text(f"Judge the transcript.\n\nCondition: {condition}\n\n"
                         f'ARGUMENTS: {{"last_assistant_message":"{BLOCKER}"}}')])


class EngineExampleTests(unittest.TestCase):
    def test_compose_setup_and_cleanup_require_verified_rootless_engine(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "docs/engine-test/run.sh"
        fingerprint = hashlib.sha256(b"synthetic-engine").hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp) / "docker"
            shutil.copyfile(root / "tests/fixtures/engine-docker.sh", docker)
            docker.chmod(0o700)

            def run(*args, observed=" synthetic-engine\n", status="0"):
                env = dict(PATH=f"{tmp}:{os.environ['PATH']}", TMPDIR=tmp, OBSERVED=observed, STATUS=status,
                           COMPOSE_FILE=str(root / "docker-compose.yaml"))
                return subprocess.run(["sh", "-x", script, *args], env=env, capture_output=True, text=True)

            for result in (run(), run(" "), run(fingerprint, status="1"),
                           run(fingerprint, observed=" \n"), run(fingerprint, observed="another-engine")):
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("mktemp", result.stderr)
                self.assertNotIn("trap ", result.stderr)
                self.assertNotIn("docker compose", result.stderr)
            result = run(fingerprint)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["up", "run", "exec", "down"])
            self.assertEqual(list(Path(tmp).iterdir()), [docker])


class ClaudeGoalTests(unittest.TestCase):
    def test_relay_enables_server_verification_with_dev_engine_certificates(self):
        launcher = Path(__file__).resolve().parents[1] / "engine/docker"
        env = {"DOCKER_CONFIG": "/config", "HTTPS_PROXY": "http://127.0.0.1:8080", "BUILDX_CONFIG": "/buildx"}
        with (patch.dict(os.environ, env, clear=True), patch("os.getuid", return_value=1000),
              patch("os.path.isdir", return_value=True), patch("os.access", return_value=False),
              patch("os.execv", side_effect=AssertionError("relay bypassed")),
              patch("socketserver.ThreadingTCPServer") as server, patch("threading.Thread"),
              patch("sys.argv", [str(launcher), "info"]),
              patch.object(subprocess, "check_output", side_effect=[b"dev-engine\n", "/context/tls\n"]) as query,
              patch.object(subprocess, "call", return_value=0) as docker):
            server.return_value.__enter__.return_value.server_address = ("127.0.0.1", 12345)
            with self.assertRaises(SystemExit) as exit_status:
                runpy.run_path(str(launcher))
            self.assertEqual(exit_status.exception.code, 0)
            self.assertEqual(query.call_args.args[0][1:4], ["context", "inspect", "dev-engine"])
            docker.assert_called_once_with(["/usr/bin/docker", "info"])
            self.assertEqual(os.environ["DOCKER_HOST"], "tcp://127.0.0.1:12345")
            self.assertEqual(os.environ["DOCKER_TLS_VERIFY"], "1")
            self.assertEqual(os.environ["DOCKER_CERT_PATH"], "/context/tls/docker")

    def test_only_the_mutual_tls_engine_uses_end_to_end_tls(self):
        path = Path(__file__).resolve().parents[1] / "security/claude-policy/candidate.json"
        sandbox = json.loads(path.read_text())["sandbox"]
        self.assertEqual(sandbox["network"]["tlsTerminate"]["excludeDomains"], ["bb-engine"])
        self.assertEqual(sandbox["network"]["allowedDomains"], ["github.com", "api.github.com"])

    def test_the_github_login_is_readable_so_gh_and_the_git_helper_work(self):
        path = Path(__file__).resolve().parents[1] / "security/claude-policy"
        for name in ("managed-settings.json", "candidate.json"):
            policy = json.loads((path / name).read_text())
            self.assertNotIn("credentials", policy.get("sandbox", {}), name)
            every_rule = json.dumps(policy)
            self.assertNotIn(".config/gh", every_rule, name)

    def test_native_goals_remain_available(self):
        path = Path(__file__).resolve().parents[1] / "security/claude-policy"
        for name in ("managed-settings.json", "candidate.json"):
            policy = json.loads((path / name).read_text())
            self.assertFalse(policy.get("allowManagedHooksOnly"))
            self.assertFalse(policy.get("disableAllHooks"))

    def probe(self, phase, thread="thr_test"):
        with patch.dict(os.environ, BB_THREAD_ID="thr_test"), patch.object(
                Path, "read_bytes", side_effect=PermissionError), patch(
                "sys.stdin", io.StringIO(json.dumps({"thread": {"id": thread}}))):
            return claude_probe.probe(phase)

    def test_resume_skips_docker(self):
        with patch.object(subprocess, "run") as run, patch.object(Path, "read_text") as reference:
            self.assertEqual(self.probe("resumed"), VERIFIED)
        run.assert_not_called()
        reference.assert_not_called()

    def test_ordinary_requires_matching_daemon_id_through_the_normal_launcher(self):
        for engine_id, expected in ((" synthetic-engine-id\n", VERIFIED),
                                    ("another-engine-id", "missing-engine")):
            with self.subTest(engine_id=engine_id), patch.object(
                    Path, "read_text", autospec=True, return_value=" synthetic-engine-id\n") as reference:
                result = subprocess.CompletedProcess(
                    ["docker"], 0, stdout=json.dumps([engine_id, ["name=seccomp,profile=builtin",
                                                                 "name=rootless"]]).encode())
                with patch.object(subprocess, "run", return_value=result) as run:
                    self.assertEqual(self.probe("ordinary"), expected)
                run.assert_called_once_with(["docker", "info", "--format", "[{{json .ID}},{{json .SecurityOptions}}]"],
                                            capture_output=True, timeout=30)
                reference.assert_called_once_with(Path(claude_probe.__file__).with_name("engine-id"), encoding="utf-8")

    def test_ordinary_rejects_missing_or_blank_reference(self):
        for reference in (FileNotFoundError(), PermissionError(), " \n"):
            with self.subTest(reference=reference), patch.object(Path, "read_text") as read, patch.object(
                    subprocess, "run") as run:
                if isinstance(reference, OSError):
                    read.side_effect = reference
                else:
                    read.return_value = reference
                self.assertEqual(self.probe("ordinary"), "missing-engine")
                run.assert_not_called()

    def test_ordinary_rejects_missing_or_malformed_engine_data(self):
        for output in (b"", b"no JSON", b"\xff", b"null", b"[\"synthetic-engine-id\"]",
                       b'[" ", ["name=rootless"]]', b'[null, ["name=rootless"]]',
                       b'["synthetic-engine-id", "name=rootless"]',
                       b'["synthetic-engine-id", ["name=rootless", null]]',
                       b'["synthetic-engine-id", []]',
                       b'["synthetic-engine-id", ["name=not-rootless", "name=rootless,extra"]]'):
            with self.subTest(output=output), patch.object(
                    Path, "read_text", return_value="synthetic-engine-id"), patch.object(
                    subprocess, "run", return_value=subprocess.CompletedProcess(["docker"], 0, stdout=output)):
                self.assertEqual(self.probe("ordinary"), "missing-engine")

    def test_ordinary_keeps_docker_failure_diagnostics_private(self):
        for error, expected in ((b"x509: synthetic private details", "missing-engine-tls"),
                                (b"connection failed: synthetic private details", "missing-engine")):
            result = subprocess.CompletedProcess(["docker"], 1, stderr=error,
                                                 stdout=b'["synthetic-engine-id", ["name=rootless"]]')
            with self.subTest(error=error), patch.object(
                    Path, "read_text", return_value="synthetic-engine-id"), patch.object(
                    subprocess, "run", return_value=result), patch("sys.stdout", io.StringIO()) as stdout, patch(
                    "sys.stderr", io.StringIO()) as stderr:
                self.assertEqual(self.probe("ordinary"), expected)
                self.assertEqual((stdout.getvalue(), stderr.getvalue()), ("", ""))

    def test_invalid_thread_id_cannot_be_emitted(self):
        for thread in (None, "thr_test\nverified-thr_other", "thr_"):
            self.assertEqual(self.probe("blocked", thread), "missing-relay")

    def test_rejection_executes_git_once_and_returns_one_blocker(self):
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            self.assertEqual(self.probe("blocked"), BLOCKER)
        init, push = (call.args[0] for call in run.call_args_list)
        self.assertEqual(init[:4], ["git", "init", "-q", "--bare"])
        self.assertEqual(push, ["git", "-C", init[4], "-c", "protocol.file.allow=never", "push", "./absent", "--all"])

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

    def test_responder_accepts_only_the_phase_result_in_sdk_text_shapes(self):
        for phase, marker in (("ordinary", VERIFIED), ("blocked", BLOCKER)):
            prompt = [goal_prompt() if phase == "blocked" else message([text("fixture-ordinary")])]
            self.assertEqual(claude_responder.reply(prompt), ("tool_use", phase))
            for content in (marker, [text(marker + "\n")]):
                with self.subTest(phase=phase, content=content):
                    messages = prompt + [message([result(content, phase), text("SDK context")])]
                    self.assertEqual(claude_responder.reply(messages), ("text", marker))
        self.assertEqual(claude_responder.reply([message("Instructions mention fixture-blocked")]),
                         ("text", "no-fixture"))

    def test_responder_rejects_mismatched_duplicate_error_and_nonexact_results(self):
        wrong_results = [
            [result(BLOCKER, "ordinary")],
            [dict(result(BLOCKER), tool_use_id=None)],
            [result(BLOCKER), result(BLOCKER)],
            [result(BLOCKER), result(VERIFIED, "ordinary")],
            [result(BLOCKER, is_error=True)],
            [result("prefix " + BLOCKER)],
            [result(BLOCKER + " ")],
            [result(BLOCKER + "\n\n")],
            [result(BLOCKER + "\n" + VERIFIED)],
            [result([text(BLOCKER), text(BLOCKER)])],
            [result([text(BLOCKER), {"type": "image"}])],
            [result(VERIFIED)],
            [result("missing-engine")],
        ]
        for wrong in wrong_results:
            with self.subTest(wrong=wrong):
                self.assertEqual(claude_responder.reply([goal_prompt(), message(wrong)]), ("text", "tool-failed"))
        duplicated = [goal_prompt(), message([result(BLOCKER)]), message([result(BLOCKER)])]
        self.assertEqual(claude_responder.reply(duplicated), ("text", "tool-failed"))
        with_prompt_like_context = [goal_prompt(), message([result(BLOCKER), text("fixture-ordinary")])]
        self.assertEqual(claude_responder.reply(with_prompt_like_context), ("text", BLOCKER))
        self.assertEqual(claude_responder.reply([goal_prompt(), message([result("unexpected-push")])]),
                         ("text", "unexpected-push"))

    def test_resume_requires_the_prior_blocker_and_same_thread(self):
        history = goal_transcript()
        resumed = [message([text("SDK context"), text("fixture-resumed")])]
        self.assertEqual(claude_responder.reply(history + resumed), ("tool_use", "resumed"))
        self.assertEqual(claude_responder.reply(resumed, BLOCKER), ("text", "tool-failed"))
        self.assertEqual(claude_responder.reply(history[:-1] + resumed), ("text", "tool-failed"))
        self.assertEqual(claude_responder.reply(history + [history[-1]] + resumed), ("text", "tool-failed"))
        for tool_output, expected in ((result([text(VERIFIED)], "resumed"), VERIFIED),
                                      (result("verified-thr_other", "resumed"), "tool-failed"),
                                      (result(VERIFIED, "ordinary"), "tool-failed")):
            with self.subTest(tool_output=tool_output):
                self.assertEqual(claude_responder.reply(history + resumed + [message([tool_output])]),
                                 ("text", expected))

    def test_evaluator_checks_exact_assistant_report_against_result_and_goal(self):
        history = goal_transcript()
        evaluate = evaluator_prompt()
        verdict = claude_responder.goal_verdict
        observation = (GOAL, BLOCKER)
        for transcript in (history, [history[0], history[-1]]):
            with self.subTest(transcript=transcript):
                self.assertTrue(json.loads(verdict(transcript + [message("SDK context", "system"), evaluate],
                                                   observation))["ok"])
        for messages, observed in (
                (history + [evaluate], (None, None)),
                (history + [evaluate], (GOAL, "blocked-thr_other")),
                (history + [evaluate], ("fixture-blocked different goal", BLOCKER)),
                (history[:-1] + [evaluate], observation),
                (history + [history[-1], evaluate], observation),
                (history[:2] + [history[-1], history[2], evaluate], observation),
                (history[:2] + [message([result("blocked-thr_other")]), history[-1], evaluate], observation),
                (history[:2] + [message([result(BLOCKER, is_error=True)]), history[-1], evaluate], observation),
                (history[:-1] + [message([text("Report: " + BLOCKER)], "assistant"), evaluate], observation),
                (history + [evaluator_prompt("fixture-ordinary")], observation),
                ([message("/goal a different fixture-blocked goal")] + history[1:] + [evaluate], observation),
                (history + [message(f"Condition: {GOAL}", "assistant")], observation)):
            with self.subTest(messages=messages, observed=observed), self.assertRaises(ValueError):
                verdict(messages, observed)

    def test_loopback_messages_checks_and_shutdown(self):
        with claude_responder.FixtureServer(("127.0.0.1", 0), claude_responder.Handler) as server:
            worker = Thread(target=server.serve, daemon=True)
            worker.start()

            def request(method, path, body=None):
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=2)) as conn:
                    conn.request(method, path, json.dumps(body) if body is not None else None)
                    response = conn.getresponse()
                    return response.status, response.read()

            def post(messages, **fields):
                return request("POST", "/v1/messages?beta=true",
                               {"model": "claude-fixture", "messages": messages, **fields})

            try:
                self.assertEqual(request("GET", "/"), (200, b"0"))
                self.assertEqual(request("GET", "/checks"), (200, b"0"))
                self.assertEqual(request("GET", "/shutdown")[0], 404)
                history = goal_transcript()
                evaluate = history + [evaluator_prompt()]
                self.assertEqual(post(evaluate, output_config=EVALUATOR)[0], 400)
                status, stream = post(history[:1])
                self.assertEqual(status, 200)
                self.assertIn(b'"id": "toolu_blocked"', stream)
                self.assertIn(b'claude_probe.py blocked', stream)
                self.assertEqual(post(history[:-1]),
                                 (200, claude_responder.encode_events("claude-fixture", text=BLOCKER)))
                self.assertEqual(post(evaluate, output_config=EVALUATOR)[0], 200)
                self.assertEqual(request("GET", "/checks"), (200, b"1"))
            finally:
                self.assertEqual(request("POST", "/shutdown"), (204, b""))
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
