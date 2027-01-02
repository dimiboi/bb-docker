"""Exercise BB's real Claude provider against a local responder in the test VM."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

PROJECT = "/home/box/claude-check"
FIXTURES = Path(__file__).parent / "fixtures"
LAUNCHER = "BB_CLAUDE_CODE_EXECUTABLE"
RESPONDER = "http://127.0.0.1:39761"
ERROR_EVENTS = {"error", "turn/failed", "provider/error", "system/error", "client/turn/rejected"}


def command(*args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=90)
    if result.returncode:
        # CLI failures may contain provider payloads. Relay only the operation.
        raise SystemExit(f"Claude fixture failed at {' '.join(args[:6])} ({result.returncode})")
    return result.stdout


def engine_reference():
    engine_id = command("docker", "exec", "-u", "1000:1000", "bb-engine", "docker",
                        "-H", "unix:///run/user/1000/docker.sock", "info", "--format", "{{.ID}}").strip()
    if not engine_id:
        raise SystemExit("Development engine returned no daemon ID")
    return engine_id


def engine_fingerprint():
    return hashlib.sha256(engine_reference()).hexdigest()


def bb(*args, data=None):
    raw = command("docker", "exec", "-i", "bb", "bb", *args, "--json", data=data)
    return json.loads(raw) if raw.strip() else None


def verify_turn(events, thread, phase):
    if any(e["type"] in ERROR_EVENTS for e in events):
        raise SystemExit(f"Claude {phase} failed in the provider")
    turns = [e for e in events if e["type"] == "turn/completed"]
    if (len(turns) != 1 or turns[0]["data"]["status"] != "completed"
            or sum(e["type"] == "turn/started" for e in events) > 1):
        raise SystemExit(f"Claude {phase} did not complete exactly one turn")
    items = [e["data"]["item"] for e in events if e["type"] == "item/completed"]
    commands = [i for i in items if i["type"] == "commandExecution"]
    messages = [i["text"].strip() for i in items if i["type"] == "agentMessage"]
    blocked = phase == "blocked"
    expected = ("blocked-" if blocked else "verified-") + thread
    if blocked:
        messages = [m for m in messages if not m.startswith("Goal set:")]
    if len(commands) != 1 or messages != [expected]:
        known = {"missing-relay", "wrong-thread", "readable-canary", "missing-engine", "missing-engine-tls",
                 "tool-failed", "unexpected-push", "no-fixture", "gh-token", "git-credential", "ls-remote",
                 "push", "discovery", "network", "timeout"}
        reason = next((msg for msg in messages if msg in known), "unexpected tool or message count")
        raise SystemExit(f"Claude {phase} failed ({reason}, {len(commands)} commands, {len(messages)} messages)")
    session = turns[0]["data"].get("providerThreadId")
    if not session:
        raise SystemExit(f"Claude {phase} reported no provider session")
    return session


def turn(project, phase, thread=None, *, after=0, options=()):
    print(f"Testing Claude {phase}", flush=True)
    prompt = "fixture-" + phase
    if phase == "blocked":
        prompt = "/goal fixture-blocked ends after one rejected local push and one blocker report. Do not retry."
    if thread:
        bb("thread", "tell", thread, prompt)
    else:
        thread = bb("thread", "spawn", "--project", project, "--provider", "claude-code",
                    "--title", "VM " + phase, "--model", "claude-opus-5-5",
                    "--permission-mode", "accept-edits", "--prompt", prompt, *options)["id"]
    history = ("thread", "log", thread, "--after-seq", str(after), "--all")
    for _ in range(45):
        rows = bb(*history)
        if any(e["type"] in ERROR_EVENTS for e in rows):
            raise SystemExit(f"Claude {phase} failed in the provider")
        if any(e["type"] == "turn/completed" for e in rows):
            bb("thread", "wait", thread, "--timeout", "30s")
            # Include any retries and errors added while the provider settled.
            settled = bb(*history)
            return thread, verify_turn(settled, thread, phase), settled[-1]["seq"]
        time.sleep(2)
    raise SystemExit(f"Claude {phase} timed out")


def main(worker, machine, mode="full", github_digest=""):
    if (Path("/etc/bb-docker-test").read_text().strip() != "bb-docker-test-v1"
            or not re.fullmatch("[a-f0-9]{64}", worker)):
        raise SystemExit("Expected the disposable VM and one BB worker")
    if mode not in ("full", "ordinary", "seed", "github"):
        raise SystemExit("Expected Claude check mode full, ordinary, seed or github")
    github = mode == "github"
    if github and not re.fullmatch("[a-f0-9]{64}", github_digest):
        raise SystemExit("Expected the SHA-256 digest of the synthetic login")
    # The GitHub mode only needs one sandboxed Bash command, not the development engine.
    engine_id = None if github else engine_reference()

    def box(*args):
        return command("docker", "exec", "-u", "box", worker, *args)

    def responder(path, *args):
        return box("curl", "-fsS", "--max-time", "5", *args, RESPONDER + path)

    with ExitStack() as cleanup:
        box("mkdir", PROJECT)
        cleanup.callback(box, "rm", "-rf", "--", PROJECT)
        for name in ("claude-launch.sh", "claude_probe.py", "claude_responder.py", *(("claude_github.py",) if github else ())):
            command("docker", "cp", str(FIXTURES / name), f"{worker}:{PROJECT}/{name}")
        if github:
            command("docker", "exec", "-i", "-u", "box", worker, "sh", "-c",
                    'cat > "$1"', "sh", PROJECT + "/github-digest", data=github_digest.encode())
        else:
            command("docker", "exec", "-i", "-u", "box", worker, "sh", "-c",
                    'cat > "$1"', "sh", PROJECT + "/engine-id", data=engine_id)
        box("test", "-x", PROJECT + "/claude-launch.sh")
        assert box("cat", "/etc/bb-sandbox-canary").strip() == b"synthetic"
        settings = json.loads(box("cat", "/etc/claude-code/managed-settings.json"))
        assert not settings.get("allowManagedHooksOnly") and not settings.get("disableAllHooks")
        if not github:
            original = box("/usr/bin/docker", "context", "show").decode().strip()
            cleanup.callback(box, "/usr/bin/docker", "context", "use", original)
            box("/usr/bin/docker", "context", "use", "dev-engine")
            assert b"rootless" in box("docker", "info", "--format", "{{json .SecurityOptions}}")
        command("docker", "exec", "-d", "-u", "box", worker, "python3", "-I",
                PROJECT + "/claude_responder.py")
        cleanup.callback(responder, "/shutdown", "-X", "POST", "--retry", "5", "--retry-connrefused")
        assert responder("/checks", "--retry", "5", "--retry-connrefused") == b"0", (
            "Expected a fresh Claude responder")
        folder = PROJECT
        if mode == "seed":
            folder = "/home/box/continuity"
            box("mkdir", folder)
        project = bb("project", "create", "--root", folder, "--machine", machine,
                     "--name", "Claude relay check")["id"]
        if mode != "seed":
            cleanup.callback(bb, "project", "delete", project, "--yes")
        bb("machine", "env", "set", LAUNCHER, "--project", project,
           data=(PROJECT + "/claude-launch.sh").encode())
        if github:
            turn(project, "github")
            print("Claude sandbox verified the worker's GitHub login, Git and gh discovery", flush=True)
            return
        first, ordinary_session, _ = turn(project, "ordinary")
        assert responder("/checks") == b"0", "Ordinary turn triggered a native Goal evaluation"
        if mode == "seed":
            hidden, _, _ = turn(project, "ordinary", options=("--visibility", "hidden"))
            command("docker", "exec", "-i", "bb", "tee", "/tmp/fixture.txt", data=b"fixture-upload")
            upload = bb("project", "attachment", "upload", project, "--client-file", "/tmp/fixture.txt")
            archived, _, _ = turn(project, "ordinary")
            bb("thread", "archive", archived)
            storage = "/home/box/.bb-machines/bb.local-38886/thread-storage/" + first
            box("mkdir", "-p", storage)
            command("docker", "exec", "-i", "-u", "box", worker, "tee", storage + "/marker",
                    data=b"fixture-storage")
            Path("/srv/bb/.fixture-threads").write_text(json.dumps([first, hidden, archived, upload["path"]]))
            return
        if mode == "full":
            second, blocked_session, blocked_end = turn(project, "blocked")
            assert first != second and ordinary_session != blocked_session, "Claude threads shared a provider session"
            assert responder("/checks") == b"1", "Expected one successful native Goal evaluation"
            bb("thread", "stop", second)
            # Begin at the last verified event so intervening work is visible too.
            _, resumed, _ = turn(project, "resumed", second, after=blocked_end)
            assert resumed == blocked_session, "Claude replaced the session on resume"
            assert responder("/checks") == b"1", "Resuming Claude triggered another native Goal evaluation"
    if mode == "ordinary":
        print("Claude verified BB relay, rootless Docker and sandbox", flush=True)
    else:
        print("Claude verified native Goal completion, BB relay, rootless Docker, sandbox, isolation and resume", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--engine-fingerprint"]:
        print(engine_fingerprint())
    else:
        main(*sys.argv[1:])
