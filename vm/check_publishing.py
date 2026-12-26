"""Run Git transport controls inside disposable offline copies of the worker image."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

FIXTURES = Path(__file__).parent / "fixtures"
POLICY = "/etc/claude-code/managed-settings.json"


def settings(policy, candidate):
    sandbox = policy["sandbox"]
    rule, = sandbox["credentials"]["files"]
    assert rule["mode"] == "mask" and rule["injectHosts"] == ["api.github.com"]
    assert sandbox["network"]["allowedDomains"] == ["api.github.com"]
    assert sandbox["failIfUnavailable"] and not sandbox["allowUnsandboxedCommands"]
    # Hold network reachability constant so a rejected Basic header cannot
    # be mistaken for a denied CONNECT. Never install this on a live worker.
    # The proxy also checks each resolved address. All three names map
    # to this one HTTPS listener inside the isolated network namespace.
    sandbox["network"]["allowedDomains"].extend(["github.com", "other.test", "127.0.0.1:443"])
    if candidate:
        rule["injectHosts"].append("github.com")
    return policy


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check(worker):
    if (Path("/etc/bb-docker-test").read_text().strip() != "bb-docker-test-v1"
            or not re.fullmatch("[a-f0-9]{64}", worker)):
        raise SystemExit("Expected the disposable VM and one BB worker")
    image = docker("inspect", "--format", "{{.Image}}", worker)
    with tempfile.TemporaryDirectory() as directory:
        profile = Path(directory) / "seccomp.json"
        profile.write_text(docker("exec", "bb", "cat", "/etc/bb-box/browser-seccomp.json"))
        for candidate in (False, True):
            container = docker(
                "create", "--pull", "never", "--network", "none", "--user", "box", "-w", "/home/box",
                "--add-host", "github.com:127.0.0.1", "--add-host", "api.github.com:127.0.0.1",
                "--add-host", "other.test:127.0.0.1", "--sysctl", "net.ipv4.ip_unprivileged_port_start=0",
                "--security-opt", "apparmor=bb-box-nested-v1", "--security-opt", f"seccomp={profile}",
                "--entrypoint", "/usr/bin/python3", image, "-I", "-u", "/opt/publish_server.py",
                "candidate" if candidate else "api-only")
            try:
                info, = json.loads(docker("inspect", container))
                host = info["HostConfig"]
                assert host["NetworkMode"] == "none" and not info["Mounts"] and not host["Privileged"]
                path = Path(directory) / "policy.json"
                docker("cp", f"{container}:{POLICY}", path)
                path.write_text(json.dumps(settings(json.loads(path.read_text()), candidate)))
                path.chmod(0o644)
                docker("cp", path, f"{container}:{POLICY}")
                for name in ("publish_probe.py", "publish_server.py", "claude_responder.py"):
                    docker("cp", FIXTURES / name, f"{container}:/opt/{name}")
                subprocess.run(["docker", "start", "--attach", container], check=True, timeout=180)
                assert docker("inspect", "--format", "{{.State.ExitCode}}", container) == "0"
            finally:
                docker("rm", "-f", container)


if __name__ == "__main__":
    check(sys.argv[1])
