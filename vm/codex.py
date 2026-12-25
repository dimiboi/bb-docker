"""Run only in a fresh, offline instance of the worker image, with no volumes."""
from contextlib import contextmanager
from itertools import count
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import tomllib


def check_isolation(container, profile):
    host = container["HostConfig"]
    assert host["NetworkMode"] == "none", "Codex probe needs an isolated network"
    assert container["Config"]["User"] == "box" and not host["Privileged"], \
        "Codex probe must run as an unprivileged box user"
    assert not container["Mounts"], "Codex probe must use only the image filesystem"
    options = host["SecurityOpt"] or []
    assert "apparmor=bb-box-nested-v1" in options, "Codex probe needs the worker AppArmor profile"
    seccomp = [opt.removeprefix("seccomp=") for opt in options if opt.startswith("seccomp=")]
    assert len(seccomp) == 1 and seccomp[0] != "unconfined" and json.loads(seccomp[0]) == profile, \
        "Codex probe needs the worker seccomp profile"


def rpc_timeout(*_):
    raise TimeoutError("Timed out waiting for a Codex app-server response")


@contextmanager
def codex_server(environment, cwd):
    server = subprocess.Popen(
        ["codex", "app-server", "--disable", "plugins", "--disable", "apps"],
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
    worker_home = Path("/home/box")
    assert Path("/proc/self/attr/current").read_text().strip() == "bb-box-nested-v1 (enforce)"
    assert not worker_home.is_mount(), "Expected an image-only home"
    canary = Path("/etc/bb-sandbox-canary")
    machine = worker_home / ".bb-machines" / "bb.local-38886"
    policy = tomllib.loads(Path("/etc/codex/requirements.toml").read_text())
    denied = [Path(path) for path in policy["permissions"]["filesystem"]["deny_read"]]
    assert canary in denied, "Codex policy is missing the canary"
    assert all(path == canary or (path.is_relative_to(worker_home) and ".." not in path.parts)
               for path in denied), "Unexpected Codex sandbox fixture path"
    for path in denied:
        if path != canary:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x") as fixture:
                fixture.write("synthetic\n")
        assert path.read_text().strip() == "synthetic", f"Missing synthetic input at {path}"
    with tempfile.TemporaryDirectory(prefix=".bb-check-", dir=machine) as directory:
        root = Path(directory)
        home, codex_home, project = (root / name for name in ("home", "codex", "project"))
        for path in (home, codex_home, project):
            path.mkdir(mode=0o700)
        (project / "control").write_text("visible\n")
        instructions = project / "AGENTS.md"
        environment = dict(PATH="/home/box/.local/bin:/home/box/.npm-global/bin:/usr/local/bin:/usr/bin:/bin",
                           HOME=str(home), CODEX_HOME=str(codex_home))
        subprocess.run(["codex", "--version"], env=environment, check=True)
        probe = Path(__file__).with_name("codex-denials.sh")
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
                result = subprocess.run(
                    ["codex", "sandbox", "--", "sh", probe, *denied],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
                    env=environment, cwd=project, check=True, timeout=60)
                assert "policy-enforced" in result.stdout.splitlines(), "Codex did not run the control"
                assert cycles > before, "No directory churn during codex sandbox"
            print("Codex read the control and denied all synthetic policy fixtures in three sandboxes")

            settings = dict(cwd=str(project), approvalPolicy="never", sandbox="workspace-write")
            with codex_server(environment, project) as request:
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
            with codex_server(environment, project) as request:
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


if __name__ == "__main__":
    if len(sys.argv) == 2:
        check_isolation(json.load(sys.stdin)[0], json.loads(Path(sys.argv[1]).read_text()))
    else:
        signal.signal(signal.SIGALRM, rpc_timeout)
        check_codex()
