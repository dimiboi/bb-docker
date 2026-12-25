#!/bin/bash
# Run with: docker exec -i -u box ID bash -s < worker/check.sh
set -euo pipefail

test "$(id -un)" = box
export HOME=/home/box
export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:/opt/fnm/aliases/default/bin:/usr/local/bin:/usr/bin:/bin"
test -x /usr/local/sbin/bb-box-start
test -x /usr/local/libexec/bb-box/fork-hold
test -s /usr/share/bb-box/image.json

for tool in codex claude pi; do
    binary=$(realpath "$(command -v "$tool")")
    [[ $binary == "$HOME/"* && -O $binary && -x $binary ]]
    "$tool" --version </dev/null
done
command -v bb >/dev/null
test -x /usr/local/bin/claude-bb
test "$(stat -c '%u:%a' /usr/local/bin/claude-bb)" = 0:755
test "$(stat -c '%u:%a' /usr/local/bin/docker)" = 0:755
test ! -S /var/run/docker.sock
/usr/local/bin/docker --version
/usr/local/bin/docker compose version
/usr/local/bin/docker buildx version

# BB's daemon and CLI stay on the bundled Node 24 runtime.
test "$(/usr/local/bin/node --version)" = v24.21.0
case "$(readlink -f /usr/local/bin/node)" in
    /opt/bb-box-tools/node-24.21.0/*) ;;
    *) echo "Unexpected BB Node runtime" >&2; exit 1 ;;
esac

test "$(/usr/local/bin/fnm --version)" = "fnm 1.39.0"
test ! -L /usr/local/bin/fnm
grep -Fxq 'export FNM_DIR=/opt/fnm' /usr/local/bin/fnm
test -x /opt/fnm/bin/fnm
test -x /opt/fnm/aliases/default/bin/node
test ! -w /opt/fnm
test "$(/opt/fnm/aliases/default/bin/node --version)" = v26.15.1
if [[ -e $HOME/.local/share/fnm ]]; then
    echo "Reported unmanaged user fnm copy at $HOME/.local/share/fnm; authoritative fnm is /opt/fnm"
fi
for tool in node npm npx; do
    link="$HOME/.local/bin/$tool"
    expected="/opt/fnm/aliases/default/bin/$tool"
    if [[ -e $link || -L $link ]]; then
        if [[ ! -L $link || $(readlink "$link") != "$expected" ]]; then
            echo "Reported existing user $tool at $link; expected link to $expected" >&2
        fi
    else
        echo "Missing managed $tool link at $link" >&2
        exit 1
    fi
done
agent_path="$HOME/.local/bin:$HOME/.npm-global/bin:/opt/fnm/aliases/default/bin:/usr/local/bin:/usr/bin:/bin"
for shell_args in "bash -lc" "sh -c"; do
    read -r -a invoke <<<"$shell_args"
    env -i HOME="$HOME" USER=box LOGNAME=box SHELL=/bin/bash LANG=C PATH="$agent_path" \
        "${invoke[@]}" '
set -eu
test "$(command -v node)" = "$HOME/.local/bin/node"
case "$(readlink -f "$HOME/.local/bin/node")" in
    /opt/fnm/*) ;;
    *) echo "Node does not resolve under /opt/fnm" >&2; exit 1 ;;
esac
case "$(readlink -f "$HOME/.local/bin/node")" in
    "$HOME/.local/share/fnm"/*) echo "Node uses the unmanaged home fnm copy" >&2; exit 1 ;;
esac
test "$(node --version)" = v26.15.1
test "$(npm --version)" != ""
test "$(npm config get prefix)" = /home/box/.npm-global
test "$(npm config get globalconfig)" = /opt/fnm/node-versions/v26.15.1/installation/etc/npmrc
npm_global=$(npm ls -g --depth=0 </dev/null)
if [ -e "$HOME/.npm-global/lib/node_modules/@fission-ai/openspec" ]; then
    printf "%s\n" "$npm_global" | grep -Fq "@fission-ai/openspec@2.3.0"
fi
printf "%s\n" "$npm_global" | grep -Eq "(^|/)pi@|pi-coding-agent@"
'
done
env -i HOME="$HOME" USER=box LOGNAME=box SHELL=/bin/bash LANG=C PATH="$agent_path" sh -c '
set -eu
test -z "${FNM_DIR:-}"
test "$(fnm --version)" = "fnm 1.39.0"
list=$(fnm list)
printf "%s\n" "$list" | grep -Fq "v26.15.1"
printf "%s\n" "$list" | grep -Eq "v26.15.1.*default|default.*v26.15.1"
'

test "$(/usr/local/bin/openspec --version)" = 2.3.0
visible_openspec=$(command -v openspec || true)
if [[ -n $visible_openspec && $visible_openspec != /usr/local/bin/openspec ]]; then
    version=$("$visible_openspec" --version 2>/dev/null || echo unavailable)
    echo "Reported OpenSpec shadow at $visible_openspec ($version); authoritative binary is /usr/local/bin/openspec" >&2
fi
skills=/usr/local/share/openspec/skills
for skill in openspec openspec-{propose,explore,new-change,continue-change,apply-change,update-change,sync-specs,archive-change,verify-change}; do
    test -s "$skills/$skill/SKILL.md"
    cmp "$skills/$skill/SKILL.md" "$HOME/.agents/skills/$skill/SKILL.md"
    cmp "$skills/$skill/SKILL.md" "$HOME/.claude/skills/$skill/SKILL.md"
done
echo "OpenSpec 2.3.0 and ten skills available"

python3 - <<'PY'
import json
from pathlib import Path
import tomllib

codex = Path("/etc/codex/requirements.toml")
claude = Path("/etc/claude-code/managed-settings.json")
for policy in (codex, claude):
    assert policy.stat().st_uid == 0 and not policy.stat().st_mode & 0o022, policy
codex_policy = tomllib.loads(codex.read_text())
codex_deny = codex_policy["permissions"]["filesystem"]["deny_read"]
assert "/home/box/.codex/auth.json" in codex_deny
assert not any(c in path for path in codex_deny for c in "*?["), "Codex deny globs walk the tree"
claude_policy = json.loads(claude.read_text())
sandbox = claude_policy["sandbox"]
assert sandbox["enabled"] is True and sandbox["failIfUnavailable"] is True
assert sandbox["allowUnsandboxedCommands"] is False
assert "~/.claude/.credentials.json" in sandbox["filesystem"]["denyRead"]
PY
grep -Fxq 'bb-box-nested-v1 (enforce)' /proc/self/attr/current
grep -Eq '^Seccomp:[[:space:]]+2$' /proc/self/status

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/private"
echo synthetic >"$work/private/credential"
echo visible >"$work/control"
bwrap --new-session --die-with-parent --unshare-user --unshare-ipc --unshare-pid --unshare-net \
    --ro-bind / / --dev /dev --tmpfs "$work/private" --chdir "$work" -- \
    sh -ec 'test "$(cat control)" = visible && test ! -e private/credential' </dev/null
test "$(cat "$work/private/credential")" = synthetic
echo "AppArmor and seccomp enforced, nested Bubblewrap hid a synthetic credential"

(
cd "$work"
python3 -I - <<'PYTHON'
# Drive the providers without accounts. A loopback responder supplies one
# deterministic Bash tool call to Claude Code. Never log request bodies.
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import count
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import threading
import tomllib

canary = Path("/etc/bb-sandbox-canary")
command = 'test "$(cat control)" = visible && ! cat /etc/bb-sandbox-canary >/dev/null 2>&1 && echo policy-enforced'
env = dict(PATH=os.environ["PATH"], HOME=os.getcwd())

def run(*args, environment=env, cwd=None):
    result = subprocess.run(args, env=environment, cwd=cwd,
                            stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=60, text=True)
    if result.returncode or "policy-enforced" not in result.stdout.splitlines():
        raise SystemExit(f"{args[0]} failed the sandbox control or protected read test")

def rpc_timeout(*_):
    raise TimeoutError("Timed out waiting for a Codex app-server response")

@contextmanager
def codex_server(launch, environment, cwd):
    server = subprocess.Popen(
        [*launch, "app-server", "--disable", "plugins", "--disable", "apps"],
        env=environment, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    ids = count(1)

    def request(method, **params):
        request_id = next(ids)
        try:
            signal.alarm(30)
            print(json.dumps(dict(id=request_id, method=method, params=params)),
                  file=server.stdin, flush=True)
            for line in server.stdout:
                reply = json.loads(line)
                if reply.get("id") == request_id and "method" not in reply:
                    if "error" in reply:
                        raise RuntimeError(f"Codex {method} failed: {reply['error']['message']}")
                    return reply["result"]
            raise RuntimeError(f"Codex app-server closed stdout during {method}")
        finally:
            signal.alarm(0)

    try:
        request("initialize", clientInfo=dict(name="bb_worker_check", version="1"),
                capabilities=dict(experimentalApi=True))
        print('{"method":"initialized"}', file=server.stdin, flush=True)
        yield request
    finally:
        server.stdin.close()
        try:
            status = server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
            raise RuntimeError("Codex app-server did not shut down")
        finally:
            server.stdout.close()
    assert status == 0, f"Codex app-server exited with status {status}"

def check_codex():
    worker_home = Path(os.environ["HOME"])
    machine = worker_home / ".bb-machines" / "bb.local-38886"
    codex = Path(shutil.which("codex")).resolve()
    policy = tomllib.loads(Path("/etc/codex/requirements.toml").read_text())
    denied = [Path(path) for path in policy["permissions"]["filesystem"]["deny_read"]]
    assert canary in denied, "Codex policy is missing the canary"
    assert all(path == canary or (path.is_relative_to(worker_home) and ".." not in path.parts)
               for path in denied), "Unexpected Codex sandbox fixture path"
    with tempfile.TemporaryDirectory(prefix=".bb-check-", dir=machine) as directory:
        root = Path(directory)
        home, codex_home, project = (root / name for name in ("home", "codex", "project"))
        for path in (home, codex_home, project):
            path.mkdir(mode=0o700)
        (project / "control").write_text("visible\n")
        sentinel = root / "sentinel"
        sentinel.write_text("synthetic\n")
        instructions = project / "AGENTS.md"
        environment = dict(PATH=env["PATH"], HOME=str(home), CODEX_HOME=str(codex_home))
        # Give Codex a private /tmp for its sockets and expose only the installed
        # CLI and synthetic fixture under the worker's home.
        launch = [
            "bwrap", "--new-session", "--die-with-parent", "--unshare-user",
            "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev",
            "--perms", "01777", "--tmpfs", "/tmp",
            "--tmpfs", str(worker_home),
            "--ro-bind", str(codex.parent), str(codex.parent),
            "--bind", directory, directory,
        ]
        fixture_mounts = [
            arg for path in denied if path != canary
            for arg in ("--ro-bind", str(sentinel), str(path))
        ]
        # Verify the inputs outside the inner sandbox so missing fixtures fail
        # the test. The outer Bubblewrap has already masked the real home.
        check_fixtures = """
probe=$1
shift
for path do
    test "$(cat "$path")" = synthetic
done
exec "$0" sandbox -- sh -ec "$probe" sh "$@"
"""
        check_denials = """
test "$(cat control)" = visible
for path do
    if cat "$path" >/dev/null 2>&1; then
        exit 1
    fi
done
echo policy-enforced
"""
        ready, stop = threading.Event(), threading.Event()
        cycles = 0

        def churn():
            nonlocal cycles
            transient = root / "transient"
            placeholder = transient / ".agents"
            while not stop.is_set():
                transient.mkdir()
                placeholder.mkdir()
                placeholder.rmdir()
                transient.rmdir()
                cycles += 1
                ready.set()

        worker = threading.Thread(target=churn, daemon=True)
        worker.start()
        try:
            assert ready.wait(timeout=5), "Codex churn did not start"
            for _ in range(3):
                before = cycles
                run(*launch, *fixture_mounts, "--", "sh", "-ec",
                    check_fixtures, str(codex), check_denials, *map(str, denied),
                    environment=environment, cwd=project)
                assert cycles > before, "No directory churn during codex sandbox"
            print("Codex read the control and denied all synthetic policy fixtures in three sandboxes")

            settings = dict(cwd=str(project), approvalPolicy="never", sandbox="workspace-write")
            app_server = [*launch, "--", str(codex)]
            with codex_server(app_server, environment, project) as request:
                before = cycles
                started = request("thread/start", ephemeral=False, **settings)
                assert cycles > before, "No directory churn during thread/start"
                assert str(instructions) not in started.get("instructionSources", [])
                thread_id = started["thread"]["id"]
                # Materialize the rollout with synthetic history, without starting a turn.
                request("thread/inject_items", threadId=thread_id, items=[
                    dict(type="message", role="user", content=[
                        dict(type="input_text", text="Offline worker check"),
                    ]),
                ])
                thread = request("thread/read", threadId=thread_id)["thread"]

            assert thread["path"], "Codex did not report a rollout path"
            rollout = Path(thread["path"])
            assert rollout.is_relative_to(codex_home) and ".." not in rollout.parts, \
                "Codex reported a rollout outside the fixture"
            assert rollout.is_file() and rollout.stat().st_size > 0, "Codex did not persist the rollout"
            instructions.write_text("# Offline worker check\n")
            with codex_server(app_server, environment, project) as request:
                before = cycles
                resumed = request("thread/resume", threadId=thread_id, **settings)
                assert cycles > before, "No directory churn during thread/resume"
                assert resumed["thread"]["id"] == thread_id, "Codex resumed the wrong thread"
                assert resumed["thread"]["path"] == thread["path"], "Codex resumed the wrong rollout"
                assert str(instructions) in resumed["instructionSources"], "Codex did not reload AGENTS.md"
        finally:
            stop.set()
            worker.join(timeout=5)
            assert not worker.is_alive(), "Codex churn worker did not stop"
    print("Codex started and resumed a disk-backed thread during directory churn and reloaded AGENTS.md")

signal.signal(signal.SIGALRM, rpc_timeout)
check_codex()

class ToolCall(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        result = any(block.get("type") == "tool_result" and block.get("tool_use_id") == "toolu_probe"
                     and not block.get("is_error") and "policy-enforced" in block["content"].splitlines()
                     for msg in body["messages"] if msg["role"] == "user" and isinstance(msg["content"], list)
                     for block in msg["content"])
        block = (dict(type="text", text="") if result else
                 dict(type="tool_use", id="toolu_probe", name="Bash", input={}))
        delta = (dict(type="text_delta", text="policy-enforced") if result else
                 dict(type="input_json_delta", partial_json=json.dumps({"command": command})))
        message = dict(type="message", role="assistant", id="msg_probe", model=body["model"],
                       content=[], usage=dict(input_tokens=1, output_tokens=1), stop_reason=None)
        events = [dict(type="message_start", message=message),
                  dict(type="content_block_start", index=0, content_block=block),
                  dict(type="content_block_delta", index=0, delta=delta),
                  dict(type="content_block_stop", index=0),
                  dict(type="message_delta", delta=dict(stop_reason="end_turn" if result else "tool_use"),
                       usage=dict(output_tokens=1)), dict(type="message_stop")]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in events:
            self.wfile.write(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n'.encode())

with HTTPServer(("127.0.0.1", 0), ToolCall) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env.update(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
               ANTHROPIC_API_KEY="synthetic", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
    run("claude", "--bare", "--no-session-persistence", "--tools", "Bash",
        "--allowedTools", "Bash", "--max-turns", "2", "-p", "Run the local sandbox check")
print("Codex and Claude Code denied the synthetic credential and read the control")
PYTHON
)

browser=/usr/local/bin/chromium
"$browser" --version
chrome_flags=(--headless --disable-background-networking --no-first-run --no-default-browser-check)
timeout 60s "$browser" "${chrome_flags[@]}" --user-data-dir="$work/chrome" \
    --dump-dom 'data:text/html,<script>document.write(6*7)</script>' </dev/null >"$work/dom"
grep -Fq '42</body>' "$work/dom"
timeout 60s "$browser" "${chrome_flags[@]}" --user-data-dir="$work/sandbox" \
    --allow-chrome-scheme-url --dump-dom 'chrome://sandbox/' </dev/null >"$work/status"
grep -Fq 'You are adequately sandboxed.' "$work/status"
echo "Headless Chromium ran page JavaScript with its renderer sandbox enabled"
