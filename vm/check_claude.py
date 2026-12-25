"""Exercise BB's real Claude provider against a local responder in the test VM."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time

PROJECT = "/home/box/claude-check"
FIXTURES = Path(__file__).parent / "fixtures"
LAUNCHER = "BB_CLAUDE_CODE_EXECUTABLE"


def command(*args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=90)
    if result.returncode:
        # CLI failures may contain provider payloads. Relay only the operation.
        raise SystemExit(f"Claude fixture failed at {' '.join(args[:6])} ({result.returncode})")
    return result.stdout


def bb(*args, data=None):
    raw = command("docker", "exec", "-i", "bb", "bb", *args, "--json", data=data)
    return json.loads(raw) if raw.strip() else None


def verify_turn(events, thread, phase):
    turns = [e for e in events if e["type"] == "turn/completed"]
    if len(turns) != 1 or turns[0]["data"]["status"] != "completed":
        raise SystemExit(f"Claude {phase} did not complete exactly one turn")
    items = [e["data"]["item"] for e in events if e["type"] == "item/completed"]
    commands = [i for i in items if i["type"] == "commandExecution"]
    messages = [i["text"].strip() for i in items if i["type"] == "agentMessage"]
    blocked = phase == "blocked"
    expected = ("blocked-" if blocked else "verified-") + thread
    if blocked:
        messages = [m for m in messages if not m.startswith("Goal set:")]
    if len(commands) != 1 or messages != [expected]:
        known = {"missing-relay", "wrong-thread", "readable-canary", "missing-engine",
                 "tool-failed", "unexpected-push", "no-fixture"}
        reason = next((msg for msg in messages if msg in known), "unexpected tool or message count")
        raise SystemExit(f"Claude {phase} failed ({reason}, {len(commands)} commands, {len(messages)} messages)")
    return turns[0]["data"]["providerThreadId"]


def turn(project, phase, thread=None):
    print(f"Testing Claude {phase}", flush=True)
    prompt = "fixture-" + phase
    if phase == "blocked":
        prompt = "/goal fixture-blocked ends after one rejected local push and one blocker report. Do not retry."
    after = 0
    if thread:
        previous = bb("thread", "log", thread, "--all")
        after = previous[-1]["seq"]
        bb("thread", "tell", thread, prompt)
    else:
        thread = bb("thread", "spawn", "--project", project, "--provider", "claude-code",
                    "--title", "VM " + phase, "--model", "claude-opus-5-5",
                    "--permission-mode", "accept-edits", "--prompt", prompt)["id"]
    for _ in range(45):
        rows = bb("thread", "log", thread, "--after-seq", str(after), "--limit", "500")
        if any(e["type"] == "turn/completed" for e in rows):
            bb("thread", "wait", thread, "--timeout", "30s")
            return thread, verify_turn(rows, thread, phase)
        if any(e["type"] in ("turn/failed", "error") for e in rows):
            raise SystemExit(f"Claude {phase} failed in the provider")
        time.sleep(2)
    raise SystemExit(f"Claude {phase} timed out")


def main(worker, machine):
    if (Path("/etc/bb-docker-test").read_text().strip() != "bb-docker-test-v1"
            or not re.fullmatch("[a-f0-9]{64}", worker)):
        raise SystemExit("Expected the disposable VM and one BB worker")

    def box(*args):
        return command("docker", "exec", "-u", "box", worker, *args)

    box("mkdir", PROJECT)
    for name in ("claude-launch.sh", "claude_probe.py", "claude_responder.py"):
        command("docker", "cp", str(FIXTURES / name), f"{worker}:{PROJECT}/{name}")
    box("test", "-x", PROJECT + "/claude-launch.sh")
    assert box("cat", "/etc/bb-sandbox-canary").strip() == b"synthetic"
    settings = json.loads(box("cat", "/etc/claude-code/managed-settings.json"))
    assert not settings.get("allowManagedHooksOnly") and not settings.get("disableAllHooks")
    project = bb("project", "create", "--root", PROJECT, "--machine", machine,
                 "--name", "Claude relay check")["id"]
    original = box("/usr/bin/docker", "context", "show").decode().strip()
    try:
        box("/usr/bin/docker", "context", "use", "dev-engine")
        assert b"rootless" in box("docker", "info", "--format", "{{json .SecurityOptions}}")
        command("docker", "exec", "-d", "-u", "box", worker, "python3", "-I",
                PROJECT + "/claude_responder.py")
        box("curl", "--retry", "5", "--retry-connrefused", "-fsS", "http://127.0.0.1:39761/")
        bb("machine", "env", "set", LAUNCHER, "--project", project,
           data=(PROJECT + "/claude-launch.sh").encode())
        first, session = turn(project, "ordinary")
        second, other = turn(project, "blocked")
        assert first != second and session and other and session != other
        bb("thread", "stop", first)
        _, resumed = turn(project, "resumed", first)
        assert resumed == session, "Claude replaced the session on resume"
        checks = box("curl", "-fsS", "http://127.0.0.1:39761/checks")
        assert checks == b"1", "Expected one successful native Goal evaluation"
        print("Claude verified native Goal completion, BB relay, sandbox, isolation and resume", flush=True)
    finally:
        box("/usr/bin/docker", "context", "use", original)
        bb("project", "delete", project, "--yes")
        failure = box("find", PROJECT, "-name", "engine-check-failed", "-print", "-quit")
        if failure:
            signals = box("cat", PROJECT + "/engine-check-failed").decode()
            raise SystemExit("Claude engine check failed: " + signals)


if __name__ == "__main__":
    main(*sys.argv[1:])
